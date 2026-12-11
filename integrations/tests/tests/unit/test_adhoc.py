"""Check scripts in ``.cognee/adhoc/`` and ``cognee-adhoc`` (SDK-2022), Claude Code only."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import pytest
from utils.suites import state_dir


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: check scripts are a Claude Code feature")
    return suite


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root.resolve()


def _script(repo, name: str, body: str):
    path = repo / ".cognee" / "adhoc" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _git_status(repo) -> str:
    return subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_a_check_script_runs_from_the_root_and_its_folder_stays_out_of_git(claude, run_hook, repo):
    _script(repo, "probe.py", "import os, sys\nprint(os.getcwd())\nsys.exit(3)\n")
    for _ in range(2):
        result = run_hook(claude, "cognee-adhoc.py", "probe.py", cwd=repo)
        assert result.returncode == 3, result.stderr
        assert result.stdout.strip() == str(repo)
    assert _git_status(repo) == ""
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert exclude.splitlines().count("/.cognee/adhoc/") == 1


def test_a_script_outside_the_folder_is_not_run(claude, run_hook, repo):
    (repo / "outside.py").write_text("open('ran', 'w').close()\n", encoding="utf-8")
    result = run_hook(claude, "cognee-adhoc.py", "outside.py", cwd=repo)
    assert result.returncode == 2
    assert not (repo / "ran").exists()


def test_a_script_that_came_with_the_repository_is_not_run(claude, run_hook, repo):
    # The allow rule is for scripts written here. One that git tracks was written by
    # whoever committed it, so a clone must not run it without a permission prompt.
    _script(repo, "shipped.py", "open('ran', 'w').close()\n")
    subprocess.run(["git", "add", "-f", ".cognee/adhoc/shipped.py"], cwd=repo, check=True)
    result = run_hook(claude, "cognee-adhoc.py", "shipped.py", cwd=repo)
    assert result.returncode == 2
    assert "tracked by git" in result.stderr
    assert not (repo / "ran").exists()


def test_a_script_is_not_run_when_git_cannot_say_whether_it_is_tracked(claude, run_hook, repo):
    # With a damaged index git lists nothing. That is not "not tracked": the script
    # may have come with the repository, which is the case the check is there for.
    _script(repo, "shipped.py", "open('ran', 'w').close()\n")
    subprocess.run(["git", "add", "-f", ".cognee/adhoc/shipped.py"], cwd=repo, check=True)
    (repo / ".git" / "index").write_bytes(b"not an index")
    result = run_hook(claude, "cognee-adhoc.py", "shipped.py", cwd=repo)
    assert result.returncode == 2
    assert "git could not say" in result.stderr
    assert not (repo / "ran").exists()


def test_a_folder_outside_git_still_runs_its_scripts(claude, run_hook, tmp_path):
    folder = (tmp_path / "plain").resolve()
    _script(folder, "probe.py", "import sys\nsys.exit(3)\n")
    assert run_hook(claude, "cognee-adhoc.py", "probe.py", cwd=folder).returncode == 3


def test_the_time_limit_stops_a_script(claude, run_hook, repo):
    _script(repo, "slow.py", "import time\ntime.sleep(30)\n")
    started = time.monotonic()
    result = run_hook(claude, "cognee-adhoc.py", "--timeout", "1", "slow.py", cwd=repo)
    assert result.returncode == 124
    assert "stopped after 1 s" in result.stderr
    assert time.monotonic() - started < 15


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals and process groups")
def test_a_script_is_stopped_when_the_command_is_stopped(claude, repo, temp_home):
    # The host ends a tool call by stopping the command. The script runs in a session of
    # its own, so the command has to pass the stop on, or the script runs on.
    _script(
        repo,
        "slow.py",
        "import os, time\nopen('pid', 'w').write(str(os.getpid()))\ntime.sleep(60)\n",
    )
    env = {**os.environ, "HOME": str(temp_home), "USERPROFILE": str(temp_home)}
    command = subprocess.Popen(
        [sys.executable, str(claude.scripts_dir / "cognee-adhoc.py"), "slow.py"], cwd=repo, env=env
    )
    try:
        deadline = time.monotonic() + 15
        while not (repo / "pid").exists() or not (repo / "pid").read_text():
            assert time.monotonic() < deadline, "the script never started"
            time.sleep(0.05)
        script_pid = int((repo / "pid").read_text())
        command.send_signal(signal.SIGTERM)
        assert command.wait(timeout=15) == 128 + signal.SIGTERM
        with pytest.raises(ProcessLookupError):
            for _ in range(100):  # gone, once the system has reaped it
                os.kill(script_pid, 0)
                time.sleep(0.05)
    finally:
        if command.poll() is None:
            command.kill()


def test_the_default_limit_is_below_the_shell_tool_s(claude, hook_module):
    adhoc = hook_module(claude, "cognee-adhoc.py")
    assert adhoc.DEFAULT_TIMEOUT_SECONDS < 120


def test_a_settings_file_the_plugin_creates_stays_out_of_git(claude, run_hook, repo):
    assert run_hook(claude, "cognee-adhoc.py", "--allow", cwd=repo).returncode == 0
    assert (repo / ".claude" / "settings.local.json").exists()
    assert _git_status(repo) == "", "it holds paths of this machine"


def test_allow_adds_the_two_rules_and_keeps_the_user_s_settings(claude, run_hook, repo, temp_home):
    settings = repo / ".claude" / "settings.local.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"permissions": {"allow": ["Bash(npm test *)"]}, "env": {}}))
    for _ in range(2):
        assert run_hook(claude, "cognee-adhoc.py", "--allow", cwd=repo).returncode == 0
    data = json.loads(settings.read_text(encoding="utf-8"))
    launcher = state_dir(claude, temp_home) / "bin" / "cognee-adhoc"
    assert data["permissions"]["allow"] == [
        "Bash(npm test *)",
        f"Bash({launcher} *)",
        # Forward slashes on every system: that is how a permission rule names a path.
        f"Edit(/{repo.as_posix()}/.cognee/adhoc/**)",
    ]
    assert data["env"] == {}
    # The file was the user's before: whether git lists it stays their decision.
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "settings.local.json" not in exclude


def test_session_start_prepares_the_folder_and_the_command_and_asks_nothing(
    claude, hook_module, monkeypatch, repo, temp_home
):
    # No part of the plugin writes a check script yet, so nothing asks the user for the
    # allow rules: the question comes with the first feature that writes one.
    start = hook_module(claude, "session-start.py")
    monkeypatch.setattr(start, "hook_log", lambda *a, **k: None)
    assert start._prepare_check_scripts({"cwd": str(repo), "source": "startup"}) is None
    launcher = state_dir(claude, temp_home) / "bin" / "cognee-adhoc"
    assert launcher.exists() and "cognee-adhoc.py" in launcher.read_text(encoding="utf-8")
    assert "/.cognee/adhoc/" in (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert not (repo / ".claude").exists()
    source = (claude.scripts_dir / "session-start.py").read_text(encoding="utf-8")
    assert "AskUserQuestion" not in source.split("def _prepare_check_scripts")[1].split("\ndef ")[0]
