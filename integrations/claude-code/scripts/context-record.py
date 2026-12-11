#!/usr/bin/env python3
"""Keep the record of what each context has read (``_context_record``).

After each Read the hook records the lines returned to the main conversation or
the subagent named by ``agent_id``. It stores one path per file so the gate can
recognize a later Bash read of the same file. Only Read updates this record.
SessionStart
``clear``/``compact``: empty the record of the context the event names, the main
conversation's unless it carries an ``agent_id``. It runs for every session: the reads
area uses the record with and without coding memory. Only when both are off is there
nothing to keep it for. Silent, and a failure only reaches hook.log.

With the edits area on (SDK-2026a), after a Bash command it also records the files
the command changed as edits of the turn, and may show the line of a small edit.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


def _log(event: str, **detail) -> None:
    from _logfiles import append_event

    append_event(_HOOK_LOG, "context-record", event, **detail)


def _context(payload: dict) -> str:
    import _context_record as record

    return record.context_name(str(payload.get("agent_id") or ""))


def _record_read(payload: dict) -> None:
    """PostToolUse ``Read``: add the lines the tool returned to the context's record."""
    import _context_record as record
    from _read_intent import resolve_path

    path = str((payload.get("tool_input") or {}).get("file_path") or "")
    response = payload.get("tool_response")
    info = response.get("file") if isinstance(response, dict) else None
    try:
        first, count = int(info["startLine"]), int(info["numLines"])
    except (TypeError, KeyError, ValueError):
        first, count = 0, 0  # a read without line numbers: the file only
        if isinstance(response, dict) and response.get("type", "text") == "text":
            # A text read always had them: the host may have renamed the fields.
            fields = sorted(map(str, info))[:10] if isinstance(info, dict) else []
            _log("read_without_lines", fields=fields)
    if path:
        path = resolve_path(path, str(payload.get("cwd") or ""))
        record.record_lines_read(
            str(payload["session_id"]),
            _context(payload),
            path,
            first,
            first + count - 1,
            stamp=record.read_file_stamp(path),
            whole=count > 0 and count == info.get("totalLines"),
        )


def _clear_after_compaction(payload: dict) -> None:
    """SessionStart ``clear``/``compact``: empty the record of the context the event names."""
    import _context_record as record

    record.clear_record(str(payload["session_id"]), _context(payload))


def _track_command_changes(payload: dict) -> None:
    """PostToolUse ``Bash``, with the edits area on: record the files the command changed
    as edits of the turn (``_command_edits``), and show the line of a small one."""
    import _edit_area

    if not _edit_area.is_area_on():
        return
    import _command_edits
    import _edit_structure
    import _server_wait

    deadline = _server_wait.start_deadline()
    waited = _edit_structure.read_waited_files(str(payload.get("session_id") or ""))
    # The record first. Then, with the time that is left, what the edits before this
    # command did to the structure, now that the index has them.
    line = _command_edits.track_command_changes(payload)
    finding = _edit_structure.collect_findings(payload, waited, deadline)
    import _edit_handover

    # A command changed code other files use: it could not be stopped, so ask for the check.
    request = _edit_handover.write_request_after_command(payload)
    lines = [text for text in (finding.line if finding else "", line) if text]
    context = "\n\n".join(text for text in (finding.context if finding else "", request) if text)
    output = {}
    if context:
        specific = {"hookEventName": "PostToolUse", "additionalContext": context}
        output["hookSpecificOutput"] = specific
    if lines:
        output["systemMessage"] = "\n".join(lines)  # Claude Code shows only this field
    if output:
        print(json.dumps(output))


def _is_bash_without_edits_area(stdin: str) -> bool:
    """Whether this run is for a Bash command while the edits area is off.

    Claude Code runs this hook after every Bash command, for every session, and waits
    for it. Only the edits area needs that, so the answer comes from the environment
    alone (``_edit_area``), before the plugin's ``config`` is loaded.
    """
    import _edit_area

    if _edit_area.is_area_on():
        return False
    try:
        payload = json.loads(stdin or "{}")
    except ValueError:
        return False  # the run below logs it
    return isinstance(payload, dict) and payload.get("tool_name") == "Bash"


def main() -> None:
    stdin = sys.stdin.read()
    if _is_bash_without_edits_area(stdin):
        return
    from config import coding_area_enabled, coding_memory_enabled

    if not (coding_memory_enabled() or coding_area_enabled("reads")):
        return
    try:
        payload = json.loads(stdin or "{}")
        event = payload.get("hook_event_name")
        if not payload.get("session_id"):
            return
        if event == "PostToolUse" and payload.get("tool_name") == "Read":
            _record_read(payload)
        elif event == "PostToolUse" and payload.get("tool_name") == "Bash":
            _track_command_changes(payload)
        elif event == "SessionStart" and payload.get("source") in ("clear", "compact"):
            _clear_after_compaction(payload)
    except Exception as exc:
        _log("failed", error=str(exc)[:200])


if __name__ == "__main__":
    main()
