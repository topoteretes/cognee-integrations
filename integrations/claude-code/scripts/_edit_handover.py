"""The two subagents of a handed change, seen from the main conversation (SDK-2026b).

A change to code other files use goes to the edit subagent (``_edit_stop``), and the
finished change to the check subagent. A hook cannot start a subagent or hear it
return: it sees Claude's ``Agent`` call, before and after. So:

- ``keep_agent_in_foreground``, before the call: the subagent runs in the
  foreground. Claude Code starts one in the background unless told otherwise, and
  then the call returns at once, with nothing to act on.
- ``handle_agent_return``, after the call: when the edit subagent returns, Claude is
  asked to start the check subagent (``_edit_check``); when the check subagent
  returns, its conclusion list becomes the user's line.
- ``write_request_after_own_change``: when Claude repeated a stopped edit and made
  the change itself, the check is asked for after that edit, once per file per turn.
- ``refuse_write_outside_adhoc``: the check subagent tests, it does not change the
  project.

The subagents are told apart by name (``cognee-edit``, ``cognee-check``). The
reviewers of SDK-2028 have their own hook, which rewrites and refuses their calls:
the two never act on the same call.
"""

from __future__ import annotations

import json
from pathlib import Path

import _edit_record
from _edit_check import CHECK_AGENT, list_unread_callers, write_check_request
from _edit_checkout import find_tracked_checkout, name_file_in_checkout
from _edit_stop import EDIT_AGENT, build_hold_key
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_ITEM_CHARS = 600


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "_edit_handover", event, **detail)


def name_handover_agent(agent_type) -> str:
    """``cognee-edit`` or ``cognee-check`` for the plugin's agent of that name, else ""."""
    name = str(agent_type or "").rsplit(":", 1)[-1]
    return name if name in (EDIT_AGENT, CHECK_AGENT) else ""


def _read_tool_input(payload: dict) -> dict:
    tool_input = payload.get("tool_input")
    return tool_input if isinstance(tool_input, dict) else {}


def keep_agent_in_foreground(payload: dict):
    """PreToolUse ``Agent``: the hook's output that keeps one of the two subagents in
    the foreground, or None. The input is rewritten without a permission decision, so
    the user's own rules still decide whether the call runs."""
    tool_input = _read_tool_input(payload)
    name = name_handover_agent(tool_input.get("subagent_type"))
    if not name or tool_input.get("run_in_background") is False:
        return None
    _log("rewritten", agent=name, prompt_id=str(payload.get("prompt_id") or ""))
    updated = {**tool_input, "run_in_background": False}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": updated}}


def _read_agent_answer(payload: dict) -> dict:
    """What a foreground ``Agent`` call returned: the answer's text, the subagent's id,
    and what it cost."""
    response = payload.get("tool_response")
    response = response if isinstance(response, dict) else {}
    content = response.get("content")
    if isinstance(content, list):
        content = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    return {
        "text": content if isinstance(content, str) else "",
        "agent_id": str(response.get("agentId") or ""),
        "tokens": response.get("totalTokens"),
        "duration_ms": response.get("totalDurationMs"),
    }


def _count_verdicts(parsed) -> dict:
    conclusions = parsed["conclusions"] if parsed else []
    return {
        v: sum(1 for c in conclusions if c["verdict"] == v)
        for v in ("problem", "passed", "unchecked")
    }


def _ask_for_check_after_edit_agent(payload: dict, answer: dict) -> str:
    """The request for a check of what the edit subagent changed, or "" when it changed nothing."""
    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    checkout = find_tracked_checkout(str(payload.get("cwd") or ""), session_id)
    edits = _edit_record.read_turn_edits(session_id, prompt_id).get("edits") or []
    mine = [e for e in edits if answer["agent_id"] and e.get("agent_id") == answer["agent_id"]]
    if checkout is None or not mine:
        return ""
    changed = list(dict.fromkeys(name_file_in_checkout(checkout.root, e["path"]) for e in mine))
    users = [user for e in mine for user in e.get("users") or [] if user not in changed]
    unread = list_unread_callers(session_id, checkout.root, users)
    item = str(_read_tool_input(payload).get("prompt") or "")[:_ITEM_CHARS]
    return write_check_request(item, changed, unread)


def _count_check_scripts(session_id: str, agent_id: str) -> int:
    """How many check scripts the subagent ran, from the session's manifest."""
    import _adhoc

    try:
        lines = _adhoc.manifest_path(session_id).read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    runs = [json.loads(line) for line in lines if line.strip()]
    return sum(1 for run in runs if agent_id and run.get("agent_id") == agent_id)


