"""SessionStart on a local server other than the default one.

``COGNEE_LOCAL_API_URL`` points every hook at a local server when no
``COGNEE_BASE_URL`` is set; the session has to boot and register on the same one,
in every host, or the hooks talk to one server while the session identity lives
on another. And a server from before the enola routes
answers the edits area's refresh with 404: with coding memory on, the start says
so, because no edit is then checked or reviewed.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def session_start(suite, hook_module, monkeypatch):
    module = hook_module(suite, "session-start.py")
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    monkeypatch.delenv("COGNEE_BASE_URL", raising=False)
    monkeypatch.delenv("COGNEE_LOCAL_API_URL", raising=False)
    return module


@pytest.fixture
def claude_session_start(suite, session_start):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the enola refresh at start is a Claude Code feature")
    return session_start


def _probe_only(session_start, monkeypatch) -> list:
    probed: list = []

    def health_ok(url: str = "", timeout: float = 2.0) -> bool:
        probed.append(url)
        return True

    monkeypatch.setattr(session_start, "_health_ok", health_ok)
    return probed


def test_the_session_boots_and_registers_on_the_local_url_override(session_start, monkeypatch):
    monkeypatch.setenv("COGNEE_LOCAL_API_URL", "http://127.0.0.1:8765")
    probed = _probe_only(session_start, monkeypatch)

    config: dict = {}
    session_start._ensure_local_server_running(config, health_timeout=1.0)

    assert config["base_url"] == "http://127.0.0.1:8765"
    assert probed == ["http://127.0.0.1:8765/health"]
    assert session_start._health_url("") == "http://127.0.0.1:8765/health"


def test_without_an_override_the_default_server_stays(session_start, monkeypatch):
    probed = _probe_only(session_start, monkeypatch)

    config: dict = {}
    session_start._ensure_local_server_running(config, health_timeout=1.0)

    assert config["base_url"] == "http://localhost:8011"
    assert probed == ["http://localhost:8011/health"]


def test_a_base_url_wins_over_the_override_for_the_session_and_the_hooks(
    session_start, monkeypatch
):
    monkeypatch.setenv("COGNEE_LOCAL_API_URL", "http://127.0.0.1:8765")
    monkeypatch.setenv("COGNEE_BASE_URL", "http://127.0.0.1:8031")
    _probe_only(session_start, monkeypatch)

    # Session start reads COGNEE_BASE_URL as config["base_url"].
    config = {"base_url": "http://127.0.0.1:8031"}
    session_start._ensure_local_server_running(config, health_timeout=1.0)

    assert config["base_url"] == "http://127.0.0.1:8031"
    # The hooks resolve the same server (``_plugin_common._local_api_url``).
    assert session_start._local_api_url() == "http://127.0.0.1:8031"


@pytest.fixture
def enola_at_start(claude_session_start, mock_server, monkeypatch, tmp_path):
    """The start's enola refresh against the mock server, which has no enola routes."""
    import _enola

    monkeypatch.setenv("COGNEE_BASE_URL", mock_server.url)
    monkeypatch.delenv("COGNEE_HOOK_SERVER_WAIT", raising=False)
    monkeypatch.setattr(_enola, "find_checkout", lambda cwd, deadline=None: str(tmp_path))

    def at_start(source: str = "startup") -> dict:
        return claude_session_start._request_enola_refresh_at_start(
            {}, {"cwd": str(tmp_path), "source": source}
        )

    return at_start


NO_ROUTES_LINE = "edits are not checked or reviewed: this Cognee server has no code index service"


def test_start_says_when_the_server_has_no_enola_routes(enola_at_start, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")

    output = enola_at_start()

    assert NO_ROUTES_LINE in output["systemMessage"]
    assert "/api/v1/enola" in output["systemMessage"]
    assert output["hookSpecificOutput"]["systemMessage"] == output["systemMessage"]


def test_a_start_within_the_pause_says_it_from_the_marker(enola_at_start, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    enola_at_start()

    # The second refresh is not sent (the server is paused), the marker carries the notice.
    assert NO_ROUTES_LINE in enola_at_start()["systemMessage"]


def test_without_coding_memory_the_start_is_quiet_about_enola(enola_at_start, monkeypatch):
    monkeypatch.delenv("COGNEE_CODING_MEMORY", raising=False)

    assert "systemMessage" not in enola_at_start()


def test_only_the_startup_source_gets_the_line(enola_at_start, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")

    assert "systemMessage" not in enola_at_start(source="resume")
