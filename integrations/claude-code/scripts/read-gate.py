#!/usr/bin/env python3
"""Refuse a read that adds nothing, or add memory to a search (``_read_gate``).

PreToolUse ``Bash``, ``Grep`` and ``Glob``, synchronous: only such a hook can refuse a
call or add text before it runs. For ``Read`` the same decision runs inside
``file-context.py``, so that each call has one hook that decides. It runs before every
Bash command, so a command that is not a read loads ``_read_intent`` and nothing else.
Silent unless it refuses or adds something.

With the edits area on (SDK-2026a) it also notes, before a Bash command that may
write, which files of the checkout are changed.
"""

from __future__ import annotations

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

    decision = _read_gate.decide_read(payload)
    if decision:
        print(json.dumps(_read_gate.build_hook_output(decision)))
    _keep_checkout_before_command(payload)


def _keep_checkout_before_command(payload: dict) -> None:
    """Before a Bash command that may write: note the checkout's changed files, so that
    the hook after it can tell which files the command changed (``_command_edits``).
    In this hook, which runs before every Bash command anyway, so that the edits area
    starts no process of its own for one."""
    import _edit_area

    if payload.get("tool_name") != "Bash" or not _edit_area.is_area_on():
        return
    import _adhoc
    import _command_edits

    _adhoc.announce_run(payload)  # so that a check script's run is recorded with its turn
    _command_edits.save_checkout_before_command(payload)


if __name__ == "__main__":
    main()
