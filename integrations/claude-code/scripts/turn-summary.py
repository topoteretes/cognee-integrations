#!/usr/bin/env python3
"""End a turn's Cognee lines (``_turn_lines``): Stop, synchronous.

Claude Code shows the line of a synchronous hook only, so this hook is synchronous
and stays short. With coding memory on it first reads the turn that just ended
(``_turn_reader``): the lessons the turn used are counted and shown as applied
(``_coding_lessons.end_of_turn``), and a turn that holds a learning signal starts
a detached learning run (``_coding_learning.end_of_turn``). Then the turn's
record: the lines that waited for the end of the turn and fit its budget, and one
summary line when a line was not shown. Silent otherwise; a failure only reaches
hook.log.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "turn-summary", event, **detail)


def _learning_run():
    spec = importlib.util.spec_from_file_location(
        "learning_run", os.path.join(os.path.dirname(__file__), "learning-run.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _coding_lines(payload: dict, session_id: str, prompt_id: str) -> list:
    """The lines of the lessons this turn used and of the learning run it starts."""
    from config import coding_memory_enabled

    # ``stop_hook_active``: this Stop follows another hook's "continue"; the turn
    # is counted once, when it really ends.
    if not coding_memory_enabled() or payload.get("stop_hook_active"):
        return []
    import _coding_learning
    import _coding_lessons
    from _plugin_common import (
        quiet_hook_output,
        resolve_session_key_from_payload,
        set_session_key,
    )
    from _turn_reader import read_turn

    with quiet_hook_output("turn-summary"):
        if not _coding_lessons.enabled():
            return []
        candidate, _source = resolve_session_key_from_payload(payload)
        if candidate:
            set_session_key(candidate)
        # Read only what came after the record the previous Stop read: a turn
        # that a task notification started must not count the earlier turn again.
        state = _coding_lessons.read_state(session_id) if session_id else {}
        mark = str(state.get("turn_mark") or "")
        turn = read_turn(str(payload.get("transcript_path") or ""), after=mark)
        if session_id and turn.get("last_record") and turn["last_record"] != mark:
            try:
                _coding_lessons._update_state(
                    session_id, lambda data: data.update(turn_mark=turn["last_record"])
                )
            except OSError:
                pass  # a busy state: the next Stop reads from the last request
        answer = str(payload.get("last_assistant_message") or "")
        if answer and answer != "null":
            turn["texts"].append(answer)
        lines = _coding_lessons.end_of_turn(session_id, prompt_id, turn)
        cwd = str(payload.get("cwd") or "") or os.getcwd()
        started = _coding_learning.end_of_turn(
            session_id, prompt_id, turn, cwd, lambda: _learning_run().spawn(payload)
        )
    return lines + ([started] if started else [])


def _log_handover_numbers(session_id: str, prompt_id: str) -> None:
    """What a turn with a stopped edit cost (SDK-2026b), with the edits area on."""
    try:
        import _edit_area

        if _edit_area.is_area_on():
            import _edit_handover

            _edit_handover.log_turn_numbers(session_id, prompt_id)
    except Exception as exc:
        _log("failed", error=str(exc)[:200])


def main() -> None:
    lines: list = []
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        session_id = str(payload.get("session_id") or "")
        prompt_id = str(payload.get("prompt_id") or "")
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
        return
    _log_handover_numbers(session_id, prompt_id)
    try:
        lines.extend(_coding_lines(payload, session_id, prompt_id))
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
    try:
        import _turn_lines

        lines.extend(_turn_lines.close_turn_and_collect_lines(session_id, prompt_id))
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
    if lines:
        print(json.dumps({"systemMessage": "\n".join(lines)}))


if __name__ == "__main__":
    main()
