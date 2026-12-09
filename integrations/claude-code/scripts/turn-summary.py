#!/usr/bin/env python3
"""End a turn's Cognee lines (``_turn_lines``): Stop, synchronous.

Claude Code shows the line of a synchronous hook only, so this hook is synchronous
and does no more than read the turn's record: the lines that waited for the end of
the turn and fit its budget, then one summary line when a line was not shown.
Silent otherwise; a failure only reaches hook.log.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from _logfiles import append_line
from event_names import event_fields

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


def _log(event: str, **detail) -> None:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    fields = event_fields(event, "turn-summary")
    line = {"ts": stamp, "pid": os.getpid(), "event": event, **fields, "detail": detail}
    append_line(_HOOK_LOG, json.dumps(line, default=str))


def main() -> None:
    try:
        import _turn_lines

        payload = json.loads(sys.stdin.read() or "{}")
        session_id = str(payload.get("session_id") or "")
        lines = _turn_lines.end_of_turn(session_id, str(payload.get("prompt_id") or ""))
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
        return
    if lines:
        print(json.dumps({"systemMessage": "\n".join(lines)}))


if __name__ == "__main__":
    main()
