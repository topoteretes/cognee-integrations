#!/usr/bin/env python3
"""Keep the record of what each context has read (``_context_record``).

PostToolUse ``Read``, synchronous so the record is current for the next hook: the
lines the tool returned, for the main conversation or the subagent named by
``agent_id``. SessionStart ``clear``/``compact``: empty the record of the context
the event names, the main conversation's unless it carries an ``agent_id``. Coding
memory only; silent, and a failure only reaches hook.log.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from _logfiles import append_event
from config import coding_memory_enabled

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "context-record", event, **detail)


def _context(payload: dict) -> str:
    import _context_record as record

    return record.context_name(str(payload.get("agent_id") or ""))


def _record_read(payload: dict) -> None:
    """PostToolUse ``Read``: add the lines the tool returned to the context's record."""
    import _context_record as record

    path = str((payload.get("tool_input") or {}).get("file_path") or "")
    response = payload.get("tool_response")
    info = response.get("file") if isinstance(response, dict) else None
    try:
        first, count = int(info["startLine"]), int(info["numLines"])
    except (TypeError, KeyError, ValueError):
        first, count = 0, 0  # a read without line numbers: the file only
        if isinstance(response, dict) and response.get("type", "text") == "text":
            # A text read always had them: the host may have renamed the fields.
            fields = sorted(map(str, info))[:10] if isinstance(info, dict) else []
            _log("read_without_lines", fields=fields)
    if path:
        record.record_lines_read(
            str(payload["session_id"]), _context(payload), path, first, first + count - 1
        )


def _clear_after_compaction(payload: dict) -> None:
    """SessionStart ``clear``/``compact``: empty the record of the context the event names."""
    import _context_record as record

    record.clear_record(str(payload["session_id"]), _context(payload))


def main() -> None:
    if not coding_memory_enabled():
        return
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        event = payload.get("hook_event_name")
        if not payload.get("session_id"):
            return
        if event == "PostToolUse" and payload.get("tool_name") == "Read":
            _record_read(payload)
        elif event == "SessionStart" and payload.get("source") in ("clear", "compact"):
            _clear_after_compaction(payload)
    except Exception as exc:
        _log("failed", error=str(exc)[:200])


if __name__ == "__main__":
    main()
