#!/usr/bin/env python3
"""Record every edit of a turn and whether it is trivial (``_edits``).

PreToolUse and PostToolUse of the edit tools, both synchronous. Before the tool, the
file is kept as it is, and an edit to code that other files use is refused once
(``_edit_stop``); after it, the change is recorded with its verdict, and a trivial
edit to code shows one line. Silent otherwise, and a failure only reaches hook.log.

Claude Code starts this script at every edit of every session. With the area off it
ends once ``_edit_area`` has loaded the settings file, before it loads anything else of
the plugin, so that a session without coding memory pays for the start of the process
and one small file.
"""

from __future__ import annotations

import json
import os
import sys

#: ``_plugin_common.OBSERVER_CHILD_ENV``, spelled out as in ``read-gate.py``.
OBSERVER_CHILD_ENV = "COGNEE_OBSERVER_CHILD"


def main() -> None:
    if os.environ.get(OBSERVER_CHILD_ENV, "").strip():
        return  # inside the process that serves the local server's own LLM calls
    import _edit_area

    if not _edit_area.is_area_on():
        return
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    import _edit_handover

    # The edit subagent's edits belong to the turn that started it (SDK-2158).
    payload = _edit_handover.at_launch_turn(payload)
    if payload.get("hook_event_name") == "PreToolUse":
        output = _decide_before_edit(payload)
    else:
        import _edit_after

        output = _edit_after.run_after_edit_tool(payload)
    if output:
        print(json.dumps(output))


def _decide_before_edit(payload: dict):
    """Before an edit tool: keep the file, and stop the edit when it changes code
    other files use. The check subagent's edit tools are refused outside its folder."""
    import _edit_after
    import _edit_check
    import _edit_stop
    import _edits

    denied = _edit_check.deny_write_outside_adhoc(payload)
    if denied:
        return denied
    kept = _edits.save_file_before_edit(payload)
    decision = _edit_stop.decide_whether_to_stop_edit(payload, kept)
    if decision.refusal:
        from _read_gate import build_hook_output

        return build_hook_output(decision.refusal)
    return _edit_after.build_hook_output([decision.line], [], "PreToolUse")


if __name__ == "__main__":
    main()
