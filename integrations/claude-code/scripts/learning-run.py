#!/usr/bin/env python3
"""A learning run started by a turn's signal (``_coding_learning``, SDK-2027).

The Stop hook (``turn-summary.py``) parks its payload in a private file and
starts this script detached with ``--run <file>``, so the hook never waits. The
run holds the project's lock while it works: it sends what the turn has not
sent yet (the capture does the same in parallel and skips what is sent), then
asks the server to learn from the session, on Cognee Cloud through the worker.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _plugin_common import (
    _PLUGIN_DIR,
    get_session_key,
    hook_log,
    quiet_hook_output,
    resolve_session_key_from_payload,
    set_session_key,
)

_RUN_ARG = "--run"
#: Tries to send the turn while the capture holds the session's state.
_CAPTURE_TRIES = 3
_CAPTURE_PAUSE_SECONDS = 3.0


def spawn(payload: dict) -> bool:
    """Start the detached run for the Stop ``payload``; False when it could not start."""
    try:
        spool = Path(_PLUGIN_DIR) / "coding" / "handoff"
        spool.mkdir(parents=True, exist_ok=True)
        fd, path = tempfile.mkstemp(prefix="learn-", suffix=".json", dir=str(spool))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), _RUN_ARG, path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=os.environ.copy(),
            start_new_session=True,
            close_fds=True,
        )
        return True
    except Exception as exc:
        hook_log("coding_learning_failed", {"step": "spawn", "error": str(exc)[:200]})
        return False


def run(payload: dict) -> None:
    import _coding_learning
    import _coding_memory
    from _project_identity import identify_project_and_checkout

    candidate, _source = resolve_session_key_from_payload(payload)
    if candidate:
        set_session_key(candidate)
    if not get_session_key():
        hook_log("coding_learning_failed", {"step": "run", "error": "no session key"})
        return
    cwd = str(payload.get("cwd") or "") or os.getcwd()
    with _coding_learning.run_lock(identify_project_and_checkout(cwd)["key"]) as acquired:
        if not acquired:
            hook_log("coding_learning_skipped", {"reason": "busy"})
            return
        for attempt in range(_CAPTURE_TRIES):
            if _coding_memory.capture(payload).get("skipped") != "locked":
                break
            if attempt + 1 < _CAPTURE_TRIES:
                time.sleep(_CAPTURE_PAUSE_SECONDS)
        session_id, dataset = _coding_memory._session()
        if not session_id or not dataset:
            hook_log("coding_learning_failed", {"step": "run", "error": "no session"})
            return
        if _coding_memory._cloud_spool():
            from _cloud_worker import request_improve

            request_improve(dataset, session_id, "turn_signal")
            hook_log("coding_learning_run", {"ok": True, "cloud": True})
            return
        from _plugin_common import run_session_improve_detailed

        outcome = run_session_improve_detailed(dataset, session_id, trigger="signal")
        hook_log(
            "coding_learning_run",
            {"ok": bool(outcome.get("ok")), "reason": str(outcome.get("reason") or "")},
        )


def main() -> None:
    if _RUN_ARG not in sys.argv:
        return
    index = sys.argv.index(_RUN_ARG)
    path = sys.argv[index + 1] if len(sys.argv) > index + 1 else ""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        hook_log("coding_learning_failed", {"step": "payload", "error": str(exc)[:200]})
        return
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    if not isinstance(payload, dict):
        return
    try:
        with quiet_hook_output("learning-run"):
            run(payload)
    except Exception as exc:
        hook_log("coding_learning_failed", {"step": "run", "error": str(exc)[:200]})


if __name__ == "__main__":
    main()
