#!/usr/bin/env python3
"""End a turn's Cognee lines (``_turn_lines``): Stop, synchronous.

Claude Code shows the line of a synchronous hook only, so this hook is synchronous
and stays short. First what the edit and check subagents of a handed change said
from the background (``_edit_handover``, SDK-2158): an edit subagent's return holds
the turn so that Claude starts the check. Then the review of the whole change
(``_review``, SDK-2028), which waits while one of them still works: it may hold the
end of the turn once, and then the turn is not over, so nothing else runs and its
lines stay open. Otherwise, with coding memory on, the hook reads the
turn that just ended (``_turn_reader``): the lessons the turn used are counted and
shown as applied (``_coding_lessons.end_of_turn``), and a turn that holds a learning
signal starts a detached learning run (``_coding_learning.end_of_turn``). Then the
turn's record: the lines that waited for the end of the turn and fit its budget, and
one summary line when a line was not shown. Last, the turn's credit lines (``> Cognee
· …`` ending a block of a reply, ``_credit``) are counted. Silent otherwise; a failure
only reaches hook.log.

The hook stays under the interpreter that read its payload. ``_plugin_common``, which
the lessons and the learning step import, would otherwise re-exec it into the plugin
venv after the read, and the new process would start again with nothing on stdin
(SDK-2156). Re-execing before the read is no better on Windows, where the hook's
output can be lost to the re-exec (SDK-1010), and the review's hold is printed here.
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


def _review_at_stop(payload: dict, waiting=()):
    """The review's decision (``_review.Stop``); a failure holds nothing and shows nothing."""
    try:
        import _review

        return _review.at_stop(payload, waiting=waiting)
    except Exception as exc:
        _log("review_failed", error=str(exc)[:200])
        return None


def _handover_at_stop(payload: dict):
    """The subagents of a handed change in the background (``_edit_handover.AtStop``,
    SDK-2158), with the edits area on; None otherwise."""
    try:
        import _edit_area

        if _edit_area.is_area_on():
            import _edit_handover

            return _edit_handover.at_stop(payload)
    except Exception as exc:
        _log("failed", step="handover", error=str(exc)[:200])
    return None


def _coding_lines(
    payload: dict, session_id: str, prompt_id: str, after_review: bool = False
) -> list:
    """The lines of the lessons this turn used and of the learning run it starts."""
    from config import coding_memory_enabled

    # ``stop_hook_active``: this Stop follows another hook's "continue"; the turn
    # is counted once, when it really ends. After the review's own hold
    # (``after_review``) this Stop is that end: the turn was not counted when it
    # was held.
    if not coding_memory_enabled() or (payload.get("stop_hook_active") and not after_review):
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
        if not coding_memory_enabled():
            return []  # this session joined a server in normal mode and uses the recall
        # Read only what came after the record the previous Stop read: a turn
        # that a task notification started must not count the earlier turn again.
        # The same for the subagents' transcripts, from where that Stop's read ended.
        state = _coding_lessons.read_state(session_id) if session_id else {}
        mark = str(state.get("turn_mark") or "")
        turn = read_turn(
            str(payload.get("transcript_path") or ""),
            after=mark,
            subagents_after=str(state.get("subagents_read_until") or ""),
        )
        read = {
            "turn_mark": turn.get("last_record"),
            "subagents_read_until": turn.get("subagents_until"),
        }
        changed = {key: value for key, value in read.items() if value and value != state.get(key)}
        if session_id and changed:
            try:
                _coding_lessons._update_state(session_id, lambda data: data.update(changed))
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


def _count_credit_line(payload: dict, session_id: str, prompt_id: str) -> None:
    """The turn's credit lines (``_credit``), after the turn's lines were released, so
    that a subagent's waiting line counts for the turn that ends.

    Each block of the main conversation's replies can hold them. ``_credit.turn_messages``
    reads only what came after the previous count's read, as ``_coding_lines`` does with
    its mark: a turn that a subagent's report started has no prompt of its own. The
    transcript may not hold the last message yet: the payload's
    ``last_assistant_message`` is added.
    """
    try:
        import _credit

        if not (_credit.is_on() and session_id and prompt_id):
            return
        path = str(payload.get("transcript_path") or "")
        answer = str(payload.get("last_assistant_message") or "")
        _credit.at_stop(session_id, prompt_id, _credit.turn_messages(session_id, path, answer))
    except Exception as exc:
        _log("failed", step="credit", error=str(exc)[:200])


def main() -> None:
    lines: list = []
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        session_id = str(payload.get("session_id") or "")
        prompt_id = str(payload.get("prompt_id") or "")
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
        return
    try:
        import _plugin_loader

        # The payload is read: a re-exec now would lose it (SDK-2156).
        _plugin_loader.load_plugin_common_without_reexec()
    except Exception as exc:
        _log("failed", step="load_common", error=str(exc)[:200])
    _log_handover_numbers(session_id, prompt_id)
    handover = _handover_at_stop(payload)
    if handover is not None:
        lines.extend(handover.lines)
        if handover.block:
            # An edit subagent returned in the background: Claude goes on to start the check.
            output = {"decision": "block", "reason": handover.block}
            if lines:
                output["systemMessage"] = "\n".join(lines)
            print(json.dumps(output))
            return
    review = _review_at_stop(payload, handover.waiting if handover is not None else ())
    if review is not None:
        lines.extend(review.lines)
        if review.block:
            output = {"decision": "block", "reason": review.block}
            if lines:
                output["systemMessage"] = "\n".join(lines)
            print(json.dumps(output))
            return
    try:
        after_review = review is not None and review.closed
        lines.extend(_coding_lines(payload, session_id, prompt_id, after_review))
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
    try:
        import _turn_lines

        lines.extend(_turn_lines.close_turn_and_collect_lines(session_id, prompt_id))
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
    _count_credit_line(payload, session_id, prompt_id)
    if lines:
        print(json.dumps({"systemMessage": "\n".join(lines)}))


if __name__ == "__main__":
    main()
