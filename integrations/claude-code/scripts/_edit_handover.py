"""The two subagents of a handed change, seen from the main conversation (SDK-2026b).

A change to code other files use goes to the edit subagent (``_edit_stop``), and the
finished change to the check subagent (``_edit_check``). A hook cannot start a
subagent: it sees Claude's ``Agent`` call, before and after, and the subagent's end. So:

- ``keep_agent_in_foreground``, before the call: asks for the subagent to run in the
  foreground. Claude Code versions that start subagents in the background by
  default (2.1.198 and later) no longer read that request.
- ``act_on_subagent_return``, after the call: when the edit subagent returns, Claude
  is asked to start the check subagent; when the check subagent returns, its
  conclusion list becomes the user's line.
- In the background (SDK-2158), the call returns at once (``async_launched``): the
  launch is recorded. The subagent's SubagentStop reads its answer
  (``act_on_background_return``), and what the return has to say waits in
  ``sessions/<id>/handover.json`` for the main conversation's next hook that can say
  it: the prompt that brings the subagent's report (``deliver_at_prompt``), or else
  the turn's Stop (``at_stop``), which holds the turn once to ask for the check. A
  Stop while one of them still works says so, and the review waits for it.
- ``log_turn_numbers``, at the end of a turn: what its stopped edits cost.

The subagents are told apart by name (``_edit_stop.find_handover_agent_name``). The
reviewers of SDK-2028 have their own hook, which rewrites and refuses their calls:
the two never act on the same call.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import NamedTuple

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
from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_VERDICTS = ("problem", "passed", "unchecked")
#: The subagents started in the background, and what their returns still have to say.
_STATE_FILE = "handover.json"
_AGENTS_KEPT = 32
_ITEM_CHARS = 600
#: Without Claude Code's list of background work in the Stop payload (``background_tasks``),
#: a subagent launched this long ago and never heard of again is taken for gone.
_RUNNING_AT_MOST_SECONDS = 1800.0
#: How long the prompt that brings a subagent's report waits for that subagent's
#: SubagentStop, which Claude Code runs at the same moment.
REPORT_WAIT_SECONDS = 2.5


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


def _describe_check(session_id: str, agent_id: str, parsed) -> tuple:
    """``(line type, line)`` for a check that returned."""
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
        scripts = _count_check_scripts(session_id, agent_id)
        ran = "1 check script run" if scripts == 1 else "{} check scripts run".format(scripts)
        if counts["unchecked"]:
            ran += ", {} unchecked".format(counts["unchecked"])
        kind, line = "change_checked", _messages.line("check approved", reason=ran)
    return kind, line


def _build_check_line(payload: dict, answer: dict, parsed) -> str:
    """The user's line for a check that returned, as the turn shows it."""
    kind, line = _describe_check(str(payload.get("session_id") or ""), answer["agent_id"], parsed)
    return _admit_chat_line_from_payload(payload, kind, line)


def act_on_subagent_return(payload: dict):
    """PostToolUse ``Agent``: the hook's output for the return of one of the two
    subagents, or None. Never raises."""
    try:
        name = find_handover_agent_name(_read_tool_input(payload).get("subagent_type"))
        if not name:
            return None
        if is_background_launch(payload.get("tool_response")):
            _record_launch(payload, name)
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
# The two subagents in the background (SDK-2158)
# ---------------------------------------------------------------------------


def _state_path(session_id: str) -> Path:
    return session_dir(session_id) / _STATE_FILE


def _load_state(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if not isinstance(record, dict) or not isinstance(record.get("agents"), dict):
        record = {"agents": {}, "pending": []}
    if not isinstance(record.get("pending"), list):
        record["pending"] = []
    return record


def _change_state(session_id: str, change):
    """Run ``change(record)`` on the session's handover record under its lock, and save."""
    path = _state_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_name(path.name + ".lock"), timeout=1.0) as acquired:
        if not acquired:
            raise OSError("handover record is busy")
        record = _load_state(path)
        result = change(record)
        atomic_json(path, record)
    return result


def is_background_launch(response) -> bool:
    """Whether an ``Agent`` call's result is a subagent started in the background, not
    its return: Claude Code answers at once with ``status: async_launched``."""
    return isinstance(response, dict) and (
        response.get("status") == "async_launched" or response.get("isAsync") is True
    )


def _record_launch(payload: dict, name: str) -> None:
    """PostToolUse of an ``Agent`` call that started one of the two in the background."""
    response = payload.get("tool_response")
    agent_id = str(response.get("agentId") or "") if isinstance(response, dict) else ""
    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    item = str(_read_tool_input(payload).get("prompt") or "")[:_ITEM_CHARS]

    def launch(record: dict) -> None:
        agents = record["agents"]
        agents[agent_id] = {
            "agent": name,
            "prompt_id": prompt_id,
            "item": item,
            "launched": time.time(),
        }
        for old in list(agents)[:-_AGENTS_KEPT]:
            agents.pop(old, None)

    if session_id and agent_id:
        _change_state(session_id, launch)
    _log("launched", agent=name, agent_id=agent_id, prompt_id=prompt_id)


