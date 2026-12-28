#!/usr/bin/env python3
"""The review's hooks other than Stop (``_review``, SDK-2028). Only while the review
area is on (coding memory, and ``COGNEE_CODING_REVIEW`` not off).

- PreToolUse (``Read|Grep|Glob|Bash|Write|Agent``): the reviewers' time limit,
  their write limit (the Write tool, and Bash commands that change files or git
  state), the time left for a Bash call, and a reviewer started in the
  foreground. Any other tool call leaves at once: nothing of the
  plugin is imported for it.
- SubagentStart and SubagentStop of a reviewer: which reviewer is working, and
  the conclusion list it returned.
- UserPromptSubmit: a prompt that brings a reviewer's report is noted as a report
  turn of its review, a review whose turn the user interrupted is closed, and a
  problem a reviewer proved after its turn had ended is given to Claude once.

Synchronous, so the record is current for the next hook. A failure only reaches
hook.log, and the tool call or the prompt goes through unchanged.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_REVIEWER = "cognee-review-"


def _log(event: str, **detail) -> None:
    from _logfiles import append_event

    append_event(_HOOK_LOG, "review-hook", event, **detail)


def _names_reviewer(payload: dict) -> bool:
    """Whether a PreToolUse payload is a reviewer's call, or a call that starts one."""
    if _REVIEWER in str(payload.get("agent_type") or ""):
        return True
    tool_input = payload.get("tool_input")
    started = tool_input.get("subagent_type") if isinstance(tool_input, dict) else ""
    return payload.get("tool_name") in ("Agent", "Task") and _REVIEWER in str(started or "")


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return
    event = payload.get("hook_event_name")
    if event == "PreToolUse" and not _names_reviewer(payload):
        return
    try:
        import _review

        if not _review.enabled():
            return
        if event == "PreToolUse":
            output = _review.guard(payload)
            if output:
                print(json.dumps(output))
        elif event == "SubagentStart":
            _review.reviewer_started(payload)
        elif event == "SubagentStop":
            _review.reviewer_returned(payload)
        elif event == "UserPromptSubmit":
            _review.note_report_turn(payload)
            _review.close_interrupted(payload)
            text = _review.late_context(payload)
            if text:
                output = {"hookEventName": "UserPromptSubmit", "additionalContext": text}
                print(json.dumps({"hookSpecificOutput": output}))
    except Exception as exc:
        _log("failed", hook=str(event), error=str(exc)[:200])


if __name__ == "__main__":
    main()
