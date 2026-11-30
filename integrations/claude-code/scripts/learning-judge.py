#!/usr/bin/env python3
"""Start the learning-value judge when a request ends (Stop hook, Claude Code).

Off unless ``COGNEE_LEARNING_JUDGE`` is ``on`` or ``observe`` (see
``_learning_judge``). The hook never waits on the judge: it reads the payload,
checks the settings and hands the session to a detached copy of itself
(``--run <answer key>``), which waits for the request's capture to reach the
server, asks the judge and, on ``learn``, runs ``improve``.

A second Stop entry rather than a step after the capture: ``send-unit.py`` and
``_coding_memory.py`` are shared with the Codex plugin byte for byte.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
import _learning_judge
from _plugin_common import (
    get_session_key,
    hook_log,
    is_observer_child,
    quiet_hook_output,
    resolve_session_key_from_payload,
    set_session_key,
)

_RUN_ARG = "--run"


def _spawn(key: str) -> None:
    subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), _RUN_ARG, key],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=os.environ.copy(),
        start_new_session=True,
        close_fds=True,
    )


def main() -> None:
    if is_observer_child():
        return
    try:
        if _RUN_ARG in sys.argv:
            key = sys.argv[sys.argv.index(_RUN_ARG) + 1]
            with quiet_hook_output("learning-judge"):
                _learning_judge.run(get_session_key(), key)
            return
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            return
        candidate, _source = resolve_session_key_from_payload(payload)
        if candidate:
            set_session_key(candidate)
        if not get_session_key() or not _learning_judge.wanted():
            return
        key = _learning_judge.answer_key(payload)
        if not key:
            # Without the final message the run cannot tell when this request
            # has been captured.
            hook_log("learning_judge_skipped", {"reason": "no_final_message"})
            return
        _spawn(key)
    except Exception as exc:
        hook_log("learning_judge_failed", {"step": "hook", "error": str(exc)[:200]})


if __name__ == "__main__":
    main()
