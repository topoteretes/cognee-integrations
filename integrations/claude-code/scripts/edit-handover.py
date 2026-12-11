#!/usr/bin/env python3
"""Keep the edit and check subagents in the foreground, and act on their return
(``_edit_handover``).

PreToolUse and PostToolUse of ``Agent``, both synchronous: only such a hook can
rewrite a call, or hand Claude context when a subagent has returned. It ends at once
for any other subagent, and with the edits area off.
"""

from __future__ import annotations

import json
import os
import sys

#: ``_plugin_common.OBSERVER_CHILD_ENV``, spelled out as in ``read-gate.py``.
OBSERVER_CHILD_ENV = "COGNEE_OBSERVER_CHILD"
#: ``_edit_stop.EDIT_AGENT`` and ``CHECK_AGENT``, spelled out: this script ends for any
#: other subagent before it loads the plugin. A test holds the two together.
_AGENTS = ("cognee-edit", "cognee-check")


def main() -> None:
    if os.environ.get(OBSERVER_CHILD_ENV, "").strip():
        return
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    started = str(tool_input.get("subagent_type") or "") if isinstance(tool_input, dict) else ""
    if not started.endswith(_AGENTS):
        return
    import _edit_area

    if not _edit_area.is_area_on():
        return
    import _edit_handover

    if payload.get("hook_event_name") == "PreToolUse":
        output = _edit_handover.keep_agent_in_foreground(payload)
    else:
        output = _edit_handover.act_on_subagent_return(payload)
    if output:
        print(json.dumps(output))


if __name__ == "__main__":
    main()
