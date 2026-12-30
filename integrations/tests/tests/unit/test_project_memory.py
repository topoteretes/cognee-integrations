import urllib.error

import pytest


def prepare_env(suite, isolated_modules, monkeypatch, tmp_path):
    pm = isolated_modules(suite, "_project_memory")
    common = isolated_modules(suite, "_plugin_common")
    monkeypatch.setattr(common, "resolved_http_endpoint_auth", lambda: ("https://tenant", "key"))
    monkeypatch.setattr(common, "_PLUGIN_DIR", tmp_path)
    return pm, common


def test_auto_tag_distinguishes_same_named_projects(suite, isolated_modules, tmp_path):
    pm = isolated_modules(suite, "_project_memory")
    assert pm.project_tag(str(tmp_path / "one" / "repo"), "auto") != pm.project_tag(
        str(tmp_path / "two" / "repo"), "auto"
    )
    assert pm.project_tag(str(tmp_path), "fixed") == "fixed"
    assert pm.project_tag(str(tmp_path), "off") == ""


def test_unverified_companion_falls_back(suite, isolated_modules, monkeypatch, tmp_path):
    pm, common = prepare_env(suite, isolated_modules, monkeypatch, tmp_path)
    monkeypatch.setenv("COGNEE_SESSION_COMPANION_DATASET", "true")
    pm.begin("primary", "s", str(tmp_path))
    with pytest.raises(RuntimeError, match="pending"):
        pm.route("primary", "s")

    def request(path, *args, **kwargs):
        if path.endswith("/datasets"):
            return [{"name": "primary", "id": "id"}]
        raise urllib.error.HTTPError("https://tenant", 403, "forbidden", {}, None)

    monkeypatch.setattr(common, "_json_http_request", request)
    pm.prepare("primary", "s")
    assert pm.route("primary", "s")["write"] == "primary"


def test_verified_routes_capture_improve_and_dual_graph_recall(
    suite, isolated_modules, monkeypatch, tmp_path
):
    pm, common = prepare_env(suite, isolated_modules, monkeypatch, tmp_path)
    monkeypatch.setenv("COGNEE_SESSION_COMPANION_DATASET", "true")
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "project-fixed")
    pm.begin("primary", "s", str(tmp_path))
    calls = []

    def request(path, payload=None, **kwargs):
        calls.append((path, payload))
        if path == "/openapi.json":
            return {
                "components": {
                    "schemas": {
                        name: {"properties": {"node_set": {}}} for name in ("QAEntry", "TraceEntry")
                    }
                }
            }
        if path.endswith("/datasets"):
            return [{"name": "primary", "id": "id"}]
        if path.endswith("/session-companion"):
            return {
                "primary_dataset_id": "id",
                "dataset_id": "companion-id",
                "dataset_name": "primary-agent_sessions",
                "permissions_verified": True,
            }
        if path.endswith("/recall"):
            return [{"source": "graph_context", "content": payload["datasets"][0]}]
        return {"status": "session_stored"}

    monkeypatch.setattr(common, "_json_http_request", request)
    pm.prepare("primary", "s")
    common.remember_entry_via_http("primary", "s", {"type": "qa", "question": "q", "answer": "a"})
    write = calls[-1][1]
    assert write["dataset_name"] == "primary-agent_sessions"
    assert write["entry"]["node_set"] == ["project-fixed"]
    result = common.recall_via_http(
        "q", dataset="primary", session_id="s", top_k=3, scope=["graph"]
    )
    assert len(result) == 2
    assert calls[-1][1]["datasets"] == ["primary"]
    assert "session_id" not in calls[-1][1]
    monkeypatch.setattr(common, "resolved_http_endpoint_auth", lambda: ("https://tenant", "other"))
    with pytest.raises(RuntimeError, match="principal changed"):
        pm.route("primary", "s")


def test_old_server_never_silently_drops_project_tags(
    suite, isolated_modules, monkeypatch, tmp_path
):
    pm, common = prepare_env(suite, isolated_modules, monkeypatch, tmp_path)
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "auto")
    pm.begin("primary", "s", str(tmp_path))
    monkeypatch.setattr(common, "_json_http_request", lambda *args, **kwargs: {})
    # A permanent error, not a retry.
    state = pm.prepare("primary", "s")
    assert state["pending"] is False and "retry_at" not in state
    with pytest.raises(RuntimeError, match="does not support"):
        common.remember_entry_via_http("primary", "s", {"type": "qa"})


def test_default_session_dataset_needs_no_companion(suite, isolated_modules, monkeypatch, tmp_path):
    pm, common = prepare_env(suite, isolated_modules, monkeypatch, tmp_path)
    monkeypatch.setenv("COGNEE_SESSION_COMPANION_DATASET", "true")
    pm.begin("agent_sessions", "s", str(tmp_path))
    assert pm.route("agent_sessions", "s")["write"] == "agent_sessions"
    assert not pm._path("agent_sessions", "s").exists()


_SENT: list = []


def _server_with_project_tags(path, payload=None, **kwargs):
    if path == "/openapi.json":
        return {
            "components": {
                "schemas": {
                    name: {"properties": {"node_set": {}}} for name in ("QAEntry", "TraceEntry")
                }
            }
        }
    _SENT.append(payload)
    return {"status": "session_stored"}


