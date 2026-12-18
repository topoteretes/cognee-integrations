"""sync-session-to-graph.py run from the agent's shell, outside any hook.

``cognee-forget.sh sync`` and the cognee-sync skill run the sync from the host's
shell tool: no hook payload on stdin and no ``COGNEE_SESSION_KEY``. The sync
must still find the launch it belongs to (the way the dataset switch does)
instead of minting a fresh, empty session. In Claude Code's cloud mode that
empty key also reached ``session_dir("")`` and the command died with
``unsafe session id`` (#559).
"""

from __future__ import annotations

import importlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

HOST = "host-shell-sync-1"

# What a host may export into its shell; each test sets only what it needs.
_HOST_EXPORTS = (
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
    "CLAUDE_PID",
    "CODEX_PID",
    "CURSOR_PID",
)


def _shell_run(suite, hook_module, monkeypatch):
    """The sync script and its ``_plugin_common``, set up as a shell invocation:
    empty stdin, no arguments, and no session variable in the environment."""
    # Every loader pops the suite modules first, so take the siblings main()
    # imports lazily from the interpreter the hook module was loaded into.
    sync = hook_module(suite, "sync-session-to-graph.py")
    pc = sys.modules["_plugin_common"]
    for module in (pc, sync):
        monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)

    # main() writes COGNEE_SESSION_KEY into os.environ itself. Setting it first
    # makes monkeypatch record that it was absent, so teardown removes it again.
    monkeypatch.setenv("COGNEE_SESSION_KEY", "")
    monkeypatch.delenv("COGNEE_SESSION_KEY")
    for var in ("COGNEE_SESSION_ID", "COGNEE_SYNC_SESSION_ID", "COGNEE_SYNC_DATASET"):
        monkeypatch.delenv(var, raising=False)
    for var in _HOST_EXPORTS:
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(sys, "argv", ["sync-session-to-graph.py"])
    return sync, pc


def test_shell_sync_local_mode_targets_the_live_launch(
    suite, hook_module, monkeypatch, project_dir
):
    sync, pc = _shell_run(suite, hook_module, monkeypatch)
    if suite.name == "claude-code":
        worker = importlib.import_module("_cloud_worker")
        monkeypatch.setattr(worker, "enabled", lambda *a, **k: False)

    # The launch as SessionStart left it. No host exports a session id here, so
    # the launch is found by its working directory, which every host supports.
    monkeypatch.chdir(project_dir)
    session_id, _conn = pc.ensure_launch_record(HOST, os.getcwd(), dataset="a")

    # The identity lookup is an HTTP call; the local fields are what is under test.
    monkeypatch.setattr(
        sync,
        "load_resolved",
        lambda session_key="": pc.load_resolved(session_key, identity=False),
    )
    synced: list[tuple[str, str, str]] = []

    async def record_target(**_kwargs):
        resolved = sync._load_resolved()
        synced.append((resolved[1], resolved[0], resolved[-1]))

    monkeypatch.setattr(sync, "_sync", record_target)

    sync.main()

    assert synced == [("a", session_id, HOST)]


def test_shell_sync_resolves_the_live_launch(suite, hook_module, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip("only the Claude Code plugin has the cloud sync path")

    sync, pc = _shell_run(suite, hook_module, monkeypatch)
    worker = importlib.import_module("_cloud_worker")

    # The launch as SessionStart left it; the shell only carries Claude's own id.
    session_id, _conn = pc.ensure_launch_record(HOST, "/w", dataset="a")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", HOST)

    requested: list[tuple[str, str, str]] = []
    monkeypatch.setattr(worker, "enabled", lambda: True)
    monkeypatch.setattr(
        worker,
        "request_improve",
        lambda dataset, sid, reason="stop": (
            requested.append((dataset, sid, reason)) or Path("unused")
        ),
    )

    sync.main()  # must not raise

    assert requested == [("a", session_id, "manual")]
    assert os.environ["COGNEE_SESSION_KEY"] == HOST


def test_shell_sync_queues_the_cloud_request(suite, hook_module, monkeypatch):
    """The real ``request_improve`` runs: it is where the empty key used to raise."""
    if suite.name != "claude-code":
        pytest.skip("only the Claude Code plugin has the cloud sync path")

    sync, pc = _shell_run(suite, hook_module, monkeypatch)
    worker = importlib.import_module("_cloud_worker")

    session_id, _conn = pc.ensure_launch_record(HOST, "/w", dataset="a")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", HOST)
    monkeypatch.setattr(worker, "enabled", lambda: True)
    monkeypatch.setattr(worker, "ensure_worker", lambda *a, **k: None)  # no background process

    sync.main()  # must not raise

    queued = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in (worker.root() / "improve-wanted").glob("*.json")
    ]
    assert [(q["host_key"], q["dataset"], q["session_id"], q["reason"]) for q in queued] == [
        (HOST, "a", session_id, "manual")
    ]
