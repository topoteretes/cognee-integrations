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
        import _edit_handover
        import _edit_stop

        output = _edit_handover.refuse_write_outside_adhoc(payload)
        if not output:
            kept = _edits.save_file_before_edit(payload)
            refusal = _edit_stop.decide_edit(payload, kept)
            if refusal:
                from _read_gate import build_hook_output

                output = build_hook_output(refusal)
        if output:
            print(json.dumps(output))
        return
    import _edit_handover
    import _edit_structure
    import _server_wait

    deadline = _server_wait.start_deadline()
    waited = _edit_structure.read_waited_files(str(payload.get("session_id") or ""))
    # The record first. Then, with the time that is left, what the edits before this
    # one did to the structure, now that the index has them.
    line = _edits.track_edit(payload)
    finding = _edit_structure.collect_findings(payload, waited, deadline)
    # After a change Claude made itself to code other files use: ask for the check.
    path = _edits.find_counted_edit_path(payload)
    request = _edit_handover.write_request_after_own_change(payload, path) or {}
    asked = (request.get("hookSpecificOutput") or {}).get("additionalContext", "")
    context = "\n\n".join(text for text in (finding.context if finding else "", asked) if text)
    lines = [text for text in (finding.line if finding else "", line) if text]
    output = {}
    if context:
        output["hookSpecificOutput"] = {
            "hookEventName": "PostToolUse",
            "additionalContext": context,
        }
    if lines:
        output["systemMessage"] = "\n".join(lines)  # Claude Code shows only this field
    if output:
        print(json.dumps(output))


if __name__ == "__main__":
    main()
