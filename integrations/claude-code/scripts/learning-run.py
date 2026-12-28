#!/usr/bin/env python3
"""A learning run started by a turn's signal (``_coding_learning``, SDK-2027).

The Stop hook (``turn-summary.py``) parks its payload in a private file and
starts this script detached with ``--run <file>``, so the hook never waits. The
run holds the project's lock while it works: it sends what the turn has not
sent yet (the capture does the same in parallel and skips what is sent), waits
for the session's queue to reach the server (``_drain_queue``), then asks the
server to learn from the session, on Cognee Cloud through the worker.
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
#: How often the run looks whether the drain another process runs has ended.
_DRAIN_POLL_SECONDS = 0.5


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


def _is_drain_running(common) -> bool:
    """Whether another process holds the drain lock, by the rule the lock itself
    uses: one older than ``_DRAIN_LOCK_STALE_SECONDS`` is nobody's."""
    try:
        age = time.time() - common._DRAIN_LOCK.stat().st_mtime
    except OSError:
        return False
    return age <= common._DRAIN_LOCK_STALE_SECONDS


def _drain_queue(dataset: str, session_id: str) -> None:
    """Send what the session still has queued before the server is asked to learn.

    One drain runs at a time, and a drain that finds the lock taken reports the whole
    queue as remaining at once. The hooks of the turn that signalled are draining at
    the moment this run starts (seen in a real session: the run was refused the lock
    twice in 2 s, learned without the 54 entries a hook sent 8 s later, and was
    logged as failed, ``incomplete_drain``). A hook stops at its time limit; this run
    is detached, so it waits for the drain in progress and sends what that one left,
    within the time a detached drain has (``COGNEE_DRAIN_BUDGET_FINAL``). Entries
    that remain for another reason are left to ``run_session_improve_detailed``,
    which tries again and reports them.
    """
    import _plugin_common as common

    budget = common._float_env("COGNEE_DRAIN_BUDGET_FINAL", 120.0)
    deadline = time.monotonic() + budget
    while time.monotonic() < deadline:
        if _is_drain_running(common):
            time.sleep(_DRAIN_POLL_SECONDS)
            continue
        left = deadline - time.monotonic()
        _drained, remaining = common.drain_warmup_entries(dataset, session_id, budget_seconds=left)
        if not remaining or not _is_drain_running(common):
            return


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

        _drain_queue(dataset, session_id)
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
