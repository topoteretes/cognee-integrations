"""Windows local server startup, upgrades and Python requirements (#812)."""

from __future__ import annotations

import asyncio  # noqa: F401 - load the real event loop before simulating Windows
import json
import subprocess
import sys
from types import ModuleType

import pytest


@pytest.fixture
def ss(suite, hook_module, monkeypatch):
    # Exercise the real import-time paths on every runner without changing
    # sys.platform for Python's SSL, asyncio or filesystem implementations.
    with monkeypatch.context() as patch:
        win = ModuleType("sys")
        vars(win).update(vars(sys))
        win.platform = "win32"
        patch.setitem(sys.modules, "sys", win)
        module = hook_module(suite, "session-start.py")
        __import__("cognee_statusline_render")  # Claude loads this lazily.
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    return module


def test_python_requirement_and_real_probe(ss, monkeypatch):
    assert ss._VENV_DIR == ss._GLOBAL_STATE_DIR / "venv-win314"
    assert ss._PINNED_PYTHON == ">=3.14.11,<3.15"
    assert ss._host_python_version(sys.executable) == tuple(sys.version_info[:3])
    monkeypatch.setattr(ss.sys, "version_info", (3, 12, 10, "final", 0))
    monkeypatch.setattr(ss.shutil, "which", lambda name: "python.exe")
    for version in ((), (3, 12, 10), (3, 13, 17), (3, 14, 10), (3, 15, 0)):
        monkeypatch.setattr(ss, "_host_python_version", lambda p: version)
        assert not ss._find_host_python()
    for version in ((3, 14, 11), (3, 14, 12)):
        monkeypatch.setattr(ss, "_host_python_version", lambda p: version)
        assert ss._find_host_python() == "python.exe"


def test_py_launcher_finds_a_python_left_off_path(ss, monkeypatch):
    monkeypatch.setattr(ss.sys, "version_info", (3, 12, 10, "final", 0))
    on_path = {"python": "python312.exe", "py": "py.exe"}
    monkeypatch.setattr(ss.shutil, "which", on_path.get)
    launched = {"py.exe": r"C:\Python314\python.exe"}
    monkeypatch.setattr(ss, "_py_launcher_python", lambda launcher: launched.get(launcher, ""))
    versions = {"python312.exe": (3, 12, 10), r"C:\Python314\python.exe": (3, 14, 11)}
    monkeypatch.setattr(ss, "_host_python_version", lambda path: versions.get(path, ()))
    assert ss._find_host_python() == r"C:\Python314\python.exe"
    versions[r"C:\Python314\python.exe"] = (3, 14, 10)
    assert not ss._find_host_python()
    del on_path["py"]
    versions[r"C:\Python314\python.exe"] = (3, 14, 11)
    assert not ss._find_host_python()


@pytest.mark.parametrize("uv", ["uv", ""])
@pytest.mark.parametrize("legacy", ["", "1.6.18", "1.7.0"])
def test_create_once_and_preserve_newer_release(ss, monkeypatch, legacy, uv):
    old = ss._GLOBAL_STATE_DIR / "venv" / "Lib" / "site-packages"
    metadata = old / f"cognee-{legacy}.dist-info" / "METADATA"
    if legacy:
        metadata.parent.mkdir(parents=True)
        metadata.write_text(f"Name: cognee\nVersion: {legacy}\n")
    expected = "1.7.0" if legacy == "1.7.0" else ss._PINNED_COGNEE_VERSION
    monkeypatch.setattr(ss, "_find_uv", lambda: uv)
    monkeypatch.setattr(ss, "_find_host_python", lambda: "python314.exe")
    monkeypatch.setattr(ss, "_detect_required_extras", lambda: ["neo4j"])
    monkeypatch.delenv("UV_PYTHON_INSTALL_DIR", raising=False)
    calls = []

    def run(cmd, **kwargs):
        out = ""
        if "venv" in cmd:
            calls.append("create")
            if uv:
                assert cmd == [uv, "venv", str(ss._VENV_DIR), "--python", ">=3.14.11,<3.15"]
                assert kwargs["env"]["UV_PYTHON_DOWNLOADS"] == "never"
                assert "UV_PYTHON_INSTALL_DIR" not in kwargs["env"]
            else:
                assert cmd == ["python314.exe", "-m", "venv", str(ss._VENV_DIR)]
            ss._VENV_PYTHON.parent.mkdir(parents=True)
            ss._VENV_PYTHON.touch()
        elif "install" in cmd:
            calls.append("install")
            assert str(ss._VENV_PYTHON) in cmd
            assert f"cognee[neo4j]=={expected}" in cmd
        elif "-c" in cmd and "neo4j" not in cmd:
            out = expected
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(subprocess, "run", run)
    assert ss.ensure_cognee_installed()
    # Older releases may write their own readiness marker. It cannot select a server.
    ss._VENV_READY_MARKER.write_text(json.dumps({"python": "old.exe"}))
    assert ss.ensure_cognee_installed()
    assert calls == ["create", "install"]
    assert json.loads(ss._VENV_READY_MARKER.read_text())["python"] == str(ss._VENV_PYTHON)
    if legacy:
        assert metadata.read_text() == f"Name: cognee\nVersion: {legacy}\n"