def act_on_background_return(payload: dict) -> None:
    """SubagentStop of the edit or the check subagent: when it was started in the
    background, read its answer and keep what its return has to say. Never raises.

    A subagent in the foreground is left to its ``Agent`` call's PostToolUse, which
    comes after this hook. The SubagentStop of a subagent in the background carries
    the ``prompt_id`` of the turn that will bring its report: its edits are recorded
    under the turn that started it, kept with its launch.

    In auto mode a subagent that ends without handing its answer back is asked to
    hand it back, and stops a second time (seen in a real session, SDK-2158). A stop
    without a conclusion list and without a hand-back is kept aside
    (``stopped_early``): the next stop replaces it. When none comes, it is the
    answer, told at the prompt that brings the report or at the first Stop where the
    subagent no longer works (``_settle_stopped_early``).
    """
    try:
        name = find_handover_agent_name(payload.get("agent_type"))
        session_id, agent_id = (
            str(payload.get("session_id") or ""),
            str(payload.get("agent_id") or ""),
        )
        if not (name and session_id and agent_id) or not _state_path(session_id).is_file():
            return
        launched = _load_state(_state_path(session_id))["agents"].get(agent_id)
        if not isinstance(launched, dict) or launched.get("returned"):
            return
        import _agent_report
        import _conclusions

        last = str(payload.get("last_assistant_message") or "")
        text, found_in = _agent_report.answer(last, "last_message", payload, agent_id)
        parsed = _conclusions.parse(text)
        counts = {"list": parsed is not None, **_count_conclusions_by_verdict(parsed)}
        prompt_id = str(launched.get("prompt_id") or "")
        item = {"agent": name, "agent_id": agent_id, "prompt_id": prompt_id}
        item["item"] = str(launched.get("item") or "")
        if name == CHECK_AGENT:
            item["kind"], item["line"] = _describe_check(session_id, agent_id, parsed)
        # The last stop: it holds a list, or the subagent handed its answer back.
        final = parsed is not None or found_in != "last_message"
        entry = {"agent": name, **counts, "tokens": None, "duration_ms": None}

        def returned(record: dict) -> bool:
            agent = record["agents"].get(agent_id)
            if not isinstance(agent, dict) or agent.get("returned"):
                return False
            if final:
                agent.pop("stopped_early", None)
                agent["returned"] = time.time()
                record["pending"].append(item)
            else:
                agent["stopped_early"] = {"at": time.time(), "item": item, "entry": entry}
            return True

        if not _change_state(session_id, returned):
            return
        _log(
            "returned",
            agent=name,
            **counts,
            found_in=found_in,
            background=True,
            prompt_id=prompt_id,
            returned_in=str(payload.get("prompt_id") or ""),
            agent_id=agent_id,
            final=final,
        )
        if final:
            _edit_record.add_agent_return(session_id, prompt_id, entry)
    except Exception as exc:
        _log("failed", step="background_return", error=str(exc)[:200])


def _settle_stopped_early(session_id: str, agent_ids) -> None:
    """Take as returned the subagents among ``agent_ids`` that stopped without a list
    and did not stop again: the answer they stopped with is the one there is."""
    settled: list = []

    def settle(record: dict) -> None:
        for agent_id in agent_ids:
            agent = record["agents"].get(agent_id)
            if not isinstance(agent, dict) or agent.get("returned"):
                continue
            early = agent.pop("stopped_early", None)
            if not isinstance(early, dict) or not isinstance(early.get("item"), dict):
                continue
            agent["returned"] = time.time()
            record["pending"].append(early["item"])
            settled.append((str(agent.get("prompt_id") or ""), early.get("entry")))

    if agent_ids:
        _change_state(session_id, settle)
    for prompt_id, entry in settled:
        if isinstance(entry, dict):
            _edit_record.add_agent_return(session_id, prompt_id, entry)


def _take_pending(session_id: str) -> list:
    """The returns that wait to be told, taken once."""
    path = _state_path(session_id)
    if not path.is_file() or not _load_state(path)["pending"]:
        return []

    def take(record: dict) -> list:
        waiting, record["pending"] = record["pending"], []
        return waiting

    return [item for item in _change_state(session_id, take) if isinstance(item, dict)]


def _deliver(payload: dict, items: list, hook: str) -> tuple:
    """``(lines, contexts)`` the main conversation's hook gives for these returns."""
    lines, contexts = [], []
    for item in items:
        agent = str(item.get("agent") or "")
        if agent == CHECK_AGENT and item.get("line"):
            kind = str(item.get("kind") or "problem")
            lines.append(_admit_chat_line_from_payload(payload, kind, str(item["line"])))
        elif agent == EDIT_AGENT:
            request = _edit_check.build_check_request_after_background_edit(
                payload,
                str(item.get("agent_id") or ""),
                str(item.get("prompt_id") or ""),
                str(item.get("item") or ""),
            )
            if request:
                contexts.append(request)
        _log(
            "delivered",
            agent=agent,
            agent_id=str(item.get("agent_id") or ""),
            hook=hook,
            prompt_id=str(payload.get("prompt_id") or ""),
        )
    return [line for line in lines if line], contexts


