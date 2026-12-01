"""HTTP session sync never needs connection discovery (CLO-1861)."""

import sys
from unittest.mock import Mock


def test_http_sync_resolves_locally(suite, hook_module, monkeypatch):
    monkeypatch.setenv("COGNEE_SESSION_KEY", "host-1")
    monkeypatch.setenv("COGNEE_API_KEY", "test-key")
    monkeypatch.setenv("COGNEE_BASE_URL", "http://localhost:8011")
    module = hook_module(suite, "sync-session-to-graph.py")
    monkeypatch.setenv("COGNEE_API_KEY", "test-key")
    pc = sys.modules["_plugin_common"]
    monkeypatch.setattr(pc, "resolve_cognee_session_id", lambda key: "session-1")
    monkeypatch.setattr(pc, "resolve_conn_uuid", lambda key: "registered-handle")
    monkeypatch.setattr(pc, "resolve_active_dataset", lambda key: "agent_sessions")
    monkeypatch.setattr(module, "http_api_ready", lambda: True)
    request = Mock(side_effect=AssertionError("identity lookup in HTTP sync"))
    monkeypatch.setattr(pc, "_json_http_request", request)

    for _ in range(3):
        session, dataset, user, handle, registered, has_key, key = module._load_resolved()
        assert (session, dataset, handle, has_key) == (
            "session-1", "agent_sessions", "registered-handle", True
        )
    request.assert_not_called()


def test_antigravity_local_sync_keeps_identity_lookup(suite, hook_module, monkeypatch):
    if suite.name != "antigravity":
        return
    module = hook_module(suite, "sync-session-to-graph.py")
    monkeypatch.setattr(module, "http_api_ready", lambda: False)
    resolve = Mock(return_value={"user_id": "local-user"})
    monkeypatch.setattr(module, "load_resolved", resolve)
    assert module._load_resolved()[2] == "local-user"
    assert resolve.call_args.kwargs["identity"] is True