def test_missing_python_blocks_new_and_existing_users(ss, monkeypatch):
    old = ss._GLOBAL_STATE_DIR / "venv" / "Scripts" / "python.exe"
    monkeypatch.setattr(ss, "_find_uv", lambda: "")
    monkeypatch.setattr(ss, "_find_host_python", lambda: "")
    monkeypatch.setattr(ss, "load_config", lambda: {})
    for existing in (False, True):
        if existing:
            old.parent.mkdir(parents=True)
            old.write_text("in use")
        assert not ss.ensure_cognee_installed()
        message = ss._apply_host_python_warning({})["systemMessage"]
        assert "https://www.python.org/downloads/release/python-31411/" in message
        assert "Add python.exe to PATH" in message
        assert "Install Now" in message and "Upgrade Now" in message
        assert "uv python" not in message
        assert not ss._VENV_PYTHON.exists()
    assert old.read_text() == "in use"
    monkeypatch.setattr(ss, "load_config", lambda: {"base_url": "https://api.cognee.ai"})
    assert ss._apply_host_python_warning({}) == {}
    monkeypatch.setattr(ss, "load_config", lambda: {"managed_endpoint": True})
    assert ss._apply_host_python_warning({}) == {}


@pytest.mark.parametrize("version", [(3, 14, 10), (3, 14, 11)])
def test_launch_checks_the_actual_venv(ss, monkeypatch, version):
    ss._VENV_PYTHON.parent.mkdir(parents=True)
    ss._VENV_PYTHON.touch()
    monkeypatch.setattr(ss, "_health_ok", lambda *a: False)
    monkeypatch.setattr(ss, "server_presence", lambda *a, **k: (ss.PRESENCE_ABSENT, {}))
    monkeypatch.setattr(ss, "ensure_cognee_installed", lambda: True)
    monkeypatch.setattr(ss, "_host_python_version", lambda p: version)
    monkeypatch.setattr(ss, "_start_console_capture", lambda *a: None)

    def launch(cmd, **kwargs):
        assert cmd[:3] == [str(ss._VENV_PYTHON), "-m", "uvicorn"]
        assert kwargs["cwd"] == str(ss._VENV_DIR)
        raise RuntimeError("intercepted server launch")

    monkeypatch.setattr(subprocess, "Popen", launch)
    reason = "intercepted server launch" if version[-1] == 11 else "Unsupported Python"
    with pytest.raises(RuntimeError, match=reason):
        ss._ensure_local_server_running({})


def test_no_install_over_a_live_or_managed_server(ss, monkeypatch):
    monkeypatch.setattr(ss, "ensure_cognee_installed", lambda: pytest.fail("unexpected install"))
    monkeypatch.setattr(ss, "_health_ok", lambda *a: True)
    ss._ensure_local_server_running({})
    monkeypatch.setattr(ss, "_health_ok", lambda *a: False)
    monkeypatch.setattr(ss, "server_presence", lambda *a, **k: ("busy", {"pid": 1234}))
    with pytest.raises(ss.ServerPresentError):
        ss._ensure_local_server_running({})
    monkeypatch.setattr(ss, "server_presence", lambda *a, **k: (ss.PRESENCE_ABSENT, {}))
    with pytest.raises(RuntimeError, match="unreachable"):
        ss._ensure_local_server_running({"managed_endpoint": True})


def test_failed_upgrade_cannot_start_below_previous_database_version(ss, monkeypatch):
    legacy = ss._GLOBAL_STATE_DIR / "venv/Lib/site-packages/cognee-1.7.0.dist-info"
    legacy.mkdir(parents=True)
    (legacy / "METADATA").write_text("Name: cognee\nVersion: 1.7.0\n")
    ss._VENV_PYTHON.parent.mkdir(parents=True)
    ss._VENV_PYTHON.touch()
    monkeypatch.setattr(ss, "_venv_cognee_version", lambda: ss._PINNED_COGNEE_VERSION)
    monkeypatch.setattr(ss, "_find_uv", lambda: "uv")
    attempts = []

    def offline(cmd, **kwargs):
        attempts.append(cmd)
        raise OSError("offline")

    monkeypatch.setattr(subprocess, "run", offline)
    assert not ss.ensure_cognee_installed()
    assert any("cognee==1.7.0" in cmd for cmd in attempts)
    assert not ss._VENV_READY_MARKER.exists()


def test_doctor_and_status_report_the_windows_requirement(ss, monkeypatch):
    import cognee_statusline_render as status
    import doctor

    monkeypatch.setattr(doctor, "_resolve_mode", lambda: "Local")
    ss._refuse_fallback_venv()
    assert "cognee_needs_python_3_14_11" in status._status_prefix("session")
    assert "python.org/downloads/release/python-31411/" in doctor._resolve_runtime_python()
    monkeypatch.setattr(doctor, "_resolve_mode", lambda: "Cloud")
    assert "Not needed" in doctor._resolve_runtime_python()
