"""server_presence — the boot-point busy-vs-dead discriminator.

Regression suite for the 2026-08-13 incident: a server busy cognifying missed
one 2s health probe, was declared absent, and the boot point upgraded the venv
and ran migrations under it while it held the graph store's file lock. The
presence check exists so that a missed probe is never treated as absence:
absence must be positively proven (refused port, no live server pid, confirmed
by a delayed re-probe), while any evidence of a live server — a TCP listener,
a non-200 answer, a live spawned pid — vetoes installing or booting.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading

import pytest


@pytest.fixture
def pc(suite, isolated_modules, monkeypatch):
    common = isolated_modules(suite, "_plugin_common")
    monkeypatch.setattr(common, "hook_log", lambda *a, **k: None)
    # Keep the absence-confirming re-probe fast (read per call, not at import).
    monkeypatch.setenv("COGNEE_PRESENCE_REPROBE_DELAY", "0.05")
    return common


@pytest.fixture
def stalled_server_url():
    """A TCP listener that accepts connections but never answers HTTP —
    a saturated/wedged server as the probe sees it."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(5)
    accepted: list[socket.socket] = []

    def _accept_forever():
        while True:
            try:
                conn, _ = server.accept()
                accepted.append(conn)
            except OSError:
                return

    threading.Thread(target=_accept_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.getsockname()[1]}"
    for conn in accepted:
        conn.close()
    server.close()


def _port_of(url: str) -> int:
    return int(url.rsplit(":", 1)[1])


def test_serving_server_is_ready(pc, mock_server):
    verdict, evidence = pc.server_presence(mock_server.url)
    assert verdict == pc.PRESENCE_READY
    assert evidence["http"] == "ready"


def test_stalled_server_is_busy_never_absent(pc, stalled_server_url):
    """The incident case: HTTP probe times out, but the listener proves a
    server exists. Must be BUSY (boot veto), not ABSENT (boot license)."""
    verdict, evidence = pc.server_presence(stalled_server_url, probe_timeout=0.2)
    assert verdict == pc.PRESENCE_BUSY
    assert evidence["http"] == "slow"
    assert evidence["tcp"] == "listening"


def test_erroring_server_is_busy_not_absent(pc, mock_server):
    """A 500 from /health means alive-but-unwell: never a boot license."""
    mock_server.set_health_status(500)
    verdict, evidence = pc.server_presence(mock_server.url)
    assert verdict == pc.PRESENCE_BUSY
    assert evidence["tcp"] == "listening"


def test_refused_port_is_absent_after_confirmation(pc, closed_port_url):
    verdict, evidence = pc.server_presence(closed_port_url, probe_timeout=0.2)
    assert verdict == pc.PRESENCE_ABSENT, evidence
    assert evidence["tcp"] == "refused"
    # Absence was confirmed by the delayed second probe, not assumed from one.
    assert "http_retry" in evidence


def test_quick_form_skips_the_confirming_reprobe(pc, closed_port_url):
    verdict, evidence = pc.server_presence(closed_port_url, probe_timeout=0.2, confirm_absent=False)
    assert verdict == pc.PRESENCE_ABSENT, evidence
    assert "http_retry" not in evidence


def test_remote_host_is_never_absent(pc):
    """No local evidence exists for remote hosts: a non-answering remote is
    UNKNOWN (degrade), never ABSENT (nothing can boot a remote host)."""
    verdict, _ = pc.server_presence("http://cognee-nonexistent.invalid:9", probe_timeout=0.2)
    assert verdict == pc.PRESENCE_UNKNOWN


def test_live_spawned_pid_vetoes_boot_before_port_bind(pc, closed_port_url, monkeypatch):
    """Between uvicorn spawn and port bind, the pidfile is the only evidence."""
    port = _port_of(closed_port_url)
    pc.write_server_pidfile(port, os.getpid())
    monkeypatch.setattr(pc, "_pid_looks_like_server", lambda pid: True)
    verdict, evidence = pc.server_presence(closed_port_url, probe_timeout=0.2, confirm_absent=False)
    assert verdict == pc.PRESENCE_BUSY
    assert evidence["pid"] == os.getpid()


