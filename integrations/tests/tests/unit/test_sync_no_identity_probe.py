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
            "session-1",
            "agent_sessions",
            "registered-handle",
            True,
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


def test_search_uses_registered_handle_not_host_key(suite, hook_module, monkeypatch):
    if suite.name != "claude-code":
        return
    import io
    import json
    import urllib.parse

    search = hook_module(suite, "cognee_search.py")
    pc = __import__("_plugin_common")
    monkeypatch.setattr(pc, "get_session_key", lambda: "host-key")
    monkeypatch.setattr(pc, "_read_map_record", lambda key: {"conn_uuid": "registered-handle"})
    response = io.BytesIO(json.dumps({"agent": {"session_id": "server-session"}}).encode())
    request = Mock(return_value=response)
    monkeypatch.setattr(search.urllib.request, "urlopen", request)
    assert (
        search._connection_session_id("http://localhost:8011", "test-key", None) == "server-session"
    )
    query = urllib.parse.urlparse(request.call_args.args[0].full_url).query
    assert urllib.parse.parse_qs(query) == {"agent_session_name": ["registered-handle"]}


def test_search_without_registered_handle_does_not_probe(suite, hook_module, monkeypatch):
    if suite.name != "claude-code":
        return
    search = hook_module(suite, "cognee_search.py")
    pc = __import__("_plugin_common")
    monkeypatch.setattr(pc, "get_session_key", lambda: "host-key")
    monkeypatch.setattr(pc, "_read_map_record", lambda key: {})
    request = Mock(side_effect=AssertionError("unregistered connection lookup"))
    monkeypatch.setattr(search.urllib.request, "urlopen", request)
    assert search._connection_session_id("http://localhost:8011", "test-key", None) == ""
    request.assert_not_called()
