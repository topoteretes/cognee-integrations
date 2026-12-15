"""Session start in Cloud mode: when it asks the server whether it is up (CLO-1811).

The background worker does not re-check a server it knows is up, because every
check wakes the tenant's database. So the record session start reads can be
hours old. A recent "ready" is taken at its word; anything else costs one
authenticated check with a short timeout, and the answer decides the message
("ready" or "connecting in the background").
"""

from __future__ import annotations

import json

import pytest

URL = "https://cloud.example"


@pytest.fixture
def start(suite, hook_module, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip("Cloud worker")
    module = hook_module(suite, "session-start.py")
    import _plugin_common as common

    monkeypatch.setenv("COGNEE_SESSION_KEY", "host-a")
    monkeypatch.setattr(module, "hook_log", lambda *a, **kw: None)
    checks = []

    def check(verdict):
        def liveness(url, **kw):
            checks.append((url, kw.get("timeout")))
            return verdict

        monkeypatch.setattr(common, "authed_liveness", liveness)

    module.checks, module.answer, module.common = checks, check, common
    return module


def _record(common, state, age=0.0, key="host-a"):
    common.write_connection_state(state, URL)
    for path in (common._SERVER_READY_MARKER, common._CONN_STATE_DIR / f"{key}.json"):
        marker = json.loads(path.read_text())
        marker["checked_at"] -= age
        path.write_text(json.dumps(marker))


def test_a_recent_ready_record_costs_no_request(start):
    start.answer("unreachable")
    _record(start.common, "ready", age=60)
    assert start._cloud_ready_at_start(URL) is True
    assert start.checks == []


def test_a_new_session_reads_the_shared_marker(start, monkeypatch):
    start.answer("unreachable")
    _record(start.common, "ready", age=60)
    monkeypatch.setenv("COGNEE_SESSION_KEY", "host-b")
    assert start._cloud_ready_at_start(URL) is True
    assert start.checks == []


@pytest.mark.parametrize("prior", ["ready", "unreachable", None])
def test_an_old_failed_or_missing_record_is_checked_once(start, prior):
    start.answer("ready")
    if prior:
        _record(start.common, prior, age=start._START_CHECK_AFTER_SECONDS + 60)
    assert start._cloud_ready_at_start(URL) is True
    assert start.checks == [(URL, 1.5)]
    # Recorded for this session, so the worker does not check again for it.
    assert start.common.connection_ready(URL, max_age=5) is True


@pytest.mark.parametrize("verdict", ["unreachable", "server_error", "auth_failed"])
def test_a_failed_check_says_connecting_and_is_recorded(start, verdict):
    start.answer(verdict)
    _record(start.common, "ready", age=3600)
    assert start._cloud_ready_at_start(URL) is False
    assert len(start.checks) == 1
    assert start.common.session_connection_state("host-a")["state"] == verdict


@pytest.mark.parametrize("verdict", ["slow", "unknown"])
def test_no_verdict_says_connecting_and_records_nothing(start, verdict):
    """A tenant that is waking up often cannot answer in 1.5 s; that is not a failure."""
    start.answer(verdict)
    _record(start.common, "ready", age=3600)
    assert start._cloud_ready_at_start(URL) is False
    assert start.common.session_connection_state("host-a")["state"] == "ready"
