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
    assert win.find_installed("uv") == str(python)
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
    assert win.find_installed("") == fixed


def test_explicit_older_selection_does_not_select_another_interpreter(ss, monkeypatch):
    win = ss._windows_runtime
    monkeypatch.setenv("COGNEE_PLUGIN_PYTHON", "3.12")
    monkeypatch.setattr(win, "_output", lambda cmd: "chosen" if cmd[-1] == "3.12" else "other")
    monkeypatch.setattr(win.shutil, "which", lambda name: None)
    monkeypatch.setattr(win, "version", lambda p: (3, 12, 9) if str(p) == "chosen" else (3, 14, 11))
    assert win.find_installed("uv") == ""


@pytest.mark.parametrize("uv", ["uv", ""])
@pytest.mark.parametrize("version", [(3, 12, 10), (3, 14, 10), (3, 15, 0), ()])
def test_first_install_requires_a_patched_interpreter(ss, monkeypatch, capsys, uv, version):
    win = ss._windows_runtime
    monkeypatch.setattr(ss, "_find_uv", lambda: uv)
    monkeypatch.setattr(win, "_output", lambda cmd: "")
    monkeypatch.setattr(win.shutil, "which", lambda name: None)
    monkeypatch.setattr(win, "version", lambda p: version)
    monkeypatch.setattr(ss, "_find_host_python", lambda: pytest.fail("generic fallback"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected install"))
    assert not ss.ensure_cognee_installed()
    assert not ss._VENV_READY_MARKER.exists()
    assert not ss._server_python().exists()
    refusal = json.loads(ss._HOST_PYTHON_MARKER.read_text())
    assert refusal["required"] == "3.14.11"
    assert "uv python install 3.14.11" in capsys.readouterr().err
    assert refusal["message"] in ss._apply_host_python_warning({})["systemMessage"]
    monkeypatch.setattr(ss, "load_config", lambda: {"base_url": "https://api.cognee.ai"})
    assert ss._apply_host_python_warning({}) == {}
    monkeypatch.setattr(ss, "load_config", lambda: {"managed_endpoint": True})
    assert ss._apply_host_python_warning({}) == {}


def test_override_cannot_bypass_requirement_even_with_an_empty_venv(ss, monkeypatch):
    win = ss._windows_runtime
    original = ss._server_python()
    original.parent.mkdir(parents=True)
    original.touch()
    monkeypatch.setenv("COGNEE_PLUGIN_PYTHON", "3.12")
    monkeypatch.setattr(ss, "_find_uv", lambda: "uv")
    monkeypatch.setattr(win, "_output", lambda cmd: str(original))
    monkeypatch.setattr(win.shutil, "which", lambda name: None)
    monkeypatch.setattr(win, "version", lambda p: (3, 12, 10) if p == original else (3, 14, 11))
    monkeypatch.setattr(ss, "_venv_cognee_version", lambda: "")
    monkeypatch.setattr(ss, "_venv_missing_extras", lambda extras: extras)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected install"))
    assert not ss.ensure_cognee_installed()
    assert "COGNEE_PLUGIN_PYTHON" in ss._apply_host_python_warning({})["systemMessage"]


@pytest.mark.parametrize("uv", ["uv", ""])
def test_check_actual_venv_before_installing_cognee(ss, monkeypatch, uv):
    win = ss._windows_runtime
    python = ss._server_python()
    monkeypatch.setattr(ss, "_find_uv", lambda: uv)
    monkeypatch.setattr(win, "find_installed", lambda uv: "fixed.exe")
    monkeypatch.setattr(win, "version", lambda p: (3, 14, 10) if python.exists() else ())

    def wrong_venv(cmd, **kw):
        if "venv" not in cmd:
            pytest.fail("Cognee cannot be installed on an unpatched runtime")
        python.parent.mkdir(parents=True)
        python.touch()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", wrong_venv)
    assert not ss.ensure_cognee_installed()
    assert python.exists()
    assert not ss._VENV_READY_MARKER.exists()


def test_new_windows_setup_in_doctor(suite, isolated_modules, monkeypatch):
    doctor = isolated_modules(suite, "doctor")
    import _windows_runtime as win

    monkeypatch.setattr(win, "WINDOWS", True)
    monkeypatch.setattr(win, "find_installed", lambda uv: "")
    msg = doctor._resolve_runtime_python()
    assert msg.startswith("MISSING") and "3.14.11" in msg
    monkeypatch.setattr(win, "find_installed", lambda uv: "fixed.exe")
    monkeypatch.setattr(win, "version", lambda p: (3, 14, 12))
    assert doctor._resolve_runtime_python().startswith("3.14.12")
    monkeypatch.setenv("COGNEE_MANAGED_ENDPOINT", "true")
    assert "Not needed" in doctor._resolve_runtime_python()


def test_status_line_shows_the_recorded_windows_minimum(statusline):
    marker = statusline._HOST_PYTHON_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"required": "3.14.11"}))
    assert "cognee_needs_python_3_14_11" in statusline._status_prefix("sess-1")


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
    monkeypatch.setattr(win, "find_installed", lambda uv: "fixed.exe")
    monkeypatch.setattr(
        win, "version", lambda p: (3, 14, 11) if p == target and p.exists() else (3, 12, 1)
    )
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

    if not old:
        ss._refuse_fallback_venv()
        assert ss._HOST_PYTHON_MARKER.exists()
    monkeypatch.setattr(subprocess, "run", run)
    assert ss.ensure_cognee_installed()
    assert not ss._HOST_PYTHON_MARKER.exists()
    assert len(cmds) == 2
    assert ss._server_python() == target
    if old:
        assert original.read_text() == "in use"
    # The next cold boot should reuse the validated environment.
    assert ss.ensure_cognee_installed()
    assert len(cmds) == 2


