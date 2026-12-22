"""Claude Code's coding-memory default across the processes a session runs.

Each hook is its own process, started by Claude Code with Claude Code's
environment, and session start hands its own environment to the workers it
spawns. With ``COGNEE_CODING_MEMORY`` unset, coding memory is on in local mode.
The URL resolvers write the local URL into ``COGNEE_BASE_URL`` of their own
process, and every child inherits it, so this runs the real resolver in a fresh
process and checks the decision there and in a child.

The harness pins ``COGNEE_CODING_MEMORY=false`` for every other test; here it
is removed, so these are the only subprocess tests of the default itself.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from utils.isolation import build_env

#: Runs in a fresh process: resolve the URL as a hook does, then ask every
#: check, here and in a child that inherits this process's environment.
_PROBE = r"""
import json, os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import _plugin_common as pc
import _edit_area, config

pc.resolve_runtime_mode()
child = subprocess.run(
    [sys.executable, "-c",
     "import json, sys; sys.path.insert(0, sys.argv[1]); import _edit_area, config;"
     "print(json.dumps([config.coding_memory_enabled(), _edit_area.is_area_on()]))",
     sys.argv[1]],
    capture_output=True, text=True, env=dict(os.environ), check=True,
)
print(json.dumps({
    "url": os.environ.get("COGNEE_BASE_URL", ""),
    "here": [config.coding_memory_enabled(), _edit_area.is_area_on()],
    "child": json.loads(child.stdout),
}))
"""


@pytest.fixture
def probe(suite, temp_home):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: coding memory is not on by default here")

    def run(env_file: str = "", **extra: str) -> dict:
        if env_file:
            (temp_home / ".cognee").mkdir(parents=True, exist_ok=True)
            (temp_home / ".cognee" / ".env").write_text(env_file, encoding="utf-8")
        env = build_env(suite, temp_home, extra=extra)
        env.pop("COGNEE_CODING_MEMORY")  # the harness pins it off; this is the default
        result = subprocess.run(
            [sys.executable, "-c", _PROBE, str(suite.scripts_dir)],
            env=env,
            cwd=str(temp_home),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout.strip().splitlines()[-1])

    return run


def test_unset_is_on_in_a_hook_and_its_children_after_the_url_is_written(probe):
    seen = probe()
    assert seen["url"].startswith("http://localhost:")  # the resolver wrote it
    assert seen["here"] == [True, False]  # lessons, and no edits area
    assert seen["child"] == [True, False]  # lessons, and no edits area


def test_a_localhost_url_the_user_set_is_local_mode(probe):
    seen = probe(COGNEE_BASE_URL="http://localhost:8011")
    assert seen["here"] == [True, False]  # lessons, and no edits area
    assert seen["child"] == [True, False]  # lessons, and no edits area


def test_the_opt_out_in_the_env_file_holds_in_every_process(probe):
    seen = probe(env_file="COGNEE_CODING_MEMORY=false\n")
    assert seen["here"] == [False, False]
    assert seen["child"] == [False, False]


def test_a_remote_url_is_cloud_mode_and_off(probe):
    seen = probe(env_file="COGNEE_BASE_URL=https://tenant.cognee.example\n")
    assert seen["here"] == [False, False]
    assert seen["child"] == [False, False]
