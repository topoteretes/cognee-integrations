#!/usr/bin/env python3
"""Record every edit of a turn and whether it is trivial (``_edits``).

PreToolUse and PostToolUse of the edit tools, both synchronous. Before the tool, the
file is kept as it is, and an edit to code that other files use is refused once
(``_edit_stop``); after it, the change is recorded with its verdict, and a trivial
edit to code shows one line. Silent otherwise, and a failure only reaches hook.log.

Claude Code starts this script at every edit of every session. With the area off it
ends before it loads anything of the plugin, so that a session without coding memory
pays for the start of the process and nothing else.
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
    import _edits

    if payload.get("hook_event_name") == "PreToolUse":
        kept = _edits.save_file_before_edit(payload)
        import _edit_stop

        refusal = _edit_stop.decide_edit(payload, kept)
        if refusal:
            from _read_gate import build_hook_output

            print(json.dumps(build_hook_output(refusal)))
        return
    line = _edits.track_edit(payload)
    if line:
        print(json.dumps({"systemMessage": line}))  # Claude Code shows only this field


if __name__ == "__main__":
    main()