def _write_check_line(payload: dict, answer: dict, parsed) -> str:
    """The user's line for a check that returned, as the turn shows it."""
    import _messages
    import _turn_lines

    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    counts = _count_verdicts(parsed)
    if parsed is None:
        kind, line = "problem", _messages.problem("check gave no result", "no conclusion list")
    elif counts["problem"]:
        first = next(c for c in parsed["conclusions"] if c["verdict"] == "problem")
        many = "1 problem" if counts["problem"] == 1 else "{} problems".format(counts["problem"])
        found = "check found {}: {}".format(many, str(first["conclusion"])[:160])
        kind, line = "problem", _messages.line(found, reason=str(first.get("command") or "")[:80])
    elif not counts["passed"]:
        kind = "problem"
        line = _messages.problem("check tested nothing", "{} unchecked".format(counts["unchecked"]))
    else:
        scripts = _count_check_scripts(session_id, answer["agent_id"])
        ran = "1 check script run" if scripts == 1 else "{} check scripts run".format(scripts)
        kind, line = "check_approved", _messages.line("check approved", reason=ran)
    return _turn_lines.admit_chat_line(session_id, prompt_id, kind, line)


def handle_agent_return(payload: dict):
    """PostToolUse ``Agent``: the hook's output for the return of one of the two
    subagents, or None. Never raises."""
    try:
        name = name_handover_agent(_read_tool_input(payload).get("subagent_type"))
        if not name:
            return None
        import _conclusions

        answer = _read_agent_answer(payload)
        parsed = _conclusions.parse(answer["text"])
        cost = {"tokens": answer["tokens"], "duration_ms": answer["duration_ms"]}
        ids = {"prompt_id": str(payload.get("prompt_id") or ""), "agent_id": answer["agent_id"]}
        _log(
            "returned",
            agent=name,
            list=parsed is not None,
            **_count_verdicts(parsed),
            **cost,
            **ids,
        )
        if name == CHECK_AGENT:
            line = _write_check_line(payload, answer, parsed)
            return {"systemMessage": line} if line else None
        request = _ask_for_check_after_edit_agent(payload, answer)
        return _build_context_output(request) if request else None
    except Exception as exc:
        _log("failed", step="return", error=str(exc)[:200])
        return None


def _build_context_output(text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}


def write_request_after_own_change(payload: dict, path: str):
    """PostToolUse of an edit tool: when this edit is one Claude made itself after it
    was stopped, the hook's output that asks for a check, once per file per turn."""
    try:
        import _hold

        session_id, prompt_id = (
            str(payload.get("session_id") or ""),
            str(payload.get("prompt_id") or ""),
        )
        if name_handover_agent(payload.get("agent_type")) or not (
            path and session_id and prompt_id
        ):
            return None
        if _hold.read_outcome(session_id, prompt_id, build_hold_key(path)) != "repeated":
            return None
        if not _hold.hold(session_id, prompt_id, "check:" + path):
            return None
        checkout = find_tracked_checkout(str(payload.get("cwd") or ""), session_id)
        edits = _edit_record.read_turn_edits(session_id, prompt_id).get("edits") or []
        mine = [e for e in edits if e.get("path") == path]
        if checkout is None or not mine:
            return None
        rel_path = name_file_in_checkout(checkout.root, path)
        users = [user for e in mine for user in e.get("users") or []]
        unread = list_unread_callers(session_id, checkout.root, users)
        item = "the change you just made to {}".format(rel_path)
        return _build_context_output(write_check_request(item, [rel_path], unread))
    except Exception as exc:
        _log("failed", step="own_change", error=str(exc)[:200])
        return None


def refuse_write_outside_adhoc(payload: dict):
    """PreToolUse of an edit tool inside the check subagent: a refusal for a write
    outside ``.cognee/adhoc/``, or None."""
    import _edits

    if name_handover_agent(payload.get("agent_type")) != CHECK_AGENT:
        return None
    tool_input = _read_tool_input(payload)
    path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
    if path and _edits.is_adhoc_path(path):
        return None
    reason = (
        "Cognee · you check this change, you do not make it: write only check scripts "
        "under .cognee/adhoc/. Report what has to change as a conclusion in your list."
    )
    _log("refused", agent=CHECK_AGENT, prompt_id=str(payload.get("prompt_id") or ""))
    specific = {"permissionDecision": "deny", "permissionDecisionReason": reason}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", **specific}}