def test_dead_pidfile_cannot_veto_and_is_reaped(pc, closed_port_url):
    dead_pid = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_pid.wait()
    port = _port_of(closed_port_url)
    pc.write_server_pidfile(port, dead_pid.pid)
    verdict, evidence = pc.server_presence(closed_port_url, probe_timeout=0.2, confirm_absent=False)
    assert verdict == pc.PRESENCE_ABSENT, evidence
    assert not pc._server_pidfile(port).exists()


def test_reused_pid_running_something_else_is_ignored(pc, closed_port_url, monkeypatch):
    """OS pid reuse: a live pid whose command line is not the server must not
    veto boots (a stale record vetoing forever would strand the plugin)."""
    port = _port_of(closed_port_url)
    pc.write_server_pidfile(port, os.getpid())
    monkeypatch.setattr(pc, "_pid_looks_like_server", lambda pid: False)
    verdict, evidence = pc.server_presence(closed_port_url, probe_timeout=0.2, confirm_absent=False)
    assert verdict == pc.PRESENCE_ABSENT, evidence
    assert not pc._server_pidfile(port).exists()


@pytest.mark.parametrize(
    "table, is_server",
    [
        ({4120: (1, "python.exe")}, True),
        ({4120: (1, "Python3.12.exe")}, True),
        ({4120: (1, "notepad.exe")}, False),
        ({1: (0, "python.exe")}, False),
        ({}, True),  # the table could not be read: err toward presence
    ],
)
def test_windows_recognises_the_server_without_ps(pc, monkeypatch, table, is_server):
    """Git Bash's ``ps`` has no ``-o``; its empty answer read as "not a server" (#812)."""

    def no_ps(*args, **kwargs):
        raise AssertionError("ps must not run on Windows")

    monkeypatch.setattr(pc._proc, "_IS_WINDOWS", True)
    monkeypatch.setattr(pc._proc, "_process_table_windows", lambda: table)
    monkeypatch.setattr(pc.subprocess, "run", no_ps)
    assert pc._pid_looks_like_server(4120) is is_server


@pytest.mark.skipif(sys.platform != "win32", reason="reads the real Windows process table")
@pytest.mark.parametrize(
    "argv, is_server",
    [([sys.executable, "-c", "input()"], True), (["cmd.exe", "/d", "/k"], False)],
)
def test_windows_reads_the_real_process_table(pc, argv, is_server):
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        assert pc._proc._process_table_windows(), "the table could not be read"
        assert pc._pid_looks_like_server(proc.pid) is is_server
    finally:
        proc.kill()
        proc.wait()


# --- The boot point itself ----------------------------------------------------


@pytest.fixture
def session_start(suite, hook_module, monkeypatch):
    module = hook_module(suite, "session-start.py")
    # The simulated pre-installed Cognee releases below run on a supported Python.
    monkeypatch.setattr(module._windows_runtime, "version", lambda python: (3, 14, 11))
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    monkeypatch.setenv("COGNEE_PRESENCE_REPROBE_DELAY", "0.05")
    return module


def test_boot_point_refuses_install_over_busy_server(
    session_start, stalled_server_url, monkeypatch
):
    """THE regression test: a live-but-unresponsive server at a boot point must
    abort — never upgrade the venv (and so never run migrations) under it."""
    installs: list[int] = []
    monkeypatch.setattr(
        session_start, "ensure_cognee_installed", lambda *a, **k: installs.append(1) or True
    )
    with pytest.raises(RuntimeError, match="present but not serving"):
        session_start._ensure_local_server_running(
            {"base_url": stalled_server_url}, health_timeout=1.0
        )
    assert not installs


def test_boot_point_proceeds_when_positively_absent(session_start, closed_port_url, monkeypatch):
    """A genuinely absent server still licenses the install path (returning
    False there stops the flow before any uvicorn spawn)."""
    installs: list[int] = []
    monkeypatch.setattr(
        session_start, "ensure_cognee_installed", lambda *a, **k: installs.append(1) or False
    )
    with pytest.raises(RuntimeError, match="install/upgrade failed"):
        session_start._ensure_local_server_running(
            {"base_url": closed_port_url}, health_timeout=1.0
        )
    assert installs


