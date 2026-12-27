"""Graph recall is scoped to the session's project node set plus the shared sets.

A project named either by the pinned project tag (COGNEE_PROJECT_NODE_SET) or by
COGNEE_RECALL_PROJECT_NODE_SET filters the graph lane with
``node_name=[project, *shared]`` (OR). Session and trace scopes stay unfiltered,
COGNEE_RECALL_PROJECT_SCOPE=false disables the filter, and a session that names
no project recalls exactly as before.

The recall on every prompt leaves the session id out of its graph request, so
the session's conversation is not added to it. It names the session apart
(``project_session_id``) and is filtered the same way (#807).
"""

import importlib
import json
import subprocess

import pytest
from utils.recall import drive_recall

OPENAPI = {
    "components": {
        "schemas": {name: {"properties": {"node_set": {}}} for name in ("QAEntry", "TraceEntry")}
    }
}
# A backend without typed-entry tagging: capture cannot be tagged there, but
# recall filtering must still work, since it only needs node_name.
OPENAPI_UNTAGGED = {"components": {"schemas": {"QAEntry": {"properties": {}}}}}


def _env(suite, isolated_modules, monkeypatch, tmp_path, tag, *, schema=OPENAPI, **env):
    pm = isolated_modules(suite, "_project_memory")
    common = isolated_modules(suite, "_plugin_common")
    monkeypatch.setattr(common, "resolved_http_endpoint_auth", lambda: ("https://tenant", "key"))
    monkeypatch.setattr(common, "_PLUGIN_DIR", tmp_path)
    # Environment is set after the modules exist: the isolation fixture starts
    # every suite from a clean environment.
    if tag:
        monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", tag)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    pm.begin("primary", "s", str(tmp_path))
    calls = []

    def request(path, payload=None, **kwargs):
        calls.append((path, payload))
        if path == "/openapi.json":
            return schema
        return []

    monkeypatch.setattr(common, "_json_http_request", request)
    pm.prepare("primary", "s")
    return common, calls


def _recall(common, scope):
    return common.recall_via_http("q", dataset="primary", session_id="s", top_k=3, scope=scope)


def test_graph_scope_is_filtered_to_project_and_shared_sets(
    suite, isolated_modules, monkeypatch, tmp_path
):
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "project-fixed")
    _recall(common, ["graph"])
    payload = calls[-1][1]
    assert payload["node_name"] == ["project-fixed", "global", "user_context"]
    assert payload["node_name_filter_operator"] == "OR"


def test_session_scopes_stay_unfiltered(suite, isolated_modules, monkeypatch, tmp_path):
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "project-fixed")
    _recall(common, ["session"])
    assert "node_name" not in calls[-1][1]


def test_shared_node_sets_are_configurable(suite, isolated_modules, monkeypatch, tmp_path):
    common, calls = _env(
        suite,
        isolated_modules,
        monkeypatch,
        tmp_path,
        "project-fixed",
        COGNEE_RECALL_SHARED_NODE_SETS="team, house-rules",
    )
    _recall(common, ["graph"])
    assert calls[-1][1]["node_name"] == ["project-fixed", "team", "house-rules"]


def test_scope_can_be_disabled_while_capture_stays_tagged(
    suite, isolated_modules, monkeypatch, tmp_path
):
    common, calls = _env(
        suite,
        isolated_modules,
        monkeypatch,
        tmp_path,
        "project-fixed",
        COGNEE_RECALL_PROJECT_SCOPE="false",
    )
    _recall(common, ["graph"])
    assert "node_name" not in calls[-1][1]


def test_no_project_means_no_filter(suite, isolated_modules, monkeypatch, tmp_path):
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "")
    _recall(common, ["graph"])
    assert "node_name" not in calls[-1][1]


