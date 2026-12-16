"""_reexec_into_venv: win32 must go through subprocess.call, POSIX through os.execv.

Windows' C runtime _execv neither quotes argv (a path with a space becomes
several arguments) nor waits for the child, so on win32 the plugin re-execs
with subprocess.call and exits with the child's return code. POSIX keeps
os.execv. Either way, an OSError degrades to hook_log("venv_reexec_failed")
instead of crashing the hook. All four host plugins share this logic in their
_plugin_common, so every case runs across the whole suite.

The module is imported under an isolated HOME with COGNEE_PLUGIN_IN_VENV=1,
which makes the import-time _reexec_into_venv() a no-op; the tests clear the
guard and drive the function directly with a fake venv and stubbed
subprocess.call / os.execv.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from utils.hooklog import hook_events
from utils.isolation import build_env


def _no_execv(*args: object, **kwargs: object) -> None:
    raise AssertionError("os.execv must not be called")


def _no_call(*args: object, **kwargs: object) -> int:
    raise AssertionError("subprocess.call must not be called")


def _setup_reexec(suite, isolated_modules, temp_home: Path, tmp_path: Path, monkeypatch):
    """Load the suite's _plugin_common armed for a re-exec under a spaced HOME.

    Returns (common, vpy, script): the module, the fake venv interpreter, and
    the fake hook script (both under a profile path containing a space).
    """
    common = isolated_modules(suite, "_plugin_common")
    monkeypatch.delenv("COGNEE_PLUGIN_IN_VENV", raising=False)
    monkeypatch.delenv("COGNEE_HOOK_RUNNER", raising=False)

    vpy = tmp_path / "Test User" / ".cognee-plugin" / "venv" / "Scripts" / "python.exe"
    vpy.parent.mkdir(parents=True, exist_ok=True)
    vpy.write_text("# fake venv interpreter\n", encoding="utf-8")
    monkeypatch.setattr(common, "_VENV_DIR", vpy.parent.parent)
    monkeypatch.setattr(common, "_VENV_PYTHON", vpy)

    script = tmp_path / "Test User" / "plugins" / "session-start.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("# fake hook\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(script), "--flag", "arg with spaces"])
    return common, vpy, script


def _expected_argv(vpy: Path, script: Path, runner: Path | None) -> list[str]:
    argv = [str(vpy)]
    if runner is not None:
        argv.append(str(runner))
    return argv + [str(script), "--flag", "arg with spaces"]


def test_reexec_on_win32_uses_subprocess_call_and_exits_with_child_rc(
    suite, isolated_modules, temp_home, tmp_path, monkeypatch
):
    common, vpy, script = _setup_reexec(suite, isolated_modules, temp_home, tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")

    captured = []
    monkeypatch.setattr(subprocess, "call", lambda cmd: captured.append(list(cmd)) or 42)
    monkeypatch.setattr(os, "execv", _no_execv)

    with pytest.raises(SystemExit) as exc_info:
        common._reexec_into_venv()

    assert exc_info.value.code == 42
    assert captured == [_expected_argv(vpy, script, None)]
    assert os.environ.get("COGNEE_PLUGIN_IN_VENV") == "1"


def test_reexec_on_win32_preserves_hook_runner_with_spaces(
    suite, isolated_modules, temp_home, tmp_path, monkeypatch
):
    common, vpy, script = _setup_reexec(suite, isolated_modules, temp_home, tmp_path, monkeypatch)
    runner = tmp_path / "Test User" / "hook_runner.py"
    runner.parent.mkdir(parents=True, exist_ok=True)
    runner.write_text("# fake hook runner\n", encoding="utf-8")
    monkeypatch.setenv("COGNEE_HOOK_RUNNER", str(runner))
    monkeypatch.setattr(sys, "platform", "win32")

    captured = []
    monkeypatch.setattr(subprocess, "call", lambda cmd: captured.append(list(cmd)) or 0)
    monkeypatch.setattr(os, "execv", _no_execv)

    with pytest.raises(SystemExit) as exc_info:
        common._reexec_into_venv()

    assert exc_info.value.code == 0
    # antigravity has no hook-runner concept; the other three re-exec through it.
    expected_runner = None if suite.name == "antigravity" else runner
    assert captured == [_expected_argv(vpy, script, expected_runner)]


def test_reexec_on_win32_logs_oserror_without_exiting(
    suite, isolated_modules, temp_home, tmp_path, monkeypatch
):
    common, vpy, script = _setup_reexec(suite, isolated_modules, temp_home, tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")

    def _deny(*args: object, **kwargs: object) -> int:
        raise OSError("Access is denied")

    monkeypatch.setattr(subprocess, "call", _deny)
    monkeypatch.setattr(os, "execv", _no_execv)

    common._reexec_into_venv()  # must neither raise nor sys.exit

    events = hook_events(suite, temp_home)
    failed = [detail for event, detail in events if event == "venv_reexec_failed"]
    assert failed, events
    assert "Access is denied" in failed[-1]["error"]


def test_reexec_on_posix_uses_os_execv(suite, isolated_modules, temp_home, tmp_path, monkeypatch):
    common, vpy, script = _setup_reexec(suite, isolated_modules, temp_home, tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")

    execv_calls = []
    monkeypatch.setattr(os, "execv", lambda path, argv: execv_calls.append((path, list(argv))))
    monkeypatch.setattr(subprocess, "call", _no_call)

    common._reexec_into_venv()

    # COGNEE_HOOK_RUNNER is unset here, so no suite re-execs through a runner.
    assert execv_calls == [(str(vpy), _expected_argv(vpy, script, None))]


def test_reexec_on_posix_logs_oserror(suite, isolated_modules, temp_home, tmp_path, monkeypatch):
    common, vpy, script = _setup_reexec(suite, isolated_modules, temp_home, tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")

    def _refuse(path: str, argv: list[str]) -> None:
        raise OSError("Permission denied")

    monkeypatch.setattr(os, "execv", _refuse)

    common._reexec_into_venv()  # must not raise

    events = hook_events(suite, temp_home)
    failed = [detail for event, detail in events if event == "venv_reexec_failed"]
    assert failed, events
    assert "Permission denied" in failed[-1]["error"]


def test_real_reexec_keeps_an_argument_whole(suite, temp_home, tmp_path):
    """No stubs: a real process re-execs into a real venv on this platform."""
    venv = temp_home / ".cognee-plugin" / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=300
    )
    script = tmp_path / "show_argv.py"
    script.write_text(
        "import json, sys\n"
        f"sys.path.insert(0, {str(suite.scripts_dir)!r})\n"
        "import _plugin_common\n"
        "print(json.dumps([sys.prefix, sys.argv[1:]]))\n",
        encoding="utf-8",
    )
    env = build_env(suite, temp_home, extra={"COGNEE_PLUGIN_IN_VENV": ""})

    ran = subprocess.run(
        [sys.executable, str(script), "two words --file x"],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )

    assert ran.returncode == 0, ran.stderr
    prefix, argv = json.loads(ran.stdout)
    assert Path(prefix).resolve() == venv.resolve()
    assert argv == ["two words --file x"]
