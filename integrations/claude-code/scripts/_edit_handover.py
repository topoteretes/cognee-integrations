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


def _admit_line(payload: dict, kind: str, line: str) -> str:
    import _turn_lines

    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    return _turn_lines.admit_chat_line(session_id, prompt_id, kind, line)


def keep_agent_in_foreground(payload: dict):
    """PreToolUse ``Agent``: the hook's output for the start of one of the two subagents,
    or None.

    The subagent is made to run in the foreground; the input is rewritten without a
    permission decision, so the user's own rules still decide whether the call runs.
    The start of the edit subagent is the moment a change is really handed over: the
    user's line says so.
    """
    import _messages

    tool_input = _read_tool_input(payload)
    name = name_handover_agent(tool_input.get("subagent_type"))
    if not name:
        return None
    output = {}
    if tool_input.get("run_in_background") is not False:
        _log("rewritten", agent=name, prompt_id=str(payload.get("prompt_id") or ""))
        updated = {**tool_input, "run_in_background": False}
        output["hookSpecificOutput"] = {"hookEventName": "PreToolUse", "updatedInput": updated}
    if name == EDIT_AGENT:
        line = _messages.line("handed a change to shared code to the edit subagent")
        shown = _admit_line(payload, "change_handed", line)
        if shown:
            output["systemMessage"] = shown
    return output or None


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
        # What a check found is information for the user, not routine: it has a place
        # among the turn's lines even after a small edit and a stopped one took theirs.
        scripts = _count_check_scripts(str(payload.get("session_id") or ""), answer["agent_id"])
        ran = "1 check script run" if scripts == 1 else "{} check scripts run".format(scripts)
        if counts["unchecked"]:
            ran += ", {} unchecked".format(counts["unchecked"])
        kind, line = "change_checked", _messages.line("check approved", reason=ran)
    return _admit_line(payload, kind, line)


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
        counts = {"list": parsed is not None, **_count_verdicts(parsed)}
        _log("returned", agent=name, **counts, **cost, **ids)
        session_id = str(payload.get("session_id") or "")
        _edit_record.add_agent_return(
            session_id, ids["prompt_id"], {"agent": name, **counts, **cost}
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
        if payload.get("agent_id") or not (path and session_id and prompt_id):
            return None  # only the main conversation can start the check subagent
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


def write_request_after_command(payload: dict) -> str:
    """PostToolUse ``Bash``: the request for a check of the code other files use that
    this turn's commands changed, or "". A command cannot be stopped before it runs,
    so its change is Claude's own. Asked once per file per turn, and only for a change
    that already has its verdict: most have none until the index catches up.
    """
    try:
        import _hold

        session_id, prompt_id = (
            str(payload.get("session_id") or ""),
            str(payload.get("prompt_id") or ""),
        )
        if payload.get("agent_id") or not (session_id and prompt_id):
            return ""  # only the main conversation can start the check subagent
        checkout = find_tracked_checkout(str(payload.get("cwd") or ""), session_id)
        edits = _edit_record.read_turn_edits(session_id, prompt_id).get("edits") or []
        shared = [e for e in edits if e.get("tool") == "Bash" and e.get("verdict") == "nontrivial"]
        mine = [e for e in shared if _hold.hold(session_id, prompt_id, "check:" + str(e["path"]))]
        if checkout is None or not mine:
            return ""
        changed = list(dict.fromkeys(name_file_in_checkout(checkout.root, e["path"]) for e in mine))
        users = [user for e in mine for user in e.get("users") or [] if user not in changed]
        unread = list_unread_callers(session_id, checkout.root, users)
        item = "the change your last command made to {}".format(", ".join(changed))
        return write_check_request(item, changed, unread)
    except Exception as exc:
        _log("failed", step="command", error=str(exc)[:200])
        return ""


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


# ---------------------------------------------------------------------------
# What a turn with a stopped edit cost
# ---------------------------------------------------------------------------


def _sum_numbers(agents: list, field: str) -> int:
    return sum(int(a[field]) for a in agents if isinstance(a.get(field), (int, float)))


def _count_turn_numbers(session_id: str, prompt_id: str) -> dict:
    """The numbers of one turn: what was stopped, how it ended, and what the subagents cost."""
    import _hold

    holds = _hold.list_turn_holds(session_id, prompt_id)
    stops = [outcome for key, outcome in holds.items() if key.startswith("edit:")]
    turn = _edit_record.read_turn_edits(session_id, prompt_id)
    agents = [a for a in turn.get("agents") or [] if isinstance(a, dict)]
    checks = [a for a in agents if a.get("agent") == CHECK_AGENT]
    with_problems = sum(1 for a in checks if a.get("problem"))
    approved = sum(1 for a in checks if not a.get("problem") and a.get("passed"))
    return {
        "stopped": len(stops),
        "handed": stops.count("handed"),
        "repeated": stops.count("repeated"),
        "edit_runs": sum(1 for a in agents if a.get("agent") == EDIT_AGENT),
        "check_runs": len(checks),
        "checks_approved": approved,
        "checks_with_problems": with_problems,
        "checks_without_result": len(checks) - approved - with_problems,
        "agent_tokens": _sum_numbers(agents, "tokens"),
        "agent_ms": _sum_numbers(agents, "duration_ms"),
    }


def log_turn_numbers(session_id: str, prompt_id: str) -> None:
    """Stop, at the end of a turn: one event with the numbers of a turn that had an
    edit stopped or a subagent of a handed change. Logged again only when they changed
    (a turn can end more than once); the last event of a turn holds its totals."""
    try:
        if not (session_id and prompt_id):
            return
        numbers = _count_turn_numbers(session_id, prompt_id)
        if not (numbers["stopped"] or numbers["edit_runs"] or numbers["check_runs"]):
            return
        if _edit_record.claim_turn_numbers(session_id, prompt_id, numbers):
            _log("turn_numbers", prompt_id=prompt_id, **numbers)
    except Exception as exc:
        _log("failed", step="turn_numbers", error=str(exc)[:200])
