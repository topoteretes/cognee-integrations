"""A server that runs but no longer listens must not block or multiply (#812).

On Windows a failed accept makes asyncio close the listening socket while
uvicorn carries on. Two things then went wrong: the plugin could not read the
process's command line (Git Bash's ``ps`` has no ``-o``), deleted its pidfile
and started another server beside it; and had it read the command line, it
would have refused to boot for as long as the dead server ran. So the boot
point stops a server of its own that is past its startup and has no listener,
and on Windows also the ones earlier sessions lost track of.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest


@pytest.fixture(autouse=True)
def _claude_only(suite):
    if suite.name != "claude-code":
        pytest.skip("The fix is in the Claude Code plugin")


@pytest.fixture
def stop(suite, isolated_modules, monkeypatch):
    module = isolated_modules(suite, "_server_stop")
    monkeypatch.setattr(module._pc, "hook_log", lambda *a, **k: None)
    monkeypatch.setenv("COGNEE_PRESENCE_REPROBE_DELAY", "0.05")
    monkeypatch.setattr(module, "_UNBOUND_SERVER_EXIT_WAIT_SECONDS", 0.2)
    return module


@pytest.fixture
def pc(stop):
    """The ``_plugin_common`` that ``_server_stop`` works with."""
    return stop._pc


@pytest.fixture
def session_start(suite, hook_module, monkeypatch):
    module = hook_module(suite, "session-start.py")
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    monkeypatch.setenv("COGNEE_PRESENCE_REPROBE_DELAY", "0.05")
    return module


def _port_of(url: str) -> int:
    return int(url.rsplit(":", 1)[1])


@pytest.fixture
def fake_server():
    """Starts a process whose command line is the server's but which never
    listens: what a server that lost its socket looks like from outside."""
    started: list[subprocess.Popen] = []

    def start(port: int) -> subprocess.Popen:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import time; time.sleep(120)",
                "-m",
                "uvicorn",
                "cognee.api.client:app",
                "--port",
                str(port),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        # Collect it when it ends, so a stopped one does not linger as a zombie
        # that still answers a liveness probe.
        threading.Thread(target=proc.wait, daemon=True).start()
        started.append(proc)
        return proc

    yield start
    for proc in started:
        if proc.poll() is None:
            proc.kill()


def _write_record(pc, port: int, pid: int, age: float) -> None:
    pc.write_server_pidfile(port, pid)
    path = pc._server_pidfile(port)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["created_at"] = time.time() - age
    path.write_text(json.dumps(record), encoding="utf-8")


def _gone(proc: subprocess.Popen, within: float = 5.0) -> bool:
    deadline = time.monotonic() + within
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    return proc.poll() is not None


# --- Reading the command line on Windows ---------------------------------------


def test_windows_reads_the_command_line_without_ps(pc, monkeypatch):
    """The bug: ``ps -o`` printed nothing in Git Bash and that read as "not a
    server". Windows now asks the process, and never starts ``ps``."""
    monkeypatch.setattr(pc._proc, "_IS_WINDOWS", True)

    def no_ps(*a, **k):
        raise AssertionError("ps must not run on Windows")

    monkeypatch.setattr(pc.subprocess, "run", no_ps)
    lines = {
        1: r'"C:\Users\u\.cognee-plugin\venv\Scripts\python.exe" -m uvicorn '
        "cognee.api.client:app --port 8011",
        2: r"C:\Windows\System32\notepad.exe",
        3: "",
        4: None,  # cannot be read: err toward presence, as before
    }
    monkeypatch.setattr(pc._proc, "command_line_windows", lines.get)
    assert pc._pid_looks_like_server(1) is True
    assert pc._pid_looks_like_server(2) is False
    assert pc._pid_looks_like_server(3) is False
    assert pc._pid_looks_like_server(4) is True


def test_windows_keeps_the_pidfile_of_a_running_server(pc, closed_port_url, monkeypatch):
    """With the command line readable, the pidfile of a live server survives
    and the verdict is BUSY, where it used to be deleted and ABSENT."""
    port = _port_of(closed_port_url)
    pc.write_server_pidfile(port, os.getpid())
    monkeypatch.setattr(pc._proc, "_IS_WINDOWS", True)
    monkeypatch.setattr(pc._proc, "pid_alive", lambda pid: True)
    monkeypatch.setattr(
        pc._proc,
        "command_line_windows",
        lambda pid: f"python.exe -m uvicorn cognee.api.client:app --port {port}",
    )
    verdict, evidence = pc.server_presence(closed_port_url, probe_timeout=0.2, confirm_absent=False)
    assert verdict == pc.PRESENCE_BUSY, evidence
    assert pc._server_pidfile(port).exists()


@pytest.mark.parametrize(
    "command, matches",
    [
        ("/v/bin/python -m uvicorn cognee.api.client:app --port 8011", True),
        (r'"C:\v\Scripts\python.exe" -m uvicorn cognee.api.client:app --port 8011', True),
        ("python -m uvicorn cognee.api.client:app --port=8011", True),
        ("python -m uvicorn cognee.api.client:app --port 80110", False),
        ("python -m uvicorn cognee.api.client:app --port 8012", False),
        ("python -m uvicorn other.app:app --port 8011", False),
        ("python /home/u/.cognee-plugin/claude-code/idle-watcher.py --port 8011", False),
        ("", False),
    ],
)
def test_only_the_server_command_for_the_port_may_be_stopped(pc, stop, command, matches):
    assert stop._is_server_command(command, 8011) is matches


