"""A project node set, from a real SessionStart to the two requests it shapes (#807).

The unit tests build the session's project state by hand. Here the hooks write
it and read it, so the test also holds the one thing those cannot: that the
prompt hook and the remember script look the project up under the same dataset
and session that SessionStart pinned it under.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest
from utils import host_launch as hl
from utils.fixtures import DEFAULT_TEST_API_KEY
from utils.host_launch import HostSession, make_home, write_env_file

PROJECT = "project-fixed"
#: The variable each host exports to the agent's shell with its session id; the
#: scripts find the launch by it (``resolve_host_key_outside_hook``).
_SESSION_VAR = {"claude-code": "CLAUDE_CODE_SESSION_ID", "codex": "CODEX_SESSION_ID"}


def _bash() -> str | None:
    return hl.git_bash() if os.name == "nt" else shutil.which("bash")


@pytest.fixture
def session(suite, private_mock_server, tmp_path):
    if not hl.launches_through_runner(suite):
        pytest.skip(f"{suite.name}: not covered by the host-launch harness")
    mock = private_mock_server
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


def _remember(session: HostSession, text: str, node_set: str) -> list[str]:
    bash = _bash()
    if not bash:
        pytest.skip("no bash for the agent to run the skill scripts with")
    env = dict(session.env)
    env[_SESSION_VAR[session.suite.name]] = session.sid
    env["COGNEE_REMEMBER_WAIT_SECONDS"] = "0"
    before = len(session.mock.calls)
    result = subprocess.run(
        [bash, str(session.root / "scripts" / "cognee-remember.sh"), text, "--node-set", node_set],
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
    assert stored, result.stderr.decode("utf-8", "replace")
    return stored[-1]["form_lists"]["node_set"]


def test_a_project_memory_is_saved_under_its_category_and_the_project(session):
    """With ``project_docs`` alone it is in neither the project nor the shared
    sets, and the filter above hides it in every project."""
    assert _remember(session, "we deploy from the release branch", "project_docs") == [
        "project_docs",
        PROJECT,
    ]


def test_a_memory_about_the_user_gets_the_project_too(session):
    """It is read in every project through ``user_context``; the project's tag
    keeps it findable here whatever the recall is set to read."""
    assert _remember(session, "I prefer tabs over spaces", "user_context") == [
        "user_context",
        PROJECT,
    ]
