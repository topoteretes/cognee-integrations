"""Integration tests for _plugin_common.server_usable (#298).

``server_usable`` is the write-hook readiness check: a fresh ready marker
short-circuits; a stale marker triggers ONE bounded /health probe that
re-marks ready on success (so the marker stays fresh through long agent turns
and the warmup buffer stops filling against a healthy server); a failed probe
is memoized so a genuinely-down server costs one probe per backoff window,
not one per tool call.

Promoted from a stubbed-probe unit test: the probes are now real GET /health
requests counted by the mock server, and the ready marker / failure memo are
real files under the per-test HOME. That makes the probe-count claims — the
whole point of the memoization — hold end to end.

Migrated from claude-code/tests/test_server_usable.py.
"""

from __future__ import annotations

import json

import pytest

HEALTH = "/health"


@pytest.fixture
def pc(suite, isolated_modules, monkeypatch):
    common = isolated_modules(suite, "_plugin_common")
    monkeypatch.setattr(common, "hook_log", lambda *a, **k: None)
    return common


def _probes(mock_server) -> int:
    return sum(1 for c in mock_server.calls if c["method"] == "GET" and c["path"] == HEALTH)


def test_fresh_hint_short_circuits(pc, mock_server):
    """A fresh ready marker returns True without any network probe."""
    pc.mark_server_ready(mock_server.url)
    assert pc.server_usable(mock_server.url) is True
    assert _probes(mock_server) == 0


def test_stale_hint_healthy_probe_refreshes_marker(pc, mock_server):
    """Stale marker + healthy server: one probe, marker re-marked, True."""
    assert pc.server_ready_hint(mock_server.url) is False  # nothing marked yet
    assert pc.server_usable(mock_server.url) is True
    assert _probes(mock_server) == 1
    # The refreshed marker is what keeps later write hooks off the probe path.
    assert pc.server_ready_hint(mock_server.url) is True


def test_failed_probe_returns_false_and_memoizes(pc, mock_server):
    """Stale marker + down server: False, and the failure memo suppresses
    re-probing inside the backoff window (one probe total, not two)."""
    mock_server.set_health_status(503)
    assert pc.server_usable(mock_server.url) is False
    assert _probes(mock_server) == 1
    assert pc._PROBE_FAIL_MEMO.exists()
    # Second call inside the backoff window: no new probe.
    assert pc.server_usable(mock_server.url) is False
    assert _probes(mock_server) == 1


def test_absent_server_is_not_usable(pc, closed_port_url):
    """A genuinely closed port (not just an unhealthy response) reads as down."""
    assert pc.server_usable(closed_port_url) is False
    assert pc._PROBE_FAIL_MEMO.exists()


def test_expired_memo_probes_again_and_recovers(pc, mock_server):
    """An expired failure memo probes again; success clears the memo."""
    mock_server.set_health_status(503)
    assert pc.server_usable(mock_server.url) is False
    assert _probes(mock_server) == 1

    # Age the memo past the backoff window, then bring the server up.
    memo = json.loads(pc._PROBE_FAIL_MEMO.read_text(encoding="utf-8"))
    memo["failed_at"] = memo["failed_at"] - pc._PROBE_FAIL_BACKOFF_SECONDS - 1
    pc._PROBE_FAIL_MEMO.write_text(json.dumps(memo), encoding="utf-8")
    mock_server.set_health_status(200)

    assert pc.server_usable(mock_server.url) is True
    assert _probes(mock_server) == 2
    assert not pc._PROBE_FAIL_MEMO.exists()


def test_corrupt_memo_fails_open_to_probe(pc, mock_server):
    """A garbage memo file must not wedge the check: it probes normally."""
    pc._PROBE_FAIL_MEMO.parent.mkdir(parents=True, exist_ok=True)
    pc._PROBE_FAIL_MEMO.write_text("not json", encoding="utf-8")
    assert pc.server_usable(mock_server.url) is True
    assert _probes(mock_server) == 1


def _age(pc, seconds, session_key=""):
    """Make the shared marker, and one session's record, ``seconds`` older."""
    paths = [pc._SERVER_READY_MARKER]
    if session_key:
        paths.append(pc._CONN_STATE_DIR / f"{session_key}.json")
    for path in paths:
        marker = json.loads(path.read_text())
        marker["checked_at"] -= seconds
        marker["ready_at"] = marker["ready_at"] and marker["ready_at"] - seconds
        path.write_text(json.dumps(marker))