def test_recall_only_variable_scopes_without_a_pinned_tag(
    suite, isolated_modules, monkeypatch, tmp_path
):
    """The point of the recall-only name: no typed-entry tagging required."""
    common, calls = _env(
        suite,
        isolated_modules,
        monkeypatch,
        tmp_path,
        "",
        schema=OPENAPI_UNTAGGED,
        COGNEE_RECALL_PROJECT_NODE_SET="project-fixed",
    )
    _recall(common, ["graph"])
    payload = calls[-1][1]
    assert payload["node_name"] == ["project-fixed", "global", "user_context"]
    assert payload["node_name_filter_operator"] == "OR"


def test_pinned_tag_wins_over_the_recall_only_variable(
    suite, isolated_modules, monkeypatch, tmp_path
):
    common, calls = _env(
        suite,
        isolated_modules,
        monkeypatch,
        tmp_path,
        "pinned",
        COGNEE_RECALL_PROJECT_NODE_SET="fallback",
    )
    _recall(common, ["graph"])
    assert calls[-1][1]["node_name"] == ["pinned", "global", "user_context"]


@pytest.mark.parametrize("value", ["auto", "off", "0", "false", "no", "   "])
def test_recall_only_variable_ignores_non_names(
    suite, isolated_modules, monkeypatch, tmp_path, value
):
    common, calls = _env(
        suite,
        isolated_modules,
        monkeypatch,
        tmp_path,
        "",
        schema=OPENAPI_UNTAGGED,
        COGNEE_RECALL_PROJECT_NODE_SET=value,
    )
    _recall(common, ["graph"])
    assert "node_name" not in calls[-1][1]


def test_user_preferences_stay_recallable_in_every_project(
    suite, isolated_modules, monkeypatch, tmp_path
):
    """cognee-remember files the user's own preferences under user_context; they
    belong to the user, not one project, so the default shared sets keep them."""
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "project-fixed")
    _recall(common, ["graph"])
    assert "user_context" in calls[-1][1]["node_name"]


def test_a_project_named_by_its_remote_also_recalls_what_its_path_tagged(
    suite, isolated_modules, monkeypatch, tmp_path
):
    # SDK-2022: "auto" names the project by its git remote. What the checkout stored
    # under its path tag before stays recallable: both tags scope the graph, OR-joined.
    if suite.name not in ("claude-code", "codex"):
        pytest.skip(f"{suite.name}: projects are named by their path there")
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "git@github.com:acme/app.git"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "auto")
    _recall(common, ["graph"])
    names = calls[-1][1]["node_name"]
    assert len(names) == 4 and names[-2:] == ["global", "user_context"]
    assert names[0].startswith("project-app-"), "the project, by its remote"
    assert names[1].startswith("project-") and names[1] != names[0], "the checkout, by path"


