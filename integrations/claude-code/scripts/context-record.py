#!/usr/bin/env python3
"""Keep the record of what each context has read (``_context_record``).

PostToolUse ``Read``, synchronous so the record is current for the next hook: the
lines the tool returned, for the main conversation or the subagent named by
``agent_id``. SessionStart ``clear``/``compact``: empty the main conversation's
record. Coding memory only; silent, and a failure only reaches hook.log.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from _logfiles import append_line
from config import coding_memory_enabled
from event_names import event_fields

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


def _log(event: str, **detail) -> None:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    line = {"ts": stamp, "event": event, **event_fields(event, "context-record"), "detail": detail}
    append_line(_HOOK_LOG, json.dumps(line, default=str))


def handle(payload: dict) -> None:
    import _context_record as record

    session_id = str(payload.get("session_id") or "")
    event = payload.get("hook_event_name")
    if session_id and event == "PostToolUse" and payload.get("tool_name") == "Read":
        path = str((payload.get("tool_input") or {}).get("file_path") or "")
        response = payload.get("tool_response")
        info = response.get("file") if isinstance(response, dict) else None
        try:
            first, count = int(info["startLine"]), int(info["numLines"])
        except (TypeError, KeyError, ValueError):
            first, count = 0, 0  # a read without line numbers: the file only
        if path:
            context = record.context_name(str(payload.get("agent_id") or ""))
            record.note_read(session_id, context, path, first, first + count - 1)
    elif session_id and event == "SessionStart" and payload.get("source") in ("clear", "compact"):
        record.reset(session_id)


def main() -> None:
    if not coding_memory_enabled():
        return
    try:
        handle(json.loads(sys.stdin.read() or "{}"))
    except Exception as exc:
        _log("failed", error=str(exc)[:200])


if __name__ == "__main__":
    main()