def test_local_mode_does_not_trust_an_old_ready_marker(pc, mock_server):
    """Only Cloud accepts a marker of any age: locally an old one is probed."""
    pc.mark_server_ready(mock_server.url)
    _age(pc, 3600)
    mock_server.set_health_status(503)
    assert pc.server_usable(mock_server.url) is False
    assert _probes(mock_server) == 1


# --- Cloud mode (CLO-1811): no request from the hook, the session's own record ---

OTHER = "http://127.0.0.1:8011"


@pytest.fixture
def cloud(suite, pc, monkeypatch):
    """Cloud mode, which only the Claude Code plugin has a background worker for."""
    if suite.name != "claude-code":
        pytest.skip("Cloud worker")
    import _cloud_worker

    monkeypatch.setattr(_cloud_worker, "enabled", lambda *a, **kw: True)
    monkeypatch.setenv("COGNEE_SESSION_KEY", "mine")


def _as(pc, monkeypatch, key, state, url):
    """Record ``state`` the way another session (``key``) would."""
    if key:
        monkeypatch.setenv("COGNEE_SESSION_KEY", key)
    else:
        monkeypatch.delenv("COGNEE_SESSION_KEY")
    pc.write_connection_state(state, url)
    monkeypatch.setenv("COGNEE_SESSION_KEY", "mine")


def test_cloud_trusts_an_old_ready_record_and_sends_nothing(pc, mock_server, cloud):
    """The Cloud worker does not re-check a server it knows is up, so a "ready"
    record older than the hint's TTL is normal there, not an outage."""
    pc.mark_server_ready(mock_server.url)
    _age(pc, 3600, "mine")
    assert pc.server_ready_hint(mock_server.url) is False  # past the TTL
    assert pc.server_usable(mock_server.url) is True
    assert pc.connection_ready(mock_server.url, max_age=7200) is True
    assert pc.connection_ready(mock_server.url, max_age=10) is False
    assert mock_server.calls == []


@pytest.mark.parametrize("state", ["unreachable", "server_error", "auth_failed"])
def test_cloud_does_not_use_a_server_with_a_recorded_failure(pc, mock_server, cloud, state):
    pc.write_connection_state(state, mock_server.url)
    assert pc.server_usable(mock_server.url) is False
    assert mock_server.calls == []


def test_cloud_without_any_record_is_not_usable_yet(pc, mock_server, cloud):
    assert pc.server_usable(mock_server.url) is False
    assert mock_server.calls == []


def test_cloud_new_session_falls_back_to_the_shared_marker(pc, mock_server, cloud, monkeypatch):
    _as(pc, monkeypatch, "", "ready", mock_server.url)
    assert pc.session_connection_state("mine") == {}
    assert pc.server_usable(mock_server.url) is True
    assert mock_server.calls == []


@pytest.mark.parametrize(
    "state, url", [("ready", OTHER), ("unreachable", OTHER), ("unreachable", "")]
)
def test_cloud_ignores_what_another_server_wrote_to_the_shared_marker(
    pc, mock_server, cloud, monkeypatch, state, url
):
    """Codex, Cursor and local sessions write the same file, and the worker no
    longer rewrites it every 20 seconds."""
    pc.mark_server_ready(mock_server.url)
    _age(pc, 60, "mine")
    _as(pc, monkeypatch, "theirs", state, url)
    assert pc.read_connection_state()["base_url"] != mock_server.url  # the shared marker
    assert pc.server_usable(mock_server.url) is True
    assert pc.connection_state_for(mock_server.url)["state"] == "ready"


def test_cloud_takes_a_fresher_outage_of_its_own_server_from_another_session(
    pc, mock_server, cloud, monkeypatch
):
    pc.mark_server_ready(mock_server.url)
    _age(pc, 60, "mine")
    _as(pc, monkeypatch, "theirs", "unreachable", mock_server.url)
    assert pc.server_usable(mock_server.url) is False
    # ...but not a refused key: that describes the key the other session used.
    _as(pc, monkeypatch, "theirs", "auth_failed", mock_server.url)
    assert pc.server_usable(mock_server.url) is True


def test_the_authenticated_check_asks_for_the_bare_datasets_path(pc, mock_server, suite):
    """Cognee Cloud serves ``/datasets/`` and the open-source server ``/datasets``,
    so one of them redirects either spelling. The bare one is answered directly by
    a self-hosted server, where a redirect could name another origin and
    ``urlopen`` would send the key there."""
    if suite.name != "claude-code":
        pytest.skip("Cloud worker")
    assert pc.authed_liveness(mock_server.url, api_key="k") == "ready"
    assert [(c["method"], c["raw_path"]) for c in mock_server.calls] == [
        ("GET", "/api/v1/datasets")
    ]