def test_spawned_server_does_not_inherit_the_worker_stdio(
    session_start, closed_port_url, monkeypatch
):
    """The server's console output must not land in bootstrap.log — nor vanish.

    The bootstrap worker runs with stdout/stderr redirected to bootstrap.log; a
    server spawned without its own stdio inherits those, and then every line the
    server prints for its whole lifetime accumulates there — the file reached
    gigabytes that way. /dev/null would lose the traceback of a boot that dies
    before cognee opens its own log, so the output goes to the capture pump.
    """
    captured: dict = {}

    class _FakeProc:
        pid = 4242

        def poll(self):
            return None

    # Only the server spawn is faked. Everything else must reach the real Popen:
    # the capture pump, and — on Windows — `netstat -ano`, which server_presence
    # runs through subprocess.run to confirm the port is free. A blanket fake made
    # netstat "fail", the verdict came back UNKNOWN, and the boot point refused
    # to spawn at all (Windows CI only; POSIX confirms absence with a socket).
    real_popen = subprocess.Popen

    def fake_popen(argv, **kwargs):
        if "uvicorn" not in [str(a) for a in argv]:
            return real_popen(argv, **kwargs)
        captured["argv"] = argv
        captured.update(kwargs)
        return _FakeProc()

    monkeypatch.setattr(session_start, "ensure_cognee_installed", lambda *a, **k: True)
    monkeypatch.setattr(session_start.subprocess, "Popen", fake_popen)
    # Healthy as soon as the spawn happened, so the boot point returns.
    monkeypatch.setattr(session_start, "_health_ok", lambda *a, **k: "argv" in captured)
    monkeypatch.setattr(session_start, "write_server_pidfile", lambda *a, **k: None)

    # With the fakes installed the port must still be provably free — this is the
    # check that broke on Windows when the fake swallowed netstat. The quick form
    # (no confirming reprobe) is enough to exercise that path.
    verdict, _ = session_start.server_presence(closed_port_url, confirm_absent=False)
    assert verdict == session_start.PRESENCE_ABSENT
    # The spawn is what this test is about; skip the (slow on Windows) presence
    # dance in front of it now that it has been checked once above.
    monkeypatch.setattr(
        session_start, "server_presence", lambda *a, **k: (session_start.PRESENCE_ABSENT, {})
    )

    session_start._ensure_local_server_running({"base_url": closed_port_url}, health_timeout=2.0)

    assert "uvicorn" in captured["argv"]
    # A request that never ends must not keep a stopping server alive (#812).
    assert captured["argv"][-2:] == ["--timeout-graceful-shutdown", "300"]
    # Not the worker's stdio, not /dev/null either: a pipe into the capture pump,
    # with stderr folded into it, so an early boot failure is kept.
    assert captured["stdin"] is subprocess.DEVNULL
    assert captured["stderr"] is subprocess.STDOUT
    sink = captured["stdout"]
    assert sink is not subprocess.DEVNULL and sink is not None and hasattr(sink, "fileno")


# --- The install step is skipped when the venv is already at the pin --------------


def test_install_is_skipped_when_venv_already_holds_the_pin(session_start, monkeypatch):
    """No pip run, marker refreshed. The unconditional reinstall was a mutation
    window on a venv shared with other plugins — and, with differing pins, the
    mechanism that flipped its version at every cold boot."""
    pin = session_start._PINNED_COGNEE_VERSION
    monkeypatch.setattr(session_start, "_venv_cognee_version", lambda: pin)

    def no_install(*a, **k):
        raise AssertionError(f"install ran although the venv is already at {pin}: {a[0]}")

    monkeypatch.setattr(session_start.subprocess, "run", no_install)
    monkeypatch.setattr(session_start, "_find_uv", no_install)
    assert session_start.ensure_cognee_installed() is True
    marker = json.loads(session_start._VENV_READY_MARKER.read_text(encoding="utf-8"))
    assert marker["cognee_version"] == pin


def test_install_runs_when_venv_holds_another_version(session_start, monkeypatch):
    pin = session_start._PINNED_COGNEE_VERSION
    versions = iter(["1.0.0", pin])  # before the install / after it
    monkeypatch.setattr(session_start, "_venv_cognee_version", lambda: next(versions))
    monkeypatch.setattr(session_start, "_find_uv", lambda: "/fake/uv")
    runs: list[list[str]] = []

    def record(argv, **kwargs):
        runs.append([str(a) for a in argv])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(session_start.subprocess, "run", record)
    assert session_start.ensure_cognee_installed() is True
    assert any(f"cognee=={pin}" in " ".join(argv) for argv in runs), runs


