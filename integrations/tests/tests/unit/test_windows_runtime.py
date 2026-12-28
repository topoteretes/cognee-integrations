"""Windows local server interpreter selection and safe upgrades (#812)."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest


@pytest.fixture
def ss(suite, hook_module, monkeypatch):
    module = hook_module(suite, "session-start.py")
    monkeypatch.setattr(module._windows_runtime, "WINDOWS", True)
    monkeypatch.setattr(module, "_detect_required_extras", lambda: ["neo4j"])
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    return module


def test_only_fixed_supported_patches(ss):
    win = ss._windows_runtime
    assert win.fixed((3, 14, 11))
    assert win.fixed((3, 14, 12))
    for version in ((), (3, 13, 17), (3, 14, 10), (3, 15, 0)):
        assert not win.fixed(version)


def test_uv_finds_installed_python_without_downloading(ss, monkeypatch, tmp_path):
    win = ss._windows_runtime
    python = tmp_path / "python.exe"
    python.touch()
    calls = []

    def run(cmd, **kwargs):
        assert kwargs["env"]["UV_PYTHON_DOWNLOADS"] == "never"
        assert kwargs["env"]["PYTHON_MANAGER_AUTOMATIC_INSTALL"] == "false"
        calls.append(cmd)
        result = str(python) if cmd[0] == "uv" else "3.14.11"
        return subprocess.CompletedProcess(cmd, 0, result)

    monkeypatch.setattr(subprocess, "run", run)
    assert win.preferred("uv") == str(python)
    assert calls[0] == ["uv", "python", "find", "--system", ">=3.14.11,<3.15"]
    assert calls[1][0] == str(python)


def test_launcher_lists_installed_runtimes_and_checks_patch(ss, monkeypatch):
    win = ss._windows_runtime
    fixed = r"C:\Program Files\Python314\python.exe"
    monkeypatch.setattr(win.shutil, "which", lambda name: "py" if name == "py" else None)
    monkeypatch.setattr(win, "version", lambda p: (3, 14, 11) if str(p) == fixed else (3, 14, 10))

    def listed(cmd):
        assert cmd == ["py", "-0p"]
        return " -V:3.15 * C:\\Python315\\python.exe\n -V:3.14    " + fixed

    monkeypatch.setattr(win, "_output", listed)
    assert win.preferred("") == fixed


def test_explicit_older_selection_is_respected(ss, monkeypatch):
    win = ss._windows_runtime
    monkeypatch.setenv("COGNEE_PLUGIN_PYTHON", "3.12")
    monkeypatch.setattr(win, "_output", lambda cmd: "chosen" if cmd[-1] == "3.12" else "other")
    monkeypatch.setattr(win.shutil, "which", lambda name: None)
    monkeypatch.setattr(win, "version", lambda p: (3, 12, 9) if str(p) == "chosen" else (3, 14, 11))
    assert win.preferred("uv") == ""


@pytest.mark.parametrize("uv", ["uv", ""])
@pytest.mark.parametrize("old", [False, True])
def test_patch_used_for_new_and_existing_servers(ss, monkeypatch, uv, old):
    win = ss._windows_runtime
    original = ss._server_python()
    current = "1.7.0" if old else ""
    if old:
        original.parent.mkdir(parents=True)
        original.write_text("in use")
    target = ss._GLOBAL_STATE_DIR / win.UPGRADE_DIR / "Scripts" / "python.exe" if old else original
    version = current or ss._PINNED_COGNEE_VERSION
    monkeypatch.setattr(ss, "_find_uv", lambda: uv)
    monkeypatch.setattr(win, "preferred", lambda uv: "fixed.exe")
    monkeypatch.setattr(win, "version", lambda p: (3, 14, 11) if p == target else (3, 12, 1))
    cmds = []

    def run(cmd, **kwargs):
        output = ""
        if "venv" in cmd:
            cmds.append(cmd)
            assert str(target.parent.parent) in cmd
            assert "fixed.exe" in cmd
            if uv:
                assert kwargs["env"]["UV_PYTHON_DOWNLOADS"] == "never"
            target.parent.mkdir(parents=True)
            target.touch()
        elif "install" in cmd:
            cmds.append(cmd)
            assert str(target) in cmd
            assert f"cognee[neo4j]=={version}" in cmd
            if old:
                # Nothing may see a half-installed replacement.
                assert ss._server_python() == original
        elif "-I" in cmd:
            assert cmd[0] == str(target)
            assert "neo4j" in cmd
            output = version
        elif "-c" in cmd and "neo4j" not in cmd:
            output = version
        return subprocess.CompletedProcess(cmd, 0, output, "")

    monkeypatch.setattr(subprocess, "run", run)
    assert ss.ensure_cognee_installed()
    assert len(cmds) == 2
    assert ss._server_python() == target
    if old:
        assert original.read_text() == "in use"
    # The next cold boot should reuse the validated environment.
    assert ss.ensure_cognee_installed()
    assert len(cmds) == 2


@pytest.mark.parametrize("failure", ["install", "probe", "missing", "publish"])
def test_upgrade_failure_keeps_original(ss, monkeypatch, failure):
    original = ss._server_python()
    original.parent.mkdir(parents=True)
    original.touch()
    win = ss._windows_runtime
    candidate = ss._GLOBAL_STATE_DIR / win.UPGRADE_DIR / "Scripts" / "python.exe"
    monkeypatch.setattr(ss, "_find_uv", lambda: "uv")
    monkeypatch.setattr(win, "preferred", lambda uv: "" if failure == "missing" else "fixed.exe")
    monkeypatch.setattr(win, "version", lambda p: (3, 14, 11) if p == candidate else (3, 14, 10))
    monkeypatch.setattr(ss, "_venv_cognee_version", lambda: ss._PINNED_COGNEE_VERSION)
    monkeypatch.setattr(ss, "_venv_missing_extras", lambda extras: [])
    ss._write_venv_ready(ss._PINNED_COGNEE_VERSION)
    if failure == "publish":

        def fail_publish(*args):
            raise OSError("could not publish")

        monkeypatch.setattr(ss.os, "replace", fail_publish)

    def run(cmd, **kwargs):
        if "venv" in cmd:
            candidate.parent.mkdir(parents=True)
            candidate.touch()
        if ("install" in cmd and failure == "install") or ("-I" in cmd and failure == "probe"):
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 0, ss._PINNED_COGNEE_VERSION, "")

    monkeypatch.setattr(subprocess, "run", run)
    assert ss.ensure_cognee_installed()
    assert candidate.exists() == (failure != "missing")
    assert ss._server_python() == original
    assert json.loads(ss._VENV_READY_MARKER.read_text())["python"] == str(original)


def test_session_warning_only_for_older_local_windows_runtime(ss, monkeypatch):
    venv = ss._server_python().parent.parent
    venv.mkdir(parents=True)
    cfg = venv / "pyvenv.cfg"
    cfg.write_text("version_info = 3.14.10\n")
    monkeypatch.setattr(ss, "load_config", lambda: {})
    warning = ss._apply_host_python_warning({"systemMessage": "previous"})["systemMessage"]
    assert "previous" in warning and "3.14.11" in warning
    cfg.write_text("version = 3.14.11\n")
    assert ss._apply_host_python_warning({}) == {}
    cfg.write_text("version = 3.12.15\n")
    monkeypatch.setenv("COGNEE_MANAGED_ENDPOINT", "true")
    assert ss._apply_host_python_warning({}) == {}
    monkeypatch.delenv("COGNEE_MANAGED_ENDPOINT")
    monkeypatch.setattr(ss, "load_config", lambda: {"base_url": "https://api.cognee.ai"})
    assert ss._apply_host_python_warning({}) == {}
    monkeypatch.setattr(ss, "load_config", lambda: {})
    monkeypatch.setattr(ss._windows_runtime, "WINDOWS", False)
    assert ss._apply_host_python_warning({}) == {}


def test_healthy_or_busy_servers_are_never_rebuilt(ss, monkeypatch):
    def unexpected():
        pytest.fail("a live process still owns the runtime")

    monkeypatch.setattr(ss, "ensure_cognee_installed", unexpected)
    monkeypatch.setattr(ss, "_health_ok", lambda *a: True)
    ss._ensure_local_server_running({})
    monkeypatch.setattr(ss, "_health_ok", lambda *a: False)
    monkeypatch.setattr(ss, "server_presence", lambda *a, **kw: ("busy", {"pid": 1234}))
    with pytest.raises(ss.ServerPresentError):
        ss._ensure_local_server_running({})


def test_real_interpreter_probe(ss, tmp_path):
    venv = tmp_path / "Local Server"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    assert ss._windows_runtime.version(python) == tuple(sys.version_info[:3])


def test_worker_launches_the_newly_published_runtime(ss, monkeypatch):
    original = ss._server_python()
    new = ss._GLOBAL_STATE_DIR / ss._windows_runtime.UPGRADE_DIR / "Scripts" / "python.exe"
    new.parent.mkdir(parents=True)
    new.touch()
    assert ss._server_python() == original

    def install():
        ss._write_venv_ready(ss._PINNED_COGNEE_VERSION, new)
        return True

    def launch(cmd, **kwargs):
        assert cmd[:3] == [str(new), "-m", "uvicorn"]
        assert kwargs["cwd"] == str(new.parent.parent)
        raise RuntimeError("intercepted server launch")

    monkeypatch.setattr(ss, "_health_ok", lambda *a: False)
    monkeypatch.setattr(ss, "server_presence", lambda *a, **k: (ss.PRESENCE_ABSENT, {}))
    monkeypatch.setattr(ss, "ensure_cognee_installed", install)
    monkeypatch.setattr(ss, "_start_console_capture", lambda *a: None)
    monkeypatch.setattr(subprocess, "Popen", launch)
    with pytest.raises(RuntimeError, match="intercepted server launch"):
        ss._ensure_local_server_running({})


def test_untrusted_marker_cannot_select_a_different_executable(ss, tmp_path):
    original = ss._server_python()
    new = ss._GLOBAL_STATE_DIR / ss._windows_runtime.UPGRADE_DIR / "Scripts" / "python.exe"
    new.parent.mkdir(parents=True)
    new.touch()
    other = tmp_path / "other.exe"
    other.touch()
    ss._VENV_READY_MARKER.write_text(json.dumps({"python": str(other)}))
    assert ss._server_python() == original
    ss._VENV_READY_MARKER.write_text("{")
    assert ss._server_python() == original
