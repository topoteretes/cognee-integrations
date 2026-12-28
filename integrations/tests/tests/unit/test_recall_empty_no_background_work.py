"""An empty recall leaves nothing running when the prompt hook exits.

The Antigravity hook once answered an empty recall against a loopback server by
starting a daemon thread that imported cognee to compare embedding sizes, waited
two seconds for it, and then gave up. The hook exited while that thread was still
loading cognee's native extensions, and the interpreter aborted at shutdown:
SIGABRT, exit status -6, after the hook had already printed its answer (live E2E,
test_recall_fanout and test_resilience, antigravity). The host sees a failed hook.

Contract: on the prompt hot path an empty recall starts no daemon thread. Python
joins every other thread before it finalizes; a daemon thread can still be inside
native code when the interpreter tears down.
"""

from __future__ import annotations

import threading

import utils.recall as recall_utils
from utils.recall import SCOPES, drive_recall, load_lookup

_MISS = {scope: [] for scope in SCOPES}


def test_an_empty_recall_on_a_local_server_starts_no_daemon_thread(suite, hook_module, monkeypatch):
    lookup = load_lookup(suite, hook_module, monkeypatch)
    # Loopback: the removed probe only ran against a local server.
    monkeypatch.setattr(recall_utils, "URL", "http://127.0.0.1:8011")

    started: list[str] = []
    real_start = threading.Thread.start

    def _recording_start(self, *args, **kwargs):
        if self.daemon:
            started.append(self.name)
        return real_start(self, *args, **kwargs)

    monkeypatch.setattr(threading.Thread, "start", _recording_start)

    run = drive_recall(lookup, monkeypatch, recall=_MISS)

    assert run.fired("context_lookup_empty"), "the run should take the empty-recall path"
    assert started == [], f"the empty-recall path started daemon threads: {started}"