# --- Stopping a server that lost its port ---------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX ps and signals")
def test_old_server_without_a_listener_is_stopped(pc, stop, closed_port_url, fake_server):
    port = _port_of(closed_port_url)
    proc = fake_server(port)
    _write_record(pc, port, proc.pid, age=3600)
    outcome = stop.stop_unbound_server(closed_port_url)
    assert outcome["stopped"] is True and outcome["how"] == "terminated", outcome
    assert _gone(proc)
    assert not pc._server_pidfile(port).exists()
    verdict, evidence = pc.server_presence(closed_port_url, probe_timeout=0.2, confirm_absent=False)
    assert verdict == pc.PRESENCE_ABSENT, evidence


@pytest.mark.skipif(os.name == "nt", reason="POSIX ps and signals")
def test_starting_server_is_left_alone(pc, stop, closed_port_url, fake_server):
    """Between spawn and bind (migrations can take minutes) a server has no
    listener either. Its pidfile is young, and it must keep running."""
    port = _port_of(closed_port_url)
    proc = fake_server(port)
    _write_record(pc, port, proc.pid, age=30)
    outcome = stop.stop_unbound_server(closed_port_url)
    assert outcome["stopped"] is False and outcome["reason"] == "starting", outcome
    assert proc.poll() is None
    assert pc._server_pidfile(port).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX ps and signals")
def test_boot_deadline_setting_moves_the_startup_time(
    pc, stop, closed_port_url, fake_server, monkeypatch
):
    port = _port_of(closed_port_url)
    proc = fake_server(port)
    _write_record(pc, port, proc.pid, age=30)
    monkeypatch.setenv("COGNEE_SERVER_BOOT_DEADLINE", "10")
    assert stop.stop_unbound_server(closed_port_url)["stopped"] is True
    assert _gone(proc)


def test_server_that_listens_is_never_stopped(pc, stop, fake_server):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        proc = fake_server(port)
        _write_record(pc, port, proc.pid, age=3600)
        outcome = stop.stop_unbound_server(f"http://127.0.0.1:{port}")
    assert outcome["stopped"] is False and outcome["reason"] == "port_not_free", outcome
    assert proc.poll() is None


def test_old_record_of_another_process_is_dropped_not_stopped(
    pc, stop, closed_port_url, monkeypatch
):
    """A reused pid: the record goes, the process that now has the pid stays."""
    port = _port_of(closed_port_url)
    _write_record(pc, port, os.getpid(), age=3600)
    stopped: list[int] = []
    monkeypatch.setattr(pc._proc, "terminate_tree", lambda pid, **k: stopped.append(pid) or True)
    monkeypatch.setattr(stop, "_process_command_line", lambda pid: "python -m pytest")
    outcome = stop.stop_unbound_server(closed_port_url)
    assert outcome["stopped"] is True and outcome["how"] == "stale_record", outcome
    assert not stopped
    assert not pc._server_pidfile(port).exists()


def test_process_with_unreadable_command_line_is_left_alone(pc, stop, closed_port_url, monkeypatch):
    port = _port_of(closed_port_url)
    _write_record(pc, port, os.getpid(), age=3600)
    stopped: list[int] = []
    monkeypatch.setattr(pc._proc, "terminate_tree", lambda pid, **k: stopped.append(pid) or True)
    monkeypatch.setattr(stop, "_process_command_line", lambda pid: None)
    outcome = stop.stop_unbound_server(closed_port_url)
    assert outcome["stopped"] is False and outcome["reason"] == "command_unreadable", outcome
    assert not stopped
    assert pc._server_pidfile(port).exists()


