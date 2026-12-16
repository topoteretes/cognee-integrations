"""The two subagents of a handed change, seen from the main conversation (SDK-2026b).

A change to code other files use goes to the edit subagent (``_edit_stop``), and the
finished change to the check subagent (``_edit_check``). A hook cannot start a
subagent or hear it return: it sees Claude's ``Agent`` call, before and after. So:

- ``keep_agent_in_foreground``, before the call: the subagent runs in the
  foreground. Claude Code starts one in the background unless told otherwise, and
  then the call returns at once, with nothing to act on.
- ``act_on_subagent_return``, after the call: when the edit subagent returns, Claude
  is asked to start the check subagent; when the check subagent returns, its
  conclusion list becomes the user's line.
- ``log_turn_numbers``, at the end of a turn: what its stopped edits cost.

The subagents are told apart by name (``_edit_stop.find_handover_agent_name``). The
reviewers of SDK-2028 have their own hook, which rewrites and refuses their calls:
the two never act on the same call.
"""

from __future__ import annotations

import json
from pathlib import Path

import _edit_check
import _edit_record
from _edit_stop import (
    CHECK_AGENT,
    EDIT_AGENT,
    HANDED,
    REPEATED,
    build_hold_key,
    find_handover_agent_name,
)
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_VERDICTS = ("problem", "passed", "unchecked")


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "_edit_handover", event, **detail)


def _read_tool_input(payload: dict) -> dict:
    tool_input = payload.get("tool_input")
    return tool_input if isinstance(tool_input, dict) else {}


def _admit_chat_line_from_payload(payload: dict, kind: str, line: str) -> str:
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
    name = find_handover_agent_name(tool_input.get("subagent_type"))
    if not name:
        return None
    output = {}
    if tool_input.get("run_in_background") is not False:
        _log("rewritten", agent=name, prompt_id=str(payload.get("prompt_id") or ""))
        updated = {**tool_input, "run_in_background": False}
        output["hookSpecificOutput"] = {"hookEventName": "PreToolUse", "updatedInput": updated}
    if name == EDIT_AGENT:
        line = _messages.line("handed a change to shared code to the edit subagent")
        shown = _admit_chat_line_from_payload(payload, "change_handed", line)
        if shown:
            output["systemMessage"] = shown
    return output or None


def _read_agent_answer(payload: dict) -> dict:
    """What a foreground ``Agent`` call returned: the answer's text, where it was
    found, the subagent's id, and what it cost.

    A subagent that hands its answer back (``SubagentHandback``) leaves the call's
    ``content`` without it: ``_agent_report`` finds it in the result's
    ``handbackReport`` or in the subagent's transcript."""
    import _agent_report

    response = payload.get("tool_response")
    response = response if isinstance(response, dict) else {}
    agent_id = str(response.get("agentId") or "")
    text, found_in = _agent_report.answer(
        *_agent_report.read_tool_response(response), payload, agent_id
    )
    return {
        "text": text,
        "found_in": found_in,
        "agent_id": agent_id,
        "tokens": response.get("totalTokens"),
        "duration_ms": response.get("totalDurationMs"),
    }


def _count_conclusions_by_verdict(parsed) -> dict:
    conclusions = parsed["conclusions"] if parsed else []
    return {v: sum(1 for c in conclusions if c["verdict"] == v) for v in _VERDICTS}


def _count_check_scripts(session_id: str, agent_id: str) -> int:
    """How many check scripts the subagent ran, from the session's manifest."""
    import _adhoc

    try:
        lines = _adhoc.manifest_path(session_id).read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    runs = [json.loads(line) for line in lines if line.strip()]
    return sum(1 for run in runs if agent_id and run.get("agent_id") == agent_id)


def _build_check_line(payload: dict, answer: dict, parsed) -> str:
    """The user's line for a check that returned, as the turn shows it."""
    import _messages

    counts = _count_conclusions_by_verdict(parsed)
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
    return _admit_chat_line_from_payload(payload, kind, line)


def act_on_subagent_return(payload: dict):
    """PostToolUse ``Agent``: the hook's output for the return of one of the two
    subagents, or None. Never raises."""
    try:
        name = find_handover_agent_name(_read_tool_input(payload).get("subagent_type"))
        if not name:
            return None
        import _conclusions
        import _edit_after

        answer = _read_agent_answer(payload)
        parsed = _conclusions.parse(answer["text"])
        counts = {"list": parsed is not None, **_count_conclusions_by_verdict(parsed)}
        cost = {"tokens": answer["tokens"], "duration_ms": answer["duration_ms"]}
        session_id, prompt_id = (
            str(payload.get("session_id") or ""),
            str(payload.get("prompt_id") or ""),
        )
        _log(
            "returned",
            agent=name,
            **counts,
            **cost,
            found_in=answer["found_in"],
            prompt_id=prompt_id,
            agent_id=answer["agent_id"],
        )
        _edit_record.add_agent_return(session_id, prompt_id, {"agent": name, **counts, **cost})
        # What the subagent's edits did to the structure is told here at the latest:
        # its own hooks compared, and kept what they found for the main conversation.
        finding = _edit_after.collect_structure_finding_now(payload)
        lines, contexts = ([finding.line], [finding.context]) if finding else ([], [])
        if name == CHECK_AGENT:
            line = _build_check_line(payload, answer, parsed)
            return _edit_after.build_hook_output([line, *lines], contexts)
        request = _edit_check.build_check_request_after_edit_agent(payload, answer["agent_id"])
        return _edit_after.build_hook_output(lines, [*contexts, request])
    except Exception as exc:
        _log("failed", step="return", error=str(exc)[:200])
        return None


# ---------------------------------------------------------------------------
# What a turn with a stopped edit cost
# ---------------------------------------------------------------------------


def _sum_numbers(agents: list, field: str) -> int:
    return sum(int(a[field]) for a in agents if isinstance(a.get(field), (int, float)))


def _count_turn_numbers(session_id: str, prompt_id: str) -> dict:
    """The numbers of one turn: what was stopped, how it ended, and what the subagents cost."""
    import _hold

    turn = _edit_record.read_turn_edits(session_id, prompt_id)
    stops = [str(path) for path in turn.get("stops") or []]
    holds = _hold.list_holds_of_turn(session_id, prompt_id)
    # How the stops of each file ended. Handed: the edit subagent made the change,
    # whatever the number of edits stopped for it. Repeated: Claude sent one of them
    # again; the others to that file were neither handed nor repeated.
    ended = {path: holds.get(build_hold_key(path)) for path in set(stops)}
    handed = sum(1 for path in stops if ended[path] == HANDED)
    repeated = sum(1 for outcome in ended.values() if outcome == REPEATED)
    agents = [a for a in turn.get("agents") or [] if isinstance(a, dict)]
    checks = [a for a in agents if a.get("agent") == CHECK_AGENT]
    with_problems = sum(1 for a in checks if a.get("problem"))
    approved = sum(1 for a in checks if not a.get("problem") and a.get("passed"))
    return {
        "stopped": len(stops),
        "handed": handed,
        "repeated": repeated,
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