def deliver_at_prompt(payload: dict):
    """UserPromptSubmit: what the subagents that returned in the background have to tell,
    as the hook's output, or None. Never raises.

    The prompt that brings a subagent's report comes at the moment its SubagentStop
    runs: when the prompt names a subagent that has not returned yet, the hook waits
    up to ``REPORT_WAIT_SECONDS`` for its return. What comes later is told at Stop. A
    named subagent that stopped without a list and did not stop again is taken as
    returned with the answer it stopped with.
    """
    try:
        session_id = str(payload.get("session_id") or "")
        if payload.get("agent_id") or not session_id:
            return None
        path = _state_path(session_id)
        if not path.is_file():
            return None
        prompt = str(payload.get("prompt") or "")
        agents = _load_state(path)["agents"]
        awaited = [
            key
            for key, agent in agents.items()
            if isinstance(agent, dict) and not agent.get("returned") and key in prompt
        ]
        end = time.monotonic() + REPORT_WAIT_SECONDS
        while awaited and time.monotonic() < end:
            time.sleep(0.1)
            agents = _load_state(path)["agents"]
            awaited = [key for key in awaited if not (agents.get(key) or {}).get("returned")]
        _settle_stopped_early(session_id, awaited)
        items = _take_pending(session_id)
        if not items:
            return None
        import _edit_after

        lines, contexts = _deliver(payload, items, "UserPromptSubmit")
        return _edit_after.build_hook_output(lines, contexts, event="UserPromptSubmit")
    except Exception as exc:
        _log("failed", step="deliver_at_prompt", error=str(exc)[:200])
        return None


class AtStop(NamedTuple):
    """What the Stop hook does for the two subagents: show ``lines``; hold the turn with
    ``block`` as the reason; ``waiting`` names those still working in the background."""

    lines: tuple = ()
    block: str = ""
    waiting: tuple = ()


def _at_work(payload: dict, agents: dict) -> list:
    """The ids of the subagents launched in the background that have not returned and
    still work.

    Claude Code's ``background_tasks`` says which are still at work; without it, one
    launched less than ``_RUNNING_AT_MOST_SECONDS`` ago counts, unless it has stopped.
    """
    tasks = payload.get("background_tasks")
    listed = None
    if isinstance(tasks, list):
        listed = {str(task.get("id") or "") for task in tasks if isinstance(task, dict)}
        listed |= {
            "type:" + find_handover_agent_name(task.get("agent_type"))
            for task in tasks
            if isinstance(task, dict) and find_handover_agent_name(task.get("agent_type"))
        }
    now, ids = time.time(), []
    for agent_id, agent in agents.items():
        if not isinstance(agent, dict) or agent.get("returned"):
            continue
        name = str(agent.get("agent") or "")
        if listed is None:
            recent = now - float(agent.get("launched") or 0) < _RUNNING_AT_MOST_SECONDS
            running = recent and not agent.get("stopped_early")
        else:
            running = agent_id in listed or "type:" + name in listed
        if running:
            ids.append(agent_id)
    return ids


def at_stop(payload: dict) -> AtStop:
    """Stop of the main conversation: tell what the subagents that returned in the
    background have to say, or that one still works. Never raises.

    A return of the edit subagent holds the turn, with the request for the check as the
    reason: Claude goes on and starts it. A check's line is only shown. While one of
    the two still works, the line says so and ``waiting`` names it: the review of the
    whole change waits for it.
    """
    try:
        session_id = str(payload.get("session_id") or "")
        if payload.get("agent_id") or not session_id or not _state_path(session_id).is_file():
            return AtStop()
        agents = _load_state(_state_path(session_id))["agents"]
        at_work = _at_work(payload, agents)
        early = [
            key
            for key, agent in agents.items()
            if isinstance(agent, dict) and agent.get("stopped_early") and key not in at_work
        ]
        _settle_stopped_early(session_id, early)
        items = _take_pending(session_id)
        lines, contexts = _deliver(payload, items, "Stop") if items else ([], [])
        if contexts:
            return AtStop(lines=tuple(lines), block="\n\n".join(contexts))
        waiting = []
        for key in at_work:
            name = str(agents[key].get("agent") or "")
            if name not in waiting:
                waiting.append(name)
        if waiting:
            import _messages

            short = [
                name[len("cognee-") :] if name.startswith("cognee-") else name for name in waiting
            ]
            who = " and ".join("the {} subagent".format(name) for name in short)
            line = _messages.line(
                "{} {} still working in the background".format(
                    who, "is" if len(waiting) == 1 else "are"
                ),
                reason="the review of the whole change waits for it",
            )
            lines.append(_admit_chat_line_from_payload(payload, "handover_waiting", line))
            _log("waiting", agents=waiting, prompt_id=str(payload.get("prompt_id") or ""))
        return AtStop(lines=tuple(line for line in lines if line), waiting=tuple(waiting))
    except Exception as exc:
        _log("failed", step="at_stop", error=str(exc)[:200])
        return AtStop()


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
