"""The remember script of each plugin tags a save with the session's project (#807).

The end-to-end test of this covers the hosts the launch harness can start
(Claude Code and Codex). The scripts of Cursor and Antigravity were changed the
same way, so here every plugin's ``cognee-remember.sh`` runs against the mock
server, for a launch and a pinned project written the way SessionStart writes them.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from utils.isolation import build_env, usable_bash

PROJECT = "project-fixed"
HOST_KEY = "host-1"
SESSION = "sess_1"
DATASET = "primary"

_SETUP = """
import json, sys
sys.path.insert(0, sys.argv[1])
import _plugin_common as common, _project_memory as pm
record = common._session_map_path(sys.argv[2])
record.parent.mkdir(parents=True, exist_ok=True)
record.write_text(json.dumps({
    "session_id": sys.argv[3], "dataset": sys.argv[4], "host_key": sys.argv[2],
    "cwd": sys.argv[5], "base_url": sys.argv[6],
}))
pm.begin(sys.argv[4], sys.argv[3], sys.argv[5])
print(json.dumps(pm.pinned_project(sys.argv[4], sys.argv[3])))
"""


@pytest.fixture
def launch(suite, temp_home, mock_server, tmp_path):
    """Environment of a shell inside a launch whose session pinned ``PROJECT``."""
    bash = usable_bash()
    if bash is None:
        pytest.skip("requires a working POSIX bash")
    project = tmp_path / "project"
    project.mkdir()
    env = build_env(
        suite,
        temp_home,
        service_url=mock_server.url,
        api_key="k",
        extra={
            "COGNEE_PROJECT_NODE_SET": PROJECT,
            "COGNEE_REMEMBER_WAIT_SECONDS": "0",
            "COGNEE_PLUGIN_IN_VENV": "1",
        },
    )
    setup = subprocess.run(
        [
            sys.executable,
            "-c",
            _SETUP,
            str(suite.scripts_dir),
            HOST_KEY,
            SESSION,
            DATASET,
            str(project),
            mock_server.url,
        ],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    assert setup.returncode == 0, setup.stderr
    assert json.loads(setup.stdout.strip().splitlines()[-1])["node_set"] == [PROJECT]
    env.pop("COGNEE_PLUGIN_IN_VENV")

    def remember(*args: str, session_key: str = HOST_KEY) -> dict:
        before = len(mock_server.calls)
        result = subprocess.run(
            [bash, str(suite.scripts_dir / "cognee-remember.sh"), *args],
            env={**env, "COGNEE_SESSION_KEY": session_key},
            cwd=str(project),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        stored = [
            call
            for call in mock_server.calls[before:]
            if call["method"] == "POST" and call["path"] == "/api/v1/remember"
        ]
        assert len(stored) == 1, (len(stored), result.stderr)
        return stored[0]["form_lists"]

    return remember


def test_a_project_memory_gets_the_project_as_a_second_node_set(launch):
    form = launch("we deploy from the release branch", "--node-set", "project_docs")
    assert form["node_set"] == ["project_docs", PROJECT]
    assert form.get("datasetName") == [DATASET]


def test_the_default_node_set_gets_the_project_too(launch):
    assert launch("I prefer tabs over spaces")["node_set"] == ["user_context", PROJECT]


def test_another_dataset_is_written_to_with_the_launchs_project(launch):
    """``--dataset`` names where the memory goes. The project is still looked up
    by the launch's own dataset, under which SessionStart pinned it."""
    form = launch("the staging database is shared", "--node-set", "agent_actions", "-d", "other")
    assert form["node_set"] == ["agent_actions", PROJECT]
    assert form.get("datasetName") == ["other"]


def test_a_save_outside_a_known_launch_keeps_its_one_node_set(launch):
    form = launch("a note", "--node-set", "project_docs", session_key="no-such-launch")
    assert form["node_set"] == ["project_docs"]
