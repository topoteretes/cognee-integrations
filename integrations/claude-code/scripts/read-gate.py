#!/usr/bin/env python3
"""Refuse a read that adds nothing, or add memory to a search (``_read_gate``).

PreToolUse ``Bash``, ``Grep`` and ``Glob``, synchronous: only such a hook can refuse a
call or add text before it runs. For ``Read`` the same decision runs inside
``file-context.py``, so that each call has one hook that decides. It runs before every
Bash command, so a command that is not a read loads ``_read_intent`` and nothing else.
Python output during the decision goes to stderr so stdout holds only the hook JSON.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys

#: ``_plugin_common.OBSERVER_CHILD_ENV``, spelled out: this hook does not load that
#: module for a command that is not a read. A test holds the two together.
OBSERVER_CHILD_ENV = "COGNEE_OBSERVER_CHILD"


def main() -> None:
    if os.environ.get(OBSERVER_CHILD_ENV, "").strip():
        # Inside the Claude process that serves the local server's own LLM calls. A
        # hook that asked that server something there would wait on itself.
        return
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    import _read_gate

    with contextlib.redirect_stdout(sys.stderr):
        decision = _read_gate.decide_read(payload)
    if decision:
        print(json.dumps(_read_gate.build_hook_output(decision)))


if __name__ == "__main__":
    main()
