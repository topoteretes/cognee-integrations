"""A launch that has not registered yet is not a failed connection lookup.

``load_resolved()`` asks the server for the launch's own connection by its name.
The dataset list and the first prompt can ask before session start has
registered that connection, and the server then answers 404 "connection not
found". That was logged as ``runtime_state_connection_lookup_failed`` on every
session start, and counted by ``/cognee-report`` as a connectivity failure. The
lookup of any connection of the key, which follows, gives the user id.
"""

from __future__ import annotations

import urllib.error

import pytest

HOST = "host-session"
LOOKUP = "/api/v1/agents/connections/me"


@pytest.fixture
def pc(suite, isolated_modules, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip("Claude Code's connection lookup")
    common = isolated_modules(suite, "_plugin_common")
    logged: list = []
    monkeypatch.setattr(
        common, "hook_log", lambda event, detail=None: logged.append((event, detail))
    )
    monkeypatch.delenv("COGNEE_SESSION_KEY", raising=False)
    monkeypatch.delenv("COGNEE_SESSION_ID", raising=False)
    monkeypatch.delenv("COGNEE_PLUGIN_DATASET", raising=False)
    common.ensure_launch_record(HOST, "/w", dataset="ds-a")
    common.logged = logged
    return common


def _http_error(path: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(path, code, "error", {}, None)


def test_a_connection_not_registered_yet_is_not_a_failed_lookup(pc, monkeypatch):
    """404 on the lookup by name: logged as not found, and the user id comes
    from the lookup of any connection of the key."""
    asked: list = []

    def response(path, **kwargs):
        asked.append(path)
        if "agent_session_name=" in path:
            raise _http_error(path, 404)
        return {"agent": {"user_id": "user-1", "status": "active"}}

    monkeypatch.setattr(pc, "_json_http_request", response)
    resolved = pc.load_resolved(HOST)
    assert resolved["user_id"] == "user-1"
    assert "registered" not in resolved
    assert asked[0].startswith(LOOKUP + "?agent_session_name=") and asked[1] == LOOKUP
    assert pc.logged == [("runtime_state_connection_not_found", {"status": 404})]


@pytest.mark.parametrize("code", [401, 403, 500, 503])
def test_a_refused_or_broken_lookup_is_still_a_failure(pc, monkeypatch, code):
    def response(path, **kwargs):
        if "agent_session_name=" in path:
            raise _http_error(path, code)
        return {"agent": {"user_id": "user-1"}}

    monkeypatch.setattr(pc, "_json_http_request", response)
    pc.load_resolved(HOST)
    assert [event for event, _ in pc.logged] == ["runtime_state_connection_lookup_failed"]
    assert str(code) in pc.logged[0][1]["error"]


def test_an_unreachable_server_is_still_a_failure(pc, monkeypatch):
    def response(path, **kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(pc, "_json_http_request", response)
    monkeypatch.setattr(pc, "_local_api_url", lambda: "https://tenant-abc.stg-aws.cognee.ai")
    pc.load_resolved(HOST)
    assert pc.logged == [
        ("runtime_state_connection_lookup_failed", {"error": pc.logged[0][1]["error"]}),
        (
            "runtime_state_connection_lookup_failed",
            {"error": pc.logged[1][1]["error"], "where": "any_connection"},
        ),
    ]
    assert "connection refused" in pc.logged[0][1]["error"]


def test_a_server_without_the_route_is_still_reported(pc, monkeypatch):
    """A server that has no connection lookup answers 404 to both requests: the
    one without a name is the failure that says so."""

    def response(path, **kwargs):
        if path.startswith(LOOKUP):
            raise _http_error(path, 404)
        return {"id": "user-1"}

    monkeypatch.setattr(pc, "_json_http_request", response)
    assert pc.load_resolved(HOST)["user_id"] == "user-1"
    assert [event for event, _ in pc.logged] == [
        "runtime_state_connection_not_found",
        "runtime_state_connection_lookup_failed",
    ]
    assert pc.logged[1][1]["where"] == "any_connection"
