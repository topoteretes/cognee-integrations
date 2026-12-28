"""A subagent's final answer, wherever Claude Code put it.

Claude Code used to give a subagent's answer as its last text: in the ``Agent``
call's ``content`` and in SubagentStop's ``last_assistant_message``. Newer
versions have a subagent hand its answer back with the ``SubagentHandback``
tool. The answer then reaches Claude as a message of its own, and:

- the ``Agent`` call's ``content`` only says that the answer was delivered as a
  message; the answer itself is in the result's ``handbackReport``;
- the subagent's last message is that tool call, so ``last_assistant_message``
  is empty.

The hand-back call stays in the subagent's own transcript. ``answer`` takes the
text the hook was given when it holds a conclusion list, and otherwise the
hand-back in that transcript. It also says where the answer was found, for the
log: ``handback`` (the call's ``handbackReport``), ``content`` (the call's
``content``), ``last_message`` (SubagentStop's ``last_assistant_message``) or
``transcript``.

``still_working`` says whether Claude Code still lists a subagent at work in the
background: the edit handover and the review both ask it (SDK-2158).
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

HANDBACK_TOOL = "SubagentHandback"
_AGENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
# A hand-back is a few kilobytes; a transcript line far longer than this is a tool
# result (a file, a command's output) that cannot be the hand-back call.
_MAX_LINE = 2 * 1024 * 1024


def read_tool_response(response) -> tuple:
    """``(text, where)``: the answer in an ``Agent`` call's result.
    ``handbackReport.text`` when the subagent handed its answer back (``handback``),
    otherwise the text of ``content`` (``content``)."""
    if not isinstance(response, dict):
        return "", "content"
    report = response.get("handbackReport")
    if isinstance(report, dict) and isinstance(report.get("text"), str) and report["text"]:
        return report["text"], "handback"
    content = response.get("content")
    if isinstance(content, list):
        content = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    return (content if isinstance(content, str) else ""), "content"


def transcript_path(payload: dict, agent_id: str) -> str:
    """The subagent's transcript: SubagentStop's ``agent_transcript_path``, or else
    ``<session transcript without .jsonl>/subagents/agent-<agent_id>.jsonl``."""
    given = payload.get("agent_transcript_path")
    if isinstance(given, str) and given:
        return given
    session = payload.get("transcript_path")
    if not (isinstance(session, str) and session.endswith(".jsonl")):
        return ""
    if not _AGENT_ID.match(agent_id or ""):
        return ""
    return str(Path(session[: -len(".jsonl")]) / "subagents" / "agent-{}.jsonl".format(agent_id))


def _handback_calls(line: str) -> list:
    """``(tool_use_id, message)`` of each hand-back call in one transcript line."""
    if HANDBACK_TOOL not in line:
        return []
    try:
        row = json.loads(line)
    except ValueError:
        return []
    message = row.get("message") if isinstance(row, dict) else None
    blocks = message.get("content") if isinstance(message, dict) else None
    calls = []
    for block in blocks if isinstance(blocks, list) else []:
        if not (isinstance(block, dict) and block.get("type") == "tool_use"):
            continue
        tool_input = block.get("input")
        if block.get("name") == HANDBACK_TOOL and isinstance(tool_input, dict):
            text = tool_input.get("message")
            if isinstance(text, str) and text:
                calls.append((str(block.get("id") or ""), text))
    return calls


def _accepted_calls(line: str, waiting: set) -> set:
    """The ids, among ``waiting``, of the hand-back calls this line's results accepted."""
    if not any(call_id and call_id in line for call_id in waiting):
        return set()
    try:
        row = json.loads(line)
    except ValueError:
        return set()
    message = row.get("message") if isinstance(row, dict) else None
    blocks = message.get("content") if isinstance(message, dict) else None
    accepted = set()
    for block in blocks if isinstance(blocks, list) else []:
        if not (isinstance(block, dict) and block.get("type") == "tool_result"):
            continue
        if block.get("tool_use_id") in waiting and not block.get("is_error"):
            accepted.add(block["tool_use_id"])
    return accepted


def handback_in_transcript(path: str) -> str:
    """The answer a subagent handed back, from its transcript: the last hand-back
    Claude Code accepted, or else the last one it made (its result may not be
    written yet). "" when there is none or the file cannot be read."""
    if not path:
        return ""
    calls, accepted = [], set()
    try:
        with open(path, encoding="utf-8", errors="replace") as transcript:
            for line in transcript:
                if len(line) > _MAX_LINE:
                    continue
                calls.extend(_handback_calls(line))
                accepted |= _accepted_calls(line, {call_id for call_id, _ in calls} - accepted)
    except OSError:
        return ""
    for call_id, text in reversed(calls):
        if call_id in accepted:
            return text
    return calls[-1][1] if calls else ""


def answer(text: str, where: str, payload: dict, agent_id: str) -> tuple:
    """``(answer, where)``: ``text``, found at ``where``, when it holds a conclusion
    list; otherwise the hand-back in the subagent's transcript, with a list or without
    (``transcript``): a subagent that handed its answer back has ended, whatever it
    wrote; otherwise ``text`` and ``where`` all the same."""
    import _conclusions

    if _conclusions.parse(text) is not None:
        return text, where
    handed = handback_in_transcript(transcript_path(payload, agent_id))
    if handed:
        return handed, "transcript"
    return text, where


#: How many of the ids Claude Code lists at work a log event keeps.
LISTED_IN_LOG = 20


def tasks_at_work(payload: dict):
    """The ids of the work Claude Code lists as still in flight, from the Stop payload's
    ``background_tasks`` (SDK-2158). A subagent's id there is its agent id, the one its
    hooks carry: Claude Code's task notifications name it so.

    None when the payload has no such list (a Claude Code from before it): each caller
    then decides from what it knows of its own subagents.
    """
    tasks = payload.get("background_tasks") if isinstance(payload, dict) else None
    if not isinstance(tasks, list):
        return None
    return {str(task.get("id") or "") for task in tasks if isinstance(task, dict)} - {""}


def still_working(payload: dict, agent_id: str, launched: float, limit: float):
    """Whether one subagent still works in the background: True while Claude Code lists
    ``agent_id`` at work; False once it does not, or ``limit`` seconds after ``launched``
    (a subagent that hangs must not keep what waits for it waiting for ever); None when
    the payload has no such list. By id only: two subagents of one type are two."""
    ids = tasks_at_work(payload)
    if ids is None:
        return None
    if time.time() - float(launched or 0) > limit:
        return False
    return agent_id in ids


def listed_for_log(payload: dict):
    """The ids Claude Code lists at work, for a log event; None without the list."""
    ids = tasks_at_work(payload)
    return None if ids is None else sorted(ids)[:LISTED_IN_LOG]