def _qa_node_set(common, dataset, session_id):
    """The node set a turn of this session is sent to the server with."""
    common.remember_entry_via_http(
        dataset, session_id, {"type": "qa", "question": "q", "answer": "a"}
    )
    sent = _SENT.pop()
    assert sent["session_id"] == session_id
    return sent["entry"].get("node_set")


def test_a_switched_session_keeps_the_project_of_the_session_it_left(
    suite, isolated_modules, monkeypatch, tmp_path
):
    """The state is kept per dataset and session, and a switch changes both."""
    pm, common = prepare_env(suite, isolated_modules, monkeypatch, tmp_path)
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "project-fixed")
    monkeypatch.setattr(common, "_json_http_request", _server_with_project_tags)
    pm.begin("first", "s", str(tmp_path))
    old = pm.prepare("first", "s")

    state = pm.carry_over("first", "s", "second", "s__2")

    assert state["node_set"] == ["project-fixed"] and state["pending"] is False
    assert state["primary"] == state["write"] == "second"
    assert state.get("read_node_sets") == old.get("read_node_sets")
    assert _qa_node_set(common, "second", "s__2") == ["project-fixed"]
    assert pm.pinned_project("second", "s__2")["node_set"] == ["project-fixed"]


def test_a_switch_from_a_session_without_a_project_pins_none(
    suite, isolated_modules, monkeypatch, tmp_path
):
    pm, common = prepare_env(suite, isolated_modules, monkeypatch, tmp_path)
    monkeypatch.delenv("COGNEE_SESSION_COMPANION_DATASET", raising=False)
    assert pm.carry_over("first", "s", "second", "s__2") == {}
    assert not pm._path("second", "s__2").exists()
    assert pm.route("second", "s__2")["node_set"] == []


def test_a_switch_asks_again_what_the_server_stores(suite, isolated_modules, monkeypatch, tmp_path):
    """The new session is not let through on the old one's answer."""
    pm, common = prepare_env(suite, isolated_modules, monkeypatch, tmp_path)
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "project-fixed")
    monkeypatch.setattr(common, "_json_http_request", _server_with_project_tags)
    pm.begin("first", "s", str(tmp_path))
    pm.prepare("first", "s")
    monkeypatch.setattr(common, "_json_http_request", lambda *args, **kwargs: {})
    pm.carry_over("first", "s", "second", "s__2")
    with pytest.raises(RuntimeError, match="does not support"):
        pm.route("second", "s__2")


def test_switching_datasets_sends_the_project_tag_with_the_new_session(
    suite, hook_module, monkeypatch, tmp_path
):
    """Lessons learned after a switch came back as another project's: the turns
    of the new session carried no tag, so the server stored them under none."""
    switch = hook_module(suite, "switch-dataset.py")
    import _plugin_common as common
    import _project_memory as pm

    monkeypatch.setattr(common, "resolved_http_endpoint_auth", lambda: ("https://tenant", "key"))
    monkeypatch.setattr(common, "_PLUGIN_DIR", tmp_path)
    monkeypatch.setattr(common, "_json_http_request", _server_with_project_tags)
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "project-fixed")
    monkeypatch.delenv("COGNEE_SESSION_COMPANION_DATASET", raising=False)
    pm.begin("first", "old", str(tmp_path))
    pm.prepare("first", "old")
    assert _qa_node_set(common, "first", "old") == ["project-fixed"]

    logged, order = [], []
    monkeypatch.setattr(switch, "hook_log", lambda event, detail=None: logged.append(event))
    monkeypatch.setattr(switch, "load_resolved", lambda **kw: {"user_id": "writer"})
    monkeypatch.setattr(
        switch,
        "list_writable_datasets",
        lambda *args: {
            "datasets": [{"id": "id-2", "name": "second", "owner_id": "writer", "writable": True}],
            "readonly": [],
        },
    )
    monkeypatch.setattr(switch, "_sync_current", lambda *args, **kwargs: "")
    monkeypatch.setattr(switch, "_ensure_dataset", lambda target: ("", []))
    monkeypatch.setattr(switch, "mint_switch_session_id", lambda host_key: "old__2")
    monkeypatch.setattr(switch, "_register_new", lambda *args: "conn-2")
    monkeypatch.setattr(
        switch,
        "switch_launch_record",
        # The tag is pinned before any hook can read the new session from the record.
        lambda host_key, **kw: (
            order.append(_qa_node_set(common, kw["dataset"], kw["session_id"])) or {}
        ),
    )
    monkeypatch.setattr(switch, "unregister_agent_via_http", lambda **kw: (True, ""))
    monkeypatch.setattr(switch, "_restart_idle_watcher", lambda *args: None)
    monkeypatch.setattr(switch, "touch_activity", lambda: None)
    monkeypatch.setattr(switch, "set_recall_pinned", lambda *args, **kwargs: None, raising=False)

    from utils.switch import run_switch

    rec = {"session_id": "old", "dataset": "first", "conn_uuid": "conn-1"}
    result = run_switch(switch, "host", rec, "second")

    assert result["session_id"] == "old__2"
    assert order == [["project-fixed"]]
    assert _qa_node_set(common, "second", "old__2") == ["project-fixed"]
    assert "project_memory_prepared" in logged
