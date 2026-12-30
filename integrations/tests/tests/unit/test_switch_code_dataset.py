"""A session is never moved into the dataset of an indexed repository.

``switch-dataset.py`` listed every writable dataset, the code-graph ones included,
and switched to whichever was named. A session moved into a code-graph dataset
then saved its turns and lessons there and had its recall pinned to it.

Covers, for Claude Code:
  * which datasets count as code-graph ones: those the plugin's own index states
    record for the server in use (by name or id, whatever the name), and those
    named as ``default_code_dataset`` names them
  * ``--list`` leaves them out, counts them, and still shows the active dataset
  * a switch to one is refused before anything is synced or registered, by name,
    by id, and for a name no dataset has yet
  * naming the active dataset still only pins recall
"""

from __future__ import annotations

import pytest
from utils.switch import run_switch

SERVER = "http://localhost:8011"
CODE_NAME = "codebase-service-0a1b2c3d"
CODE_ID = "11111111-1111-5111-8111-111111111111"
CUSTOM_ID = "22222222-2222-5222-8222-222222222222"
ROWS = [
    {"name": "agent_sessions", "id": "a1", "owner_id": "me", "writable": True},
    {"name": CODE_NAME, "id": CODE_ID, "owner_id": "me", "writable": True},
    {"name": "service_graph", "id": CUSTOM_ID, "owner_id": "me", "writable": True},
    {"name": "notes", "id": "n1", "owner_id": "me", "writable": True},
]


@pytest.fixture
def switch(suite, hook_module, temp_home, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip("Claude Code dataset switch")
    module = hook_module(suite, "switch-dataset.py")
    graph = module._code_graph
    assert str(graph._STATE_DIR).startswith(str(temp_home))
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    monkeypatch.setattr(module, "load_resolved", lambda **kw: {"user_id": "me"})
    monkeypatch.setattr(module, "recall_mode", lambda host_key: ("auto", ""))
    monkeypatch.setattr(module, "resolved_http_endpoint_auth", lambda: (SERVER, "key"))
    monkeypatch.setattr(
        module,
        "list_writable_datasets",
        lambda user_id="": {
            "user_id": "me",
            "datasets": [dict(row) for row in ROWS],
            "readonly": [],
            "hidden_readonly": 0,
            "filtered": True,
        },
    )
    # The repository indexed under a name of the user's own choosing.
    graph.save_repo_state(
        {
            "spec": "/work/service",
            "repo_root": "/work/service",
            "spec_kind": "path",
            "server": graph.server_identity(SERVER),
            "dataset": "service_graph",
            "dataset_id": CUSTOM_ID,
        }
    )
    return module


def _must_not_run(name):
    def call(*a, **k):
        raise AssertionError(f"a refused switch must not reach {name}")

    return call


def _forbid_side_effects(switch, monkeypatch):
    for name in ("_sync_current", "_ensure_dataset", "_register_new", "switch_launch_record"):
        monkeypatch.setattr(switch, name, _must_not_run(name))


def test_default_names_and_recorded_datasets_are_code_datasets(switch):
    graph = switch._code_graph
    recorded = graph.recorded_code_datasets(SERVER)
    assert recorded == {"service_graph", CUSTOM_ID}
    assert graph.is_code_dataset(graph.default_code_dataset("/work/other"))
    assert graph.is_code_dataset(graph.default_code_dataset("/work/other", "feature/x"))
    assert graph.is_code_dataset("service_graph", "", recorded)
    assert graph.is_code_dataset("renamed", CUSTOM_ID, recorded)
    assert not graph.is_code_dataset("service_graph")
    assert not graph.is_code_dataset("notes", "n1", recorded)
    assert not graph.is_code_dataset("codebase-notes", "", recorded)


def test_a_dataset_indexed_on_another_server_is_not_recorded_for_this_one(switch):
    graph = switch._code_graph
    assert graph.recorded_code_datasets("https://tenant.example.com") == frozenset()


def test_a_run_not_yet_confirmed_is_recorded_by_its_dataset_id(switch):
    graph = switch._code_graph
    graph.save_repo_state(
        {
            "spec": "/work/fresh",
            "repo_root": "/work/fresh",
            "spec_kind": "path",
            "server": graph.server_identity(SERVER),
            "dataset": "fresh_graph",
            "pending": {"dataset_id": "33333333-3333-5333-8333-333333333333", "first": True},
        }
    )
    recorded = graph.recorded_code_datasets(SERVER)
    assert {"fresh_graph", "33333333-3333-5333-8333-333333333333"} <= recorded


def test_list_leaves_code_datasets_out_and_counts_them(switch):
    result = switch._list("host-1", {"dataset": "agent_sessions", "session_id": "s1"})
    assert [row["name"] for row in result["datasets"]] == ["agent_sessions", "notes"]
    assert result["hidden_code"] == 2


def test_list_still_shows_a_code_dataset_the_session_is_on(switch):
    result = switch._list("host-1", {"dataset": CODE_NAME, "session_id": "s1"})
    assert [row["name"] for row in result["datasets"] if row["current"]] == [CODE_NAME]
    assert result["hidden_code"] == 1


@pytest.mark.parametrize("target", [CODE_NAME, CODE_ID, "service_graph", CUSTOM_ID])
def test_switch_to_a_code_dataset_is_refused_and_changes_nothing(switch, monkeypatch, target):
    _forbid_side_effects(switch, monkeypatch)
    rec = {"dataset": "agent_sessions", "session_id": "s1"}
    with pytest.raises(switch.SwitchError) as refused:
        run_switch(switch, "host-1", rec, target)
    assert refused.value.code == switch.EXIT_CODE_DATASET
    message = str(refused.value)
    assert "code graph" in message and "cognee-code" in message and "cognee-search" in message


def test_switch_does_not_create_a_dataset_named_like_a_code_dataset(switch, monkeypatch):
    _forbid_side_effects(switch, monkeypatch)
    rec = {"dataset": "agent_sessions", "session_id": "s1"}
    with pytest.raises(switch.SwitchError) as refused:
        run_switch(switch, "host-1", rec, "codebase-elsewhere-deadbeef")
    assert refused.value.code == switch.EXIT_CODE_DATASET


def test_naming_the_active_code_dataset_still_only_pins_recall(switch, monkeypatch):
    _forbid_side_effects(switch, monkeypatch)
    pinned: list = []
    monkeypatch.setattr(switch, "recall_is_pinned", lambda host_key: False)
    monkeypatch.setattr(switch, "_read_map_record", lambda host_key: {})
    monkeypatch.setattr(switch, "set_recall_pinned", lambda host, value: pinned.append(value))
    rec = {"dataset": CODE_NAME, "session_id": "s1"}
    result = run_switch(switch, "host-1", rec, CODE_NAME)
    assert result["switched"] is False and pinned == [True]


def test_the_text_listing_says_code_datasets_were_left_out(switch, capsys):
    result = switch._list("host-1", {"dataset": "agent_sessions", "session_id": "s1"})
    switch._print_listing(result, as_json=False)
    out = capsys.readouterr().out
    assert CODE_NAME not in out and "2 code-graph dataset(s) not shown" in out
