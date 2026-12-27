"""A project node set, from a real SessionStart to the two requests it shapes (#807).

The unit tests build the session's project state by hand. Here the hooks write
it and read it, so the test also holds the one thing those cannot: that the
prompt hook and the remember script look the project up under the same dataset
and session that SessionStart pinned it under.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest
from utils import host_launch as hl
from utils.fixtures import DEFAULT_TEST_API_KEY
from utils.host_launch import HostSession, make_home, write_env_file

PROJECT = "project-fixed"
#: The variables the scripts look for the host's session id in
#: (``resolve_host_key_outside_hook``). Claude Code exports its own to the
#: agent's shell. For Codex the plugin accepts both names below; which of them
#: Codex exports is not confirmed here, so both are run.
_SESSION_VARS = {
    "claude-code": ("CLAUDE_CODE_SESSION_ID",),
    "codex": ("CODEX_SESSION_ID", "CODEX_THREAD_ID"),
}


def _bash() -> str | None:
    return hl.git_bash() if os.name == "nt" else shutil.which("bash")


@pytest.fixture(params=["stores_node_sets", "does_not"])
def session(request, suite, private_mock_server, tmp_path):
    """A started session, against a server that stores node sets on typed entries
    and against one that does not. On the second the session's project state holds
    an error and its captures stay queued; reads and saves still go by the project."""
    if not hl.launches_through_runner(suite):
        pytest.skip(f"{suite.name}: not covered by the host-launch harness")
    mock = private_mock_server
    supported = request.param == "stores_node_sets"
    mock.typed_entry_node_sets = supported
    home = make_home(tmp_path, "Test User")
    write_env_file(home, mock.url, DEFAULT_TEST_API_KEY)
    project = home / "project"
    project.mkdir()
    started = HostSession(
        suite,
        home,
        project,
        mock,
        env_extra={"COGNEE_PROJECT_NODE_SET": PROJECT, "COGNEE_CODING_MEMORY": "false"},
    )
    started.start()
    started.assert_every_hook_succeeded()
    states = [
        json.loads(path.read_text(encoding="utf-8")) for path in home.rglob("project-memory/*.json")
    ]
    assert states, "SessionStart pinned no project"
    assert all(state["node_set"] == [PROJECT] for state in states)
    assert all(bool(state.get("error")) is not supported for state in states), states
    return started


def test_the_prompt_recall_is_filtered_to_the_project(session):
    session.prompt("how do we deploy this service to production?")
    session.assert_every_hook_succeeded()
    graph = [
        call["json"]
        for call in session.mock.calls
        if call["path"] == "/api/v1/recall" and (call.get("json") or {}).get("scope") == ["graph"]
    ]
    assert graph, "the prompt hook sent no graph recall"
    body = graph[-1]
    assert body["node_name"] == [PROJECT, "global", "user_context"]
    assert body["node_name_filter_operator"] == "OR"
    assert "session_id" not in body


def _remember(session: HostSession, text: str, node_set: str, *flags: str) -> dict:
    """The form of the save, run once for each variable the host may name its session by."""
    bash = _bash()
    if not bash:
        pytest.skip("no bash for the agent to run the skill scripts with")
    forms = []
    for variable in _SESSION_VARS[session.suite.name]:
        env = dict(session.env)
        env[variable] = session.sid
        env["COGNEE_REMEMBER_WAIT_SECONDS"] = "0"
        before = len(session.mock.calls)
        script = session.root / "scripts" / "cognee-remember.sh"
        result = subprocess.run(
            [bash, str(script), text, "--node-set", node_set, *flags],
            env=env,
            cwd=str(session.project),
            capture_output=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
        stored = [
            call
            for call in session.mock.calls[before:]
            if call["method"] == "POST" and call["path"] == "/api/v1/remember"
        ]
        assert stored, (variable, result.stderr.decode("utf-8", "replace"))
        forms.append(stored[-1]["form_lists"])
    assert all(form["node_set"] == forms[0]["node_set"] for form in forms), forms
    return forms[0]


def test_a_project_memory_is_saved_under_its_category_and_the_project(session):
    """With ``project_docs`` alone it is in neither the project nor the shared
    sets, and the filter above hides it in every project."""
    form = _remember(session, "we deploy from the release branch", "project_docs")
    assert form["node_set"] == ["project_docs", PROJECT]


def test_a_memory_about_the_user_gets_the_project_too(session):
    """It is read in every project through ``user_context``; the project's tag
    keeps it findable here whatever the recall is set to read."""
    form = _remember(session, "I prefer tabs over spaces", "user_context")
    assert form["node_set"] == ["user_context", PROJECT]


def _target(form: dict) -> tuple:
    return form.get("datasetId"), form.get("datasetName")


def test_a_memory_saved_into_another_dataset_keeps_the_project(session):
    """The project is the launch's, found by the launch's dataset; ``--dataset``
    only says where the memory is written."""
    here = _remember(session, "the build runs on every push", "project_docs")
    there = _remember(
        session, "the staging database is shared", "project_docs", "--dataset", "other"
    )
    assert there["node_set"] == ["project_docs", PROJECT]
    assert _target(there) != _target(here), "the memory must go to the dataset that was named"
