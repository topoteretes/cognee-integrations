"""What the hooks after an edit and after a Bash command do for the edits area
(SDK-2026a, SDK-2026b), in the one order that is right.

Both hooks do the same three things, and the order matters:

1. read which files the structure comparison waits for, before anything is recorded
   (the record of this change would replace what is waited for);
2. **record the change.** Nothing comes before it: an edit that is not recorded reads
   as "no edit";
3. with the time the hook has left, the extra work: what the edits before this one
   did to the structure, and the request for a check.

``edit-track.py`` and ``context-record.py`` call one function each and print what it
returns.
"""

from __future__ import annotations

import time

#: What the hook after a tool has in all, below its 5 s timeout in hooks.json.
HOOK_SECONDS = 4.0


def build_hook_output(lines: list, contexts: list, event: str = "PostToolUse", payload=None):
    """The output of a hook that shows ``lines`` to the user and adds ``contexts`` for
    Claude; None when both are empty. Claude Code shows only a top-level
    ``systemMessage``.

    With the hook's ``payload``, the contexts carry the credit line's instruction when
    the turn has not had it (``_credit``). It goes here, where Claude Code keeps the text
    from the user, and not with the texts themselves: the same check request is a Stop
    hook's block at ``_edit_handover.at_stop``, which is shown.
    """
    shown = [line for line in lines if line]
    added = [context for context in contexts if context]
    output = {}
    if added:
        context = "\n\n".join(added)
        if payload:
            import _credit

            context = _credit.add_instruction(
                context,
                str(payload.get("session_id") or ""),
                str(payload.get("prompt_id") or ""),
                str(payload.get("agent_id") or ""),
            )
        specific = {"hookEventName": event, "additionalContext": context}
        output["hookSpecificOutput"] = specific
    if shown:
        output["systemMessage"] = "\n".join(shown)
    return output or None


def _run_after_tool(payload: dict, record_change, build_request):
    """Read what is waited for, record with ``record_change``, then the extra work."""
    import _edit_structure

    hook_end = time.monotonic() + HOOK_SECONDS
    waited = _edit_structure.read_waited_files(str(payload.get("session_id") or ""))
    line = record_change(payload)
    finding = _edit_structure.collect_structure_finding(payload, waited, hook_end)
    request = build_request(payload)
    lines = [finding.line if finding else "", line]
    return build_hook_output(lines, [finding.context if finding else "", request], payload=payload)


def collect_structure_finding_now(payload: dict):
    """For a hook that records nothing itself, such as the one after a subagent
    returns: compare what is waited for, and give what is kept for this context."""
    import _edit_structure

    hook_end = time.monotonic() + HOOK_SECONDS
    waited = _edit_structure.read_waited_files(str(payload.get("session_id") or ""))
    return _edit_structure.collect_structure_finding(payload, waited, hook_end)


def run_after_edit_tool(payload: dict):
    """PostToolUse of an edit tool: the hook's output, or None."""
    import _edit_check
    import _edits

    def build_request(payload: dict) -> str:
        path = _edits.find_counted_edit_path(payload)
        return _edit_check.build_check_request_after_own_change(payload, path)

    return _run_after_tool(payload, _edits.track_edit, build_request)


def run_after_command(payload: dict):
    """PostToolUse ``Bash``, with the edits area on: the hook's output, or None."""
    import _command_edits
    import _edit_check

    shared = []  # this command's changes to code other files use, known once recorded

    def record_change(payload: dict) -> str:
        tracked = _command_edits.track_command_changes(payload)
        shared.extend(tracked.shared)
        return tracked.line

    def build_request(payload: dict) -> str:
        return _edit_check.build_check_request_after_command(payload, shared)

    return _run_after_tool(payload, record_change, build_request)
