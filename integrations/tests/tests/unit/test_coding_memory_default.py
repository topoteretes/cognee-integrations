"""The shipped default of ``COGNEE_CODING_MEMORY``, with the variable not set.

The shared test environment forces the setting to ``false`` (see
``utils.isolation``) and the coding memory tests set it to ``true``, so nothing
else runs a hook the way an install with no configuration does. These tests do:
the server defaults ``apply_cognee_env`` sets, and the hooks as their own
processes with the variable removed from their environment.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from utils.coding_memory import require_coding
from utils.isolation import build_env

SERVER_SETTINGS = ("DISTILLATION_MODE", "AUTO_FEEDBACK", "COGNEE_PROJECT_NODE_SET")
CODING = {
    "DISTILLATION_MODE": "coding",
    "AUTO_FEEDBACK": "false",
    "COGNEE_PROJECT_NODE_SET": "auto",
}
STANDARD = {"DISTILLATION_MODE": None, "AUTO_FEEDBACK": "true", "COGNEE_PROJECT_NODE_SET": None}


def _unset(monkeypatch, name: str) -> None:
    """Remove ``name`` for this test and have it removed again afterwards:
    ``apply_cognee_env`` writes to ``os.environ`` directly, and monkeypatch only
    restores a variable it has seen."""
    monkeypatch.setenv(name, "")
    monkeypatch.delenv(name)


@pytest.mark.parametrize(
    ("setting", "claude_code", "codex"),
    [
        (None, CODING, STANDARD),
        ("", CODING, STANDARD),
        ("false", STANDARD, STANDARD),
        ("off", STANDARD, STANDARD),
        ("true", CODING, CODING),
        # Neither an on word nor an off word: each host keeps its default.
        ("disabled", CODING, STANDARD),
    ],
)
def test_the_server_defaults_follow_the_setting(
    suite, isolated_modules, monkeypatch, setting, claude_code, codex
):
    """``apply_cognee_env`` is what puts a server the plugin starts in coding
    distillation. Unset, Claude Code sets it and Codex does not."""
    require_coding(suite)
    common = isolated_modules(suite, "_plugin_common")
    for name in SERVER_SETTINGS:
        _unset(monkeypatch, name)
    _unset(monkeypatch, "COGNEE_CODING_MEMORY")
    if setting is not None:
        monkeypatch.setenv("COGNEE_CODING_MEMORY", setting)

    common.apply_cognee_env()

    expected = claude_code if suite.name == "claude-code" else codex
    assert {name: common.os.environ.get(name) for name in SERVER_SETTINGS} == expected


def test_an_explicit_server_setting_is_kept(suite, isolated_modules, monkeypatch):
    require_coding(suite)
    if suite.name != "claude-code":
        pytest.skip("Codex sets no coding default to override")
    common = isolated_modules(suite, "_plugin_common")
    _unset(monkeypatch, "COGNEE_CODING_MEMORY")
    monkeypatch.setenv("AUTO_FEEDBACK", "true")
    _unset(monkeypatch, "DISTILLATION_MODE")
    _unset(monkeypatch, "COGNEE_PROJECT_NODE_SET")
    common.apply_cognee_env()
    assert common.os.environ["AUTO_FEEDBACK"] == "true"
    assert common.os.environ["DISTILLATION_MODE"] == "coding"


# -- The hooks with the variable removed ----------------------------------------------


def _run(suite, script, payload, temp_home, project_dir, service_url, setting=None):
    """Run a hook as its own process. ``setting`` None removes the variable."""
    env = build_env(
        suite, temp_home, service_url=service_url, api_key="test-api-key", cwd=project_dir
    )
    env.pop("COGNEE_CODING_MEMORY", None)
    if setting is not None:
        env["COGNEE_CODING_MEMORY"] = setting
    return subprocess.run(
        [sys.executable, str(suite.scripts_dir / script)],
        input=json.dumps(payload),
        env=env,
        cwd=str(project_dir),
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )


def _events(temp_home) -> list:
    names = []
    for path in temp_home.rglob("hook.log"):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                names.append(str(json.loads(line).get("event") or ""))
            except ValueError:
                continue
    return names


def _coding_state(temp_home) -> list:
    """The coding state of this home: one file per session that began a request."""
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in temp_home.rglob("coding/sessions/*.json")
    ]


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip("coding memory is the default in Claude Code only")
    return suite


def test_the_prompt_hook_takes_the_coding_branch_when_unset(
    claude, temp_home, project_dir, payloads, mock_server
):
    """No setting: the prompt hook records the request for the capture at Stop
    and makes no recall. Set to false, it recalls and records nothing."""
    prompt = payloads.user_prompt(prompt="why does the auth test fail?", cwd=str(project_dir))

    result = _run(
        claude, "session-context-lookup.py", prompt, temp_home, project_dir, mock_server.url
    )
    assert result.returncode == 0, result.stderr
    assert [state["turns"][-1]["prompt"] for state in _coding_state(temp_home)] == [
        "why does the auth test fail?"
    ]
    mock_server.assert_not_called("POST", "/api/v1/recall")


def test_the_prompt_hook_recalls_when_the_setting_is_off(
    claude, temp_home, project_dir, payloads, mock_server
):
    prompt = payloads.user_prompt(prompt="why does the auth test fail?", cwd=str(project_dir))
    result = _run(
        claude,
        "session-context-lookup.py",
        prompt,
        temp_home,
        project_dir,
        mock_server.url,
        "false",
    )
    assert result.returncode == 0, result.stderr
    assert _coding_state(temp_home) == []
    mock_server.assert_called("POST", "/api/v1/recall")


def test_a_tool_call_is_not_sent_on_its_own_when_unset(
    claude, temp_home, project_dir, payloads, mock_server
):
    """Per-call capture is the standard mode's: with no setting the hook leaves
    before it reads the call, and Stop sends the request as a whole."""
    call = payloads.post_tool_use(tool_input={"command": "pytest -q"})
    before = len(mock_server.calls)

    result = _run(claude, "store-to-session.py", call, temp_home, project_dir, mock_server.url)

    assert result.returncode == 0, result.stderr
    assert len(mock_server.calls) == before
    assert "trace_stored" not in _events(temp_home)


def test_a_tool_call_is_sent_on_its_own_when_the_setting_is_off(
    claude, temp_home, project_dir, payloads, mock_server
):
    call = payloads.post_tool_use(tool_input={"command": "pytest -q"})
    result = _run(
        claude, "store-to-session.py", call, temp_home, project_dir, mock_server.url, "false"
    )
    assert result.returncode == 0, result.stderr
    mock_server.assert_called("POST", "/api/v1/remember/entry")
    assert "trace_stored" in _events(temp_home)


# -- Session start ---------------------------------------------------------------------


@pytest.fixture
def repo(project_dir):
    def git(*args):
        subprocess.run(["git", *args], cwd=project_dir, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("config", "commit.gpgsign", "false")
    (project_dir / "app.py").write_text("def start():\n    return 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "init")
    git("remote", "add", "origin", "git@github.com:acme/proj.git")
    return project_dir.resolve()


def test_a_new_repository_is_asked_about_when_unset(claude, temp_home, repo, payloads, mock_server):
    """Coding memory is what runs with no setting, and review, rules and symbol
    stamps need the code graph: the session still asks before indexing."""
    start = payloads.session_start(cwd=str(repo))
    result = _run(claude, "session-start.py", start, temp_home, repo, mock_server.url)
    assert result.returncode == 0, result.stderr
    assert "code_index_offered" in _events(temp_home)
    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "cognee-index-repo.sh" in context
    assert "coding_memory_setting_unknown" not in _events(temp_home)


def test_session_start_logs_a_value_it_does_not_know(
    claude, temp_home, project_dir, payloads, mock_server
):
    start = payloads.session_start(cwd=str(project_dir))
    result = _run(
        claude, "session-start.py", start, temp_home, project_dir, mock_server.url, "disabled"
    )
    assert result.returncode == 0, result.stderr
    logged = [
        json.loads(line)
        for path in temp_home.rglob("hook.log")
        for line in path.read_text(encoding="utf-8").splitlines()
        if '"coding_memory_setting_unknown"' in line
    ]
    assert len(logged) == 1
    assert logged[0]["detail"] == {"value": "disabled", "coding": True}