def test_a_session_from_before_the_remote_tag_reads_lessons_and_recall_alike(
    suite, isolated_modules, monkeypatch, tmp_path
):
    """A session pinned before SDK-2022 has no tags to read with in its state.

    Resumed after the upgrade, its lessons worked them out from the folder while its
    graph recall kept the old tag alone. Both now go through one rule.
    """
    if suite.name not in ("claude-code", "codex"):
        pytest.skip(f"{suite.name}: a project is named by its folder")
    repo = tmp_path / "app"
    repo.mkdir()
    for args in (["init", "-q"], ["remote", "add", "origin", "git@github.com:Acme/App.git"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    monkeypatch.chdir(repo)
    pm = isolated_modules(suite, "_project_memory")
    common = isolated_modules(suite, "_plugin_common")
    monkeypatch.setattr(common, "resolved_http_endpoint_auth", lambda: ("https://tenant", "key"))
    monkeypatch.setattr(common, "_PLUGIN_DIR", tmp_path)
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "auto")
    calls = []
    monkeypatch.setattr(
        common,
        "_json_http_request",
        lambda path, payload=None, **kwargs: (
            calls.append((path, payload)) or (OPENAPI if path == "/openapi.json" else [])
        ),
    )
    logged = []
    monkeypatch.setattr(
        common, "hook_log", lambda event, detail=None: logged.append((event, detail))
    )
    pm.begin("primary", "s", str(repo))
    pm.prepare("primary", "s")
    old = pm._project_identity.path_tag(str(repo.resolve()))
    new = pm.project_tag(str(repo), "auto")
    assert new != old
    # The log says which name the session got and from what.
    chosen = [detail for event, detail in logged if event == "project_tag_chosen"]
    assert chosen == [{"tag": new, "source": "remote:origin", "read_tags": 2}]

    # The state as a session from before wrote it: the path tag, and no tags to read with.
    path = pm._path("primary", "s")
    state = json.loads(path.read_text(encoding="utf-8"))
    state.pop("read_node_sets", None)
    state["node_set"] = [old]
    path.write_text(json.dumps(state), encoding="utf-8")

    _recall(common, ["graph"])
    assert calls[-1][1]["node_name"][:2] == [old, new]
    # The lessons ask the same function (``_coding_memory.project_read_scopes``).
    assert pm.resolve_read_node_sets(pm.route("primary", "s"), str(repo)) == [[new], [old]]
    pinned = {"read_node_sets": [["project-pinned"]]}
    assert pm.resolve_read_node_sets(pinned, str(repo)) == [["project-pinned"]]


@pytest.mark.parametrize("broken", ["pending", "another_user", "error"])
def test_lessons_from_before_are_read_when_the_session_state_cannot_be_used(
    suite, isolated_modules, monkeypatch, tmp_path, broken
):
    """``route`` raises while setup is pending, for another user, or on a stored error.

    The lessons a folder stored before SDK-2022 carry its path tag. That tag has to
    stay among the scopes read, or those lessons are silently no longer found.
    """
    if suite.name not in ("claude-code", "codex"):
        pytest.skip(f"{suite.name}: a project is named by its folder")
    repo = tmp_path / "app"
    repo.mkdir()
    for args in (["init", "-q"], ["remote", "add", "origin", "git@github.com:Acme/App.git"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    monkeypatch.chdir(repo)
    pm = isolated_modules(suite, "_project_memory")
    common = isolated_modules(suite, "_plugin_common")
    coding = isolated_modules(suite, "_coding_memory")
    monkeypatch.setattr(common, "resolved_http_endpoint_auth", lambda: ("https://tenant", "key"))
    monkeypatch.setattr(common, "_PLUGIN_DIR", tmp_path)
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "auto")
    monkeypatch.setattr(
        common,
        "_json_http_request",
        lambda path, payload=None, **kwargs: OPENAPI if path == "/openapi.json" else [],
    )
    pm.begin("primary", "s", str(repo))
    pm.prepare("primary", "s")
    old = pm._project_identity.path_tag(str(repo.resolve()))
    new = pm.project_tag(str(repo), "auto")
    assert coding.project_read_scopes("primary", "s", str(repo)) == [[new], [old]]

    path = pm._path("primary", "s")
    state = json.loads(path.read_text(encoding="utf-8"))
    state.update(
        {
            "pending": {"pending": True},
            "another_user": {"identity": "someone-else"},
            "error": {"error": "project memory setup failed"},
        }[broken]
    )
    path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(RuntimeError):
        pm.route("primary", "s")
    assert coding.project_read_scopes("primary", "s", str(repo)) == [[new], [old]]


# --- The recall on every prompt: a graph request without the session (#807) -----


def _prompt_recall(common, **kwargs):
    """The graph request as the prompt hook sends it: no session, the project's session apart."""
    return common.recall_via_http(
        "q",
        dataset="primary",
        session_id="",
        project_session_id="s",
        top_k=3,
        scope=["graph"],
        **kwargs,
    )


def test_prompt_recall_is_filtered_to_the_project_without_the_session(
    suite, isolated_modules, monkeypatch, tmp_path
):
    """The bug: with the session id left out, no project was found for the
    request, no filter was sent, and memory of other projects came back."""
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "project-fixed")
    _prompt_recall(common)
    payload = calls[-1][1]
    assert payload["node_name"] == ["project-fixed", "global", "user_context"]
    assert payload["node_name_filter_operator"] == "OR"
    # Still no session: its history must not come back with the context.
    assert "session_id" not in payload
    assert payload["datasets"] == ["primary"]


def test_a_graph_recall_that_names_no_session_at_all_stays_unfiltered(
    suite, isolated_modules, monkeypatch, tmp_path
):
    """The recap and the evidence index read across projects on purpose."""
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "project-fixed")
    common.recall_via_http("q", dataset="primary", session_id="", top_k=3, scope=["graph"])
    assert "node_name" not in calls[-1][1]