def test_server_that_exits_by_itself_is_not_stopped(pc, stop, closed_port_url, monkeypatch):
    """A server whose agents all left closes its port a moment before it
    exits. The wait lets it finish, and nothing is signalled."""
    port = _port_of(closed_port_url)
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    _write_record(pc, port, os.getpid(), age=3600)
    alive = iter([True, False])
    monkeypatch.setattr(pc._proc, "pid_alive", lambda pid: next(alive, False))
    stopped: list[int] = []
    monkeypatch.setattr(pc._proc, "terminate_tree", lambda pid, **k: stopped.append(pid) or True)
    outcome = stop.stop_unbound_server(closed_port_url)
    assert outcome["stopped"] is True and outcome["how"] == "exited", outcome
    assert not stopped


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_terminate_tree_stops_the_children_too(pc, tmp_path):
    """The server starts workers, and on Windows the venv's python.exe is
    itself only a launcher for the real one."""
    child_pid_file = tmp_path / "child.pid"
    parent = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess, sys, time, pathlib\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            f"pathlib.Path({str(child_pid_file)!r}).write_text(str(c.pid))\n"
            "time.sleep(120)\n",
        ],
        start_new_session=True,
    )
    threading.Thread(target=parent.wait, daemon=True).start()
    deadline = time.monotonic() + 10
    while not child_pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    child_pid = int(child_pid_file.read_text())
    assert pc._proc.terminate_tree(parent.pid) is True
    deadline = time.monotonic() + 5
    while pc._proc.pid_alive(child_pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not pc._proc.pid_alive(child_pid)


# --- The boot point --------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX ps and signals")
def test_boot_point_stops_a_dead_server_and_goes_on(
    session_start, closed_port_url, fake_server, monkeypatch
):
    """The outage a ps-only fix would cause: the dead server's pidfile is
    honoured, and the boot point refuses to start anything, forever."""
    import _plugin_common as common
    import _server_stop

    monkeypatch.setattr(common, "hook_log", lambda *a, **k: None)
    monkeypatch.setattr(_server_stop, "_UNBOUND_SERVER_EXIT_WAIT_SECONDS", 0.2)
    port = _port_of(closed_port_url)
    proc = fake_server(port)
    _write_record(common, port, proc.pid, age=3600)
    installs: list[int] = []
    monkeypatch.setattr(
        session_start, "ensure_cognee_installed", lambda *a, **k: installs.append(1) or False
    )
    with pytest.raises(RuntimeError, match="install/upgrade failed"):
        session_start._ensure_local_server_running(
            {"base_url": closed_port_url}, health_timeout=1.0
        )
    assert installs
    assert _gone(proc)


@pytest.mark.skipif(os.name == "nt", reason="POSIX ps and signals")
def test_boot_point_still_refuses_to_boot_over_a_starting_server(
    session_start, closed_port_url, fake_server, monkeypatch
):
    import _plugin_common as common

    monkeypatch.setattr(common, "hook_log", lambda *a, **k: None)
    port = _port_of(closed_port_url)
    proc = fake_server(port)
    _write_record(common, port, proc.pid, age=30)
    installs: list[int] = []
    monkeypatch.setattr(
        session_start, "ensure_cognee_installed", lambda *a, **k: installs.append(1) or True
    )
    with pytest.raises(RuntimeError, match="present but not serving"):
        session_start._ensure_local_server_running(
            {"base_url": closed_port_url}, health_timeout=1.0
        )
    assert not installs
    assert proc.poll() is None


# --- Servers earlier sessions lost track of (Windows) ----------------------------


def test_orphan_servers_of_this_port_and_venv_are_stopped(pc, stop, monkeypatch):
    venv = str(pc._VENV_DIR).replace("/", "\\")
    server = "-m uvicorn cognee.api.client:app --port"
    table = {
        os.getpid(): rf'"{venv}\Scripts\python.exe" {server} 8011',  # never itself
        101: rf'"{venv}\Scripts\python.exe" {server} 8011',
        102: rf'"{venv.upper()}\Scripts\python.exe" {server} 8011',  # Windows paths ignore case
        103: rf'"{venv}\Scripts\python.exe" {server} 8012',  # another port
        104: rf'"C:\other\venv\Scripts\python.exe" {server} 8011',  # not the plugin's
        105: rf'"{venv}\Scripts\python.exe" C:\p\scripts\idle-watcher.py',  # not a server
    }
    stopped: list[int] = []
    monkeypatch.setattr(pc._proc, "_IS_WINDOWS", True)
    monkeypatch.setattr(pc._proc, "python_command_lines_windows", lambda: table)
    monkeypatch.setattr(pc._proc, "command_line_windows", table.get)
    monkeypatch.setattr(pc._proc, "pid_alive", lambda pid: True)
    monkeypatch.setattr(pc._proc, "terminate_tree", lambda pid, **k: stopped.append(pid) or True)
    assert stop.stop_orphan_servers(8011) == [101, 102]
    assert stopped == [101, 102]


def test_orphan_sweep_keeps_the_server_the_pidfile_names(pc, stop, monkeypatch):
    venv = str(pc._VENV_DIR).replace("/", "\\")
    command = rf'"{venv}\Scripts\python.exe" -m uvicorn cognee.api.client:app --port 8011'
    table = {201: command, 202: command}
    pc.write_server_pidfile(8011, 201)
    stopped: list[int] = []
    monkeypatch.setattr(pc._proc, "_IS_WINDOWS", True)
    monkeypatch.setattr(pc._proc, "python_command_lines_windows", lambda: table)
    monkeypatch.setattr(pc._proc, "command_line_windows", table.get)
    monkeypatch.setattr(pc._proc, "pid_alive", lambda pid: True)
    monkeypatch.setattr(pc._proc, "terminate_tree", lambda pid, **k: stopped.append(pid) or True)
    assert stop.stop_orphan_servers(8011) == [202]


def test_orphan_sweep_does_nothing_outside_windows(pc, stop, monkeypatch):
    monkeypatch.setattr(pc._proc, "_IS_WINDOWS", False)

    def never(*a, **k):
        raise AssertionError("must not look at processes")

    monkeypatch.setattr(pc._proc, "python_command_lines_windows", never)
    assert stop.stop_orphan_servers(8011) == []
