"""Every hook keeps its payload when it re-execs into the plugin venv (SDK-2156).

Claude Code starts a hook under the host's python3, and importing ``_plugin_common``
re-execs it under the plugin venv. A hook that read its stdin first started again
with nothing to read: the Stop hook did, after it had closed the review, and the
review's line never reached the user. Each hook of hooks.json runs here through
hook_runner.py, as Claude Code starts it, with a stand-in venv that writes down
what it got on stdin (``utils.venv_stub``).
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from utils.coding_memory import git
from utils.hooklog import hook_events
from utils.venv_stub import install_venv_stub, read_starts

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="os.execv starts a new process on Windows (SDK-1010)"
)

TOOLS = {
    "Bash": {"command": "ls"},
    "Read": {"file_path": "app.py"},
    "Grep": {"pattern": "f"},
    "Glob": {"pattern": "*.py"},
    "Edit": {"file_path": "app.py", "old_string": "1", "new_string": "2"},
    "Write": {"file_path": "new.py", "content": "x = 1\n"},
    "Agent": {"subagent_type": "cognee-memory:cognee-edit", "prompt": "p", "description": "d"},
}
#: What each event adds to the payload every hook gets.
EVENTS = {
    "SessionStart": {"source": "startup"},
    "UserPromptSubmit": {"prompt": "hello"},
    "SubagentStart": {"agent_id": "a1", "agent_type": "cognee-memory:cognee-review-behaviour"},
    "SubagentStop": {
        "agent_id": "a1",
        "agent_type": "cognee-memory:cognee-review-behaviour",
        "last_assistant_message": "done",
    },
    "Stop": {"stop_hook_active": False},
    "StopFailure": {"error": "rate_limit"},
    "PreCompact": {"trigger": "auto"},
    "SessionEnd": {"reason": "other"},
}


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the hooks of this test are Claude Code's")
    return suite


def _hooks(suite) -> list:
    """``(id, event, argv, payload extra)`` for each hook command of hooks.json; a tool
    hook gets the first tool its matcher names."""
    hooks = json.loads((suite.scripts_dir.parent / "hooks" / "hooks.json").read_text())["hooks"]
    found = []
    for event, entries in hooks.items():
        for entry in entries:
            for hook in entry.get("hooks", []):
                command = hook["command"].split(" || ")[0]
                command = command.replace("${CLAUDE_PLUGIN_ROOT}", str(suite.scripts_dir.parent))
                argv = shlex.split(command)[1:]  # without the host's python3
                extra = dict(EVENTS.get(event, {}))
                if event in ("PreToolUse", "PostToolUse"):
                    tool = next(n for n in TOOLS if n in str(entry.get("matcher") or "Bash"))
                    extra = {"tool_name": tool, "tool_input": TOOLS[tool], "tool_use_id": "t1"}
                    if event == "PostToolUse":
                        extra["tool_response"] = {"stdout": "", "content": "ok", "agentId": "a1"}
                name = " ".join(Path(arg).name for arg in argv[1:])
                found.append((f"{event}:{name}", event, argv, extra))
    return found


def _run(argv: list, home: Path, cwd: Path, payload: dict) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COGNEE_", "CLAUDE"))}
    env.update(
        HOME=str(home),
        COGNEE_CODING_MEMORY="true",
        # Nothing answers there: a hook that asks the server gets a refusal at once.
        COGNEE_BASE_URL="http://127.0.0.1:9",
    )
    return subprocess.run(
        [sys.executable, *argv],
        input=json.dumps(payload),
        env=env,
        cwd=str(cwd),
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    git(root, "init", "-q")
    return root


def test_every_hook_reexecs_with_its_payload_whole(claude, temp_home, checkout):
    received = install_venv_stub(temp_home, run=False)
    lost = []
    for hook_id, event, argv, extra in _hooks(claude):
        payload = {
            "session_id": "s1",
            "prompt_id": "p1",
            "cwd": str(checkout),
            "transcript_path": str(checkout / "t.jsonl"),
            "hook_event_name": event,
            **extra,
        }
        received.unlink(missing_ok=True)
        result = _run(argv, temp_home, checkout, payload)
        assert result.returncode == 0, (hook_id, result.stderr)
        starts = read_starts(received)
        # A hook that re-execs does it before reading: the venv gets every byte.
        if starts and starts != [len(json.dumps(payload).encode("utf-8"))]:
            lost.append((hook_id, starts))
    assert lost == [], "these hooks re-execed with stdin already read"
    skipped = [d for event, d in hook_events(claude, temp_home) if "reexec_skipped" in event]
    assert skipped == [], "these hooks read stdin before importing _plugin_common"


def test_a_hook_that_read_its_payload_first_keeps_it_and_is_named(
    claude, temp_home, tmp_path, checkout
):
    received = install_venv_stub(temp_home, run=False)
    script = tmp_path / "late-import-hook.py"
    script.write_text(
        "import json, sys\n"
        f"sys.path.insert(0, {str(claude.scripts_dir)!r})\n"
        "payload = json.loads(sys.stdin.read())\n"
        "import _plugin_common  # after the read: the re-exec would lose the payload\n"
        "print(json.dumps({'systemMessage': 'got ' + payload['hook_event_name']}))\n",
        encoding="utf-8",
    )
    runner = str(claude.scripts_dir / "hook_runner.py")
    result = _run([runner, str(script)], temp_home, checkout, {"hook_event_name": "Stop"})
    assert json.loads(result.stdout) == {"systemMessage": "got Stop"}, result.stderr
    assert read_starts(received) == [], "not re-execed"
    skipped = [d for event, d in hook_events(claude, temp_home) if "reexec_skipped" in event]
    assert skipped == [{"script": "late-import-hook.py"}]