@pytest.mark.parametrize("failure", ["install", "probe", "missing", "publish"])
def test_upgrade_failure_preserves_original_but_blocks_launch(ss, monkeypatch, failure):
    original = ss._server_python()
    original.parent.mkdir(parents=True)
    original.touch()
    win = ss._windows_runtime
    candidate = ss._GLOBAL_STATE_DIR / win.UPGRADE_DIR / "Scripts" / "python.exe"
    monkeypatch.setattr(ss, "_find_uv", lambda: "uv")
    monkeypatch.setattr(
        win, "find_installed", lambda uv: "" if failure == "missing" else "fixed.exe"
    )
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
    monkeypatch.setattr(ss, "_health_ok", lambda *a: False)
    monkeypatch.setattr(ss, "server_presence", lambda *a, **k: (ss.PRESENCE_ABSENT, {}))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("unpatched server launch"))
    with pytest.raises(RuntimeError, match="runtime unavailable"):
        ss._ensure_local_server_running({})
    if failure == "missing":
        assert "3.14.11" in ss._apply_host_python_warning({})["systemMessage"]
    assert candidate.exists() == (failure != "missing")
    assert ss._server_python() == original
    assert json.loads(ss._VENV_READY_MARKER.read_text())["python"] == str(original)


def test_existing_newer_cognee_cannot_bypass_requirement(ss, monkeypatch):
    python = ss._server_python()
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.setattr(ss, "_venv_cognee_version", lambda: "1.7.0")
    monkeypatch.setattr(ss, "_venv_missing_extras", lambda extras: [])
    monkeypatch.setattr(ss._windows_runtime, "version", lambda p: (3, 14, 10))
    monkeypatch.setattr(ss._windows_runtime, "find_installed", lambda uv: "")
    assert not ss.ensure_cognee_installed()
    message = ss._apply_host_python_warning({"systemMessage": "previous"})["systemMessage"]
    assert "previous" in message and "3.14.11" in message


def test_managed_endpoint_never_checks_the_local_interpreter(ss, monkeypatch):
    monkeypatch.setattr(ss, "_health_ok", lambda *a: False)
    monkeypatch.setattr(ss, "server_presence", lambda *a, **k: (ss.PRESENCE_ABSENT, {}))
    monkeypatch.setattr(ss, "ensure_cognee_installed", lambda: pytest.fail("local installer"))
    with pytest.raises(RuntimeError, match="unreachable"):
        ss._ensure_local_server_running({"managed_endpoint": True})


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
    monkeypatch.setattr(
        ss._windows_runtime, "version", lambda p: (3, 14, 11) if p == new else (3, 12, 10)
    )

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


def test_old_plugin_cannot_switch_back_while_waiting_for_boot_lock(ss, monkeypatch):
    original = ss._server_python()
    original.parent.mkdir(parents=True)
    original.touch()
    win = ss._windows_runtime
    patched = ss._GLOBAL_STATE_DIR / win.UPGRADE_DIR / "Scripts" / "python.exe"
    patched.parent.mkdir(parents=True)
    patched.touch()
    ss._write_venv_ready(ss._PINNED_COGNEE_VERSION, patched)
    assert ss._server_python() == patched

    def presence(*args, **kwargs):
        if ss._SERVER_BOOT_LOCK.exists():
            ss._write_venv_ready(ss._PINNED_COGNEE_VERSION, original)
        return ss.PRESENCE_ABSENT, {}

    monkeypatch.setattr(ss, "_health_ok", lambda *a: False)
    monkeypatch.setattr(ss, "server_presence", presence)
    monkeypatch.setattr(ss, "ensure_cognee_installed", lambda: True)
    monkeypatch.setattr(win, "version", lambda p: (3, 14, 11) if p == patched else (3, 12, 10))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("unpatched server launch"))
    with pytest.raises(RuntimeError, match="changed during startup"):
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