def test_prompt_recall_without_a_project_is_sent_as_before(
    suite, isolated_modules, monkeypatch, tmp_path
):
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "")
    _prompt_recall(common, auto_route=True)
    payload = calls[-1][1]
    assert "node_name" not in payload
    # Auto recall still lets the server route a request that names no project.
    assert "datasets" not in payload and "dataset_ids" not in payload


def test_prompt_recall_of_a_project_names_its_dataset_under_auto_recall(
    suite, isolated_modules, monkeypatch, tmp_path
):
    """A session with a project keeps its explicit scope (``recall_via_http``)."""
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "project-fixed")
    _prompt_recall(common, auto_route=True)
    payload = calls[-1][1]
    assert payload["datasets"] == ["primary"]
    assert payload["node_name"][0] == "project-fixed"


@pytest.mark.parametrize("broken", ["pending", "another_user", "error"])
def test_prompt_recall_stays_filtered_when_the_session_state_stops_writes(
    suite, isolated_modules, monkeypatch, tmp_path, broken
):
    """``route`` raises in these states, which is right for a write. The read
    neither fails nor loses its filter: the project is still the same one."""
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "project-fixed")
    pm = importlib.import_module("_project_memory")
    path = pm._path("primary", "s")
    state = json.loads(path.read_text(encoding="utf-8"))
    state.update(
        {
            "pending": {"pending": True},
            "another_user": {"identity": "someone-else"},
            "error": {"error": "project memory setup failed"},
        }[broken]
    )
    path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(RuntimeError):
        pm.route("primary", "s")
    before = len(calls)
    _prompt_recall(common)
    assert len(calls) == before + 1, "the read asks the server nothing but the recall"
    assert calls[-1][1]["node_name"] == ["project-fixed", "global", "user_context"]


def test_prompt_recall_reads_the_primary_dataset_of_a_companion_session(
    suite, isolated_modules, monkeypatch, tmp_path
):
    """Only the project's names are taken from the session: the request goes to
    the dataset the hook named, as it did before, and not to the companion too."""
    common, calls = _env(suite, isolated_modules, monkeypatch, tmp_path, "project-fixed")
    pm = importlib.import_module("_project_memory")
    path = pm._path("primary", "s")
    state = json.loads(path.read_text(encoding="utf-8"))
    state["write"] = "primary-agent_sessions"
    path.write_text(json.dumps(state), encoding="utf-8")
    before = len(calls)
    _prompt_recall(common)
    assert len(calls) == before + 1
    assert calls[-1][1]["datasets"] == ["primary"]


def test_the_prompt_hook_names_the_session_for_the_project(suite, hook_module, monkeypatch):
    """The hook's side of it: the graph request has no session id, and says
    which session's project it belongs to."""
    lookup = hook_module(suite, "session-context-lookup.py")
    run = drive_recall(lookup, monkeypatch, recall={"graph": []})
    sent = run.kwargs["graph"]
    assert sent["session_id"] == ""
    assert sent["project_session_id"] == "sid"
