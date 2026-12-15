"""The sync skill syncs the session it runs in.

Run by hand (the cognee-sync skill), the sync script gets no hook payload and
no ``COGNEE_SESSION_KEY``. It used to fall through to a freshly minted
``<agent>_<dirname>_<token>`` session id and bridge an empty session; it now
finds the launch the way the other skills do (``resolve_host_key_outside_hook``:
the host's session-id export, the host pid, or the one launch in this cwd).
"""

from __future__ import annotations

import io
import os

import pytest


class _Stop(Exception):
    """Ends ``main()`` once the session key is settled."""


@pytest.fixture
def run_main(suite, hook_module, monkeypatch):
    """Run ``main()`` with ``stdin`` and ``argv`` given; return the session key it
    settled on (``COGNEE_SESSION_KEY`` when it asks whether this is a session end)
    and the resolver calls."""
    module = hook_module(suite, "sync-session-to-graph.py")
    import _plugin_common

    calls: list = []

    def resolver(cwd: str = ""):
        calls.append(cwd)
        return "host-abc", "CLAUDE_CODE_SESSION_ID"

    monkeypatch.setattr(_plugin_common, "resolve_host_key_outside_hook", resolver)
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    if hasattr(module, "is_observer_child"):
        monkeypatch.setattr(module, "is_observer_child", lambda: False)
    monkeypatch.delenv("COGNEE_SESSION_KEY", raising=False)
    seen: dict = {}

    def stop(payload_raw):
        seen["key"] = os.environ.get("COGNEE_SESSION_KEY", "")
        raise _Stop

    monkeypatch.setattr(module, "_is_session_end_payload", stop)

    def run(stdin: str = "", argv: tuple = ()) -> tuple[str, list]:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        monkeypatch.setattr("sys.argv", ["sync-session-to-graph.py", *argv])
        with pytest.raises(_Stop):
            module.main()
        return seen["key"], calls

    return run


def test_run_by_hand_syncs_the_current_launch(run_main):
    key, calls = run_main()
    assert key == "host-abc"
    assert len(calls) == 1


def test_a_hook_payload_still_names_the_session(run_main):
    key, calls = run_main('{"session_id": "from-payload", "hook_event_name": "Stop"}')
    assert key == "from-payload"
    assert calls == []


def test_a_key_already_in_the_environment_is_kept(run_main, monkeypatch):
    monkeypatch.setenv("COGNEE_SESSION_KEY", "already-set")
    key, calls = run_main()
    assert key == "already-set"
    assert calls == []