def _newer_than(pin: str) -> str:
    major, minor, *_ = (int(part) for part in pin.split("."))
    return f"{major}.{minor + 1}.0"


def test_install_keeps_a_venv_newer_than_the_pin(session_start, monkeypatch):
    """Another Cognee plugin with a newer pin installed this venv, and its server
    may have migrated the database past what the pin knows. Going back to the
    pin would leave the server unable to start (Alembic: "Can't locate
    revision"), so nothing is installed and the marker records what is there."""
    newer = _newer_than(session_start._PINNED_COGNEE_VERSION)
    monkeypatch.setattr(session_start, "_venv_cognee_version", lambda: newer)

    def no_install(*a, **k):
        raise AssertionError(f"install ran over a newer venv ({newer}): {a[0]}")

    monkeypatch.setattr(session_start.subprocess, "run", no_install)
    monkeypatch.setattr(session_start, "_find_uv", no_install)
    assert session_start.ensure_cognee_installed() is True
    marker = json.loads(session_start._VENV_READY_MARKER.read_text(encoding="utf-8"))
    assert marker["cognee_version"] == newer


def test_missing_extras_on_a_newer_venv_install_at_that_version(session_start, monkeypatch):
    """Drivers missing from a newer venv are added at the venv's own version,
    never by reinstalling the older pin."""
    pin = session_start._PINNED_COGNEE_VERSION
    newer = _newer_than(pin)
    monkeypatch.setattr(session_start, "_venv_cognee_version", lambda: newer)
    monkeypatch.setattr(session_start, "_detect_required_extras", lambda: ["neo4j"])
    monkeypatch.setattr(session_start, "_venv_missing_extras", lambda required: list(required))
    monkeypatch.setattr(session_start, "_find_uv", lambda: "/fake/uv")
    runs: list[str] = []

    def record(argv, **kwargs):
        runs.append(" ".join(str(a) for a in argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(session_start.subprocess, "run", record)
    assert session_start.ensure_cognee_installed() is True
    assert any(f"cognee[neo4j]=={newer}" in argv for argv in runs), runs
    assert not any(f"=={pin}" in argv for argv in runs), runs


@pytest.mark.parametrize(
    ("version", "newer"),
    [("", False), ("not-a-version", False), ("0.9.0", False)],
)
def test_only_a_real_higher_release_counts_as_newer(session_start, version, newer):
    assert session_start._newer_than_pin(version) is newer


def test_a_local_build_of_the_pin_is_not_newer(session_start):
    pin = session_start._PINNED_COGNEE_VERSION
    assert session_start._newer_than_pin(f"{pin}.dev1") is False
    assert session_start._newer_than_pin(f"{pin}+local") is False
    assert session_start._newer_than_pin(_newer_than(pin)) is True


def test_boot_failure_message_carries_the_console_tail(session_start, closed_port_url, monkeypatch):
    """An import error or bad port bind shows up in the RuntimeError, not only
    in a file the user has to know about."""

    class _DeadProc:
        pid = 4243

        def poll(self):
            return 1

    # Only the server spawn is faked. Everything else must reach the real Popen:
    # the capture pump, and — on Windows — `netstat -ano`, which server_presence
    # runs through subprocess.run to confirm the port is free. A blanket fake made
    # netstat "fail", the verdict came back UNKNOWN, and the boot point refused
    # to spawn at all (Windows CI only; POSIX confirms absence with a socket).
    real_popen = subprocess.Popen

    def fake_popen(argv, **kwargs):
        if "uvicorn" not in [str(a) for a in argv]:
            return real_popen(argv, **kwargs)
        sink = kwargs.get("stdout")
        if sink is not None and sink is not subprocess.DEVNULL:
            sink.write(
                b"Traceback (most recent call last):\n  "
                b"ModuleNotFoundError: No module named 'kuzu'\n"
            )
            sink.flush()
        return _DeadProc()

    monkeypatch.setattr(session_start, "ensure_cognee_installed", lambda *a, **k: True)
    monkeypatch.setattr(session_start.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(session_start, "_health_ok", lambda *a, **k: False)
    monkeypatch.setattr(session_start, "write_server_pidfile", lambda *a, **k: None)
    monkeypatch.setattr(session_start, "clear_server_pidfile", lambda *a, **k: None)
    # Presence is covered elsewhere; on Windows the real check costs seconds.
    monkeypatch.setattr(
        session_start, "server_presence", lambda *a, **k: (session_start.PRESENCE_ABSENT, {})
    )

    with pytest.raises(RuntimeError, match="ModuleNotFoundError"):
        # The pump is asynchronous; give it a moment to land the bytes before the
        # tail is read. _console_capture_tail reads the file, so retry briefly.
        original_tail = session_start._console_capture_tail

        def patient_tail(path, max_bytes=2000):
            import time as _t

            for _ in range(50):
                text = original_tail(path, max_bytes)
                if text:
                    return text
                _t.sleep(0.05)
            return original_tail(path, max_bytes)

        monkeypatch.setattr(session_start, "_console_capture_tail", patient_tail)
        session_start._ensure_local_server_running(
            {"base_url": closed_port_url}, health_timeout=2.0
        )


def test_a_server_is_started_once_the_one_shutting_down_is_gone(
    session_start, pc, closed_port_url, monkeypatch
):
    """The worker was refused once, then waited for a server that nobody started.

    Runs the real worker and presence check against a real process that exits.
    """
    old = subprocess.Popen([sys.executable, "-c", "input()  # uvicorn"], stdin=subprocess.PIPE)
    pc.write_server_pidfile(_port_of(closed_port_url), old.pid)
    events = []

    def install():
        assert old.poll() is not None, "installed over a running server"
        events.append("boot")
        return False  # far enough: the server "comes up" without being spawned

    def log(event, *args, **kwargs):
        if event == "boot_refused_server_present":
            events.append("refused")
            old.communicate(b"\n")  # the old server finishes its shutdown

    async def register(*args, **kwargs):
        events.append("registered")
        return "", "", True

    monkeypatch.setattr(session_start, "hook_log", log)
    monkeypatch.setattr(session_start, "_HEALTH_POLL_SECONDS", 0.01)
    monkeypatch.setattr(session_start, "_SERVER_BOOT_DEADLINE_SECONDS", 20.0)
    monkeypatch.setattr(session_start, "_health_ok", lambda *a, **k: "boot" in events)
    monkeypatch.setattr(session_start, "ensure_cognee_installed", install)
    monkeypatch.setattr(session_start, "_run_heavy", register)
    try:
        asyncio.run(session_start._run_bootstrap({"session_id": "s", "base_url": closed_port_url}))
    finally:
        old.kill()
        old.wait()

    assert events == ["refused", "boot", "registered"]


def test_a_boot_that_fails_after_the_wait_is_not_repeated(
    session_start, closed_port_url, monkeypatch
):
    boots = []

    def failing_boot(*args, **kwargs):
        boots.append(1)
        raise RuntimeError("server process exited")

    monkeypatch.setattr(session_start, "_HEALTH_POLL_SECONDS", 0.01)
    monkeypatch.setattr(
        session_start, "server_presence", lambda *a, **k: (session_start.PRESENCE_ABSENT, {})
    )
    monkeypatch.setattr(session_start, "_health_ok", lambda *a, **k: False)
    monkeypatch.setattr(session_start, "_ensure_local_server_running", failing_boot)

    assert session_start._wait_or_boot_once_absent({}, closed_port_url, 0.3) is False
    assert boots == [1]


def test_a_boot_refused_again_after_the_wait_is_tried_again_with_the_full_time(
    session_start, closed_port_url, monkeypatch
):
    timeouts = []

    def boot(config, health_timeout):
        assert session_start._BOOTSTRAP_LOCK.exists(), "started without the single-flight lock"
        timeouts.append(health_timeout)
        if len(timeouts) == 1:
            raise session_start.ServerPresentError("another server appeared")

    monkeypatch.setattr(session_start, "_HEALTH_POLL_SECONDS", 0.01)
    monkeypatch.setattr(
        session_start, "server_presence", lambda *a, **k: (session_start.PRESENCE_ABSENT, {})
    )
    monkeypatch.setattr(session_start, "_health_ok", lambda *a, **k: len(timeouts) == 2)
    monkeypatch.setattr(session_start, "_ensure_local_server_running", boot)

    assert session_start._wait_or_boot_once_absent({}, closed_port_url, 5.0) is True
    assert timeouts == [session_start._SERVER_BOOT_DEADLINE_SECONDS] * 2
