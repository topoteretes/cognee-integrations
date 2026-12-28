#!/usr/bin/env python3
"""Keep the edit and check subagents in the foreground, and act on their return
(``_edit_handover``).

PreToolUse and PostToolUse of ``Agent``, both synchronous: only such a hook can
rewrite a call, or hand Claude context when a subagent has returned. In the
background (SDK-2158), also SubagentStop of the two, which reads the answer, and
UserPromptSubmit, which tells Claude what a return has to say, and PostToolUse of
``SendMessage``, which keeps a message Claude sent the edit subagent. It ends at once
for any other subagent, for a prompt or a message in a session that started neither in
the background, and with the edits area off.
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
    if not isinstance(payload, dict):
        return
    event = payload.get("hook_event_name")
    message = payload.get("tool_name") == "SendMessage"
    if message and event != "PostToolUse":
        return
    if event == "UserPromptSubmit" or message:
        from _injection_ledger import session_dir

        session_id = str(payload.get("session_id") or "")
        # Nothing was ever started in the background in this session: nothing to tell,
        # and nobody a message could have gone to.
        if not session_id or not (session_dir(session_id) / "handover.json").is_file():
            return
    else:
        named = payload.get("agent_type") if event == "SubagentStop" else ""
        tool_input = payload.get("tool_input")
        if not named and isinstance(tool_input, dict):
            named = tool_input.get("subagent_type")
        if not str(named or "").endswith(_AGENTS):
            return
    import _edit_area

    if not _edit_area.is_area_on():
        return
    import _edit_handover

    if event == "PreToolUse":
        output = _edit_handover.keep_agent_in_foreground(payload)
    elif event == "SubagentStop":
        output = _edit_handover.act_on_background_return(payload)
    elif event == "UserPromptSubmit":
        output = _edit_handover.deliver_at_prompt(payload)
    elif message:
        output = _edit_handover.record_message_to_edit_agent(payload)
    else:
        output = _edit_handover.act_on_subagent_return(payload)
    if output:
        print(json.dumps(output))


if __name__ == "__main__":
    main()
