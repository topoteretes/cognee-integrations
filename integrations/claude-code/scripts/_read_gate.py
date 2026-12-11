"""What happens to one read before it runs (SDK-2025).

``decide_read`` takes the payload of a PreToolUse hook and returns a ``Refusal``, or
None when the call goes through. It refuses one case so far: a read of content this
context has already read and that has not changed since, which is a whole file of
``MIN_REPEAT_BYTES`` or more, or a range of lines inside the lines already read.

A refusal happens once: the same read sent again goes through, and so does every
later one while the file stays as it is (``_claim_refusal``). The record of what a
context has read is ``_context_record``, kept apart for the main conversation and
each subagent. ``COGNEE_CODING_READS=false`` turns the area off. Any failure lets the
read through and only reaches hook.log.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

from _read_intent import FileRead, classify_read_intent

#: A repeated read of a whole file is refused from this size on.
MIN_REPEAT_BYTES = 4 * 1024

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


class Refusal(NamedTuple):
    """``reason`` is the text for Claude; ``line`` the one for the user, ``""`` if not shown."""

    reason: str
    line: str = ""


def _log(event: str, **detail) -> None:
    from _logfiles import append_event

    append_event(_HOOK_LOG, "_read_gate", event, **detail)


def _claim_refusal(session_id: str, context: str, key: str) -> bool:
    """True the first time ``key`` is refused in ``context``, and never again.

    This is the one place that says how often a refusal happens.
    """
    import _context_record as record

    return record.record_handled_target(session_id, context, key)


def _lines_read_before(intent: FileRead, stamp: dict, stored: dict, ranges: list) -> str:
    """Which lines the call repeats (``"the whole file"``, ``"lines 10 to 20"``), or ``""``."""
    if any(stored.get(key) != stamp[key] for key in ("size", "mtime_ns")):
        return ""  # never read, or changed since
    if intent.whole:
        whole = stored.get("whole") and stamp["size"] >= MIN_REPEAT_BYTES
        return "the whole file" if whole else ""
    if 0 < intent.first <= intent.last:
        inside = any(start <= intent.first and intent.last <= end for start, end in ranges)
        return "lines {} to {}".format(intent.first, intent.last) if inside else ""
    return ""


def _decide_file_read(intent: FileRead, payload: dict, session_id: str):
    import _context_record as record
    import _messages
    import _turn_lines

    agent_id = str(payload.get("agent_id") or "")
    context = record.context_name(agent_id)
    stamp = record.read_file_stamp(intent.path)
    if stamp is None:
        return None
    stored = record.stamps(session_id, context).get(intent.path) or {}
    ranges = record.reads(session_id, context).get(intent.path) or []
    repeated = _lines_read_before(intent, stamp, stored, ranges)
    if not repeated:
        return None
    tool = str(payload.get("tool_name") or "")
    key = "repeat:{}:{}:{}".format(intent.path, stamp["size"], stamp["mtime_ns"])
    if not _claim_refusal(session_id, context, key):
        _log("passed", reason="handled_before", tool=tool, target=intent.path)
        return None
    _log("refused", rule="repeat", tool=tool, target=intent.path, lines=repeated)
    line = _messages.line(
        "skipped a repeated read of " + os.path.basename(intent.path),
        reason="unchanged since this context read it",
    )
    shown = _turn_lines.admit_chat_line(
        session_id, str(payload.get("prompt_id") or ""), "read_skipped", line, agent_id=agent_id
    )
    reason = (
        "You already read `{}` ({}) in this context and it has not changed since. "
        "If that text is no longer in your context, repeat this read and it goes through."
    ).format(intent.path, repeated)
    return Refusal(reason, shown)


def decide_read(payload: dict):
    """The ``Refusal`` of this tool call, or None when it goes through."""
    try:
        session_id = str(payload.get("session_id") or "")
        intent = classify_read_intent(
            str(payload.get("tool_name") or ""),
            payload.get("tool_input"),
            str(payload.get("cwd") or ""),
        )
        if intent is None or not session_id:
            return None
        from config import coding_area_enabled

        if not coding_area_enabled("reads"):
            return None
        if isinstance(intent, FileRead):
            return _decide_file_read(intent, payload, session_id)
        return None
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
        return None


def build_refusal_output(refusal: Refusal) -> dict:
    """The PreToolUse output that refuses the call: the reason for Claude, the line for the user."""
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": refusal.reason,
        }
    }
    if refusal.line:
        # Claude Code shows only a top-level systemMessage.
        output["systemMessage"] = refusal.line
    return output
