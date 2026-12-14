#!/usr/bin/env python3
"""Refuse a read that adds nothing, or add memory to a search (``_read_gate``).

PreToolUse ``Bash``, ``Grep`` and ``Glob``, synchronous: only such a hook can refuse a
call or add text before it runs. For ``Read`` the same decision runs inside
``file-context.py``, so that each call has one hook that decides. It runs before every
Bash command, so a command that is not a read loads ``_read_intent`` and nothing else.
Python output during the decision goes to stderr so stdout holds only the hook JSON.
Silent unless it refuses or adds something.

In coding memory (SDK-2026a) it also notes, before a Bash command, whose run of a
check script this is, and with the edits area on which files of the checkout are
changed.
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
        decision = _read_gate.choose_read_response(payload)
    if decision:
        print(json.dumps(_read_gate.build_hook_output(decision)))
    _prepare_for_command(payload)


def _prepare_for_command(payload: dict) -> None:
    """Before a Bash command, in coding memory: what the hooks after it need to know.

    In this hook, which runs before every Bash command anyway, so that neither step
    starts a process of its own for one.
    """
    import _edit_area

    if payload.get("tool_name") != "Bash" or not _edit_area.is_coding_memory_on():
        return
    tool_input = payload.get("tool_input")
    command = str(tool_input.get("command") or "") if isinstance(tool_input, dict) else ""
    if "cognee-" in command:
        # Whose run of a check script, or of cognee-enola, this is: for the manifest
        # the reviewers read, whether or not the edits area is on.
        import _run_notes

        _run_notes.leave_run_notes(payload)
    if _edit_area.is_area_on():
        # The checkout's changed files, so that the hook after the command can tell
        # which files it changed (``_command_edits``).
        import _command_edits

        _command_edits.save_changed_files_before_command(payload)


if __name__ == "__main__":
    main()
