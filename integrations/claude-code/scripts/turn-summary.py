#!/usr/bin/env python3
"""End a turn's Cognee lines (``_turn_lines``): Stop, synchronous.

Claude Code shows the line of a synchronous hook only, so this hook is synchronous
and does no more than read the turn's record: the lines that waited for the end of
the turn and fit its budget, then one summary line when a line was not shown.
Silent otherwise; a failure only reaches hook.log.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "turn-summary", event, **detail)


def main() -> None:
    try:
        import _turn_lines

        payload = json.loads(sys.stdin.read() or "{}")
        session_id = str(payload.get("session_id") or "")
        lines = _turn_lines.close_turn_and_collect_lines(
            session_id, str(payload.get("prompt_id") or "")
        )
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
        return
    if lines:
        print(json.dumps({"systemMessage": "\n".join(lines)}))


if __name__ == "__main__":
    main()
