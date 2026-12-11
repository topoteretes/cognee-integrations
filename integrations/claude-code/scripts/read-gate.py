#!/usr/bin/env python3
"""Refuse a read that adds nothing to the context (``_read_gate``).

PreToolUse ``Bash``, ``Grep`` and ``Glob``, synchronous: only such a hook can refuse a
call. For ``Read`` the same decision runs inside ``file-context.py``, so that each
call has one hook that decides. It runs before every Bash command, so a command that
is not a read loads ``_read_intent`` and nothing else. Silent unless it refuses.
"""

from __future__ import annotations

import json
import sys


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    import _read_gate

    refusal = _read_gate.decide_read(payload)
    if refusal:
        print(json.dumps(_read_gate.build_refusal_output(refusal)))


if __name__ == "__main__":
    main()
