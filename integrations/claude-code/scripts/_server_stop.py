"""Stopping a local server that runs but can no longer be reached (#812).

On Windows a failed accept makes asyncio close the listening socket, and uvicorn
carries on without it: the process stays, holds the graph store and never
answers again. The boot point (session-start.py) rightly refuses to start a
server next to a live one, so it stops such a process first, and on Windows
also the ones that earlier sessions lost track of.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.parse
from typing import Optional

import _plugin_common as _pc
import _proc


def _process_command_line(pid: int) -> Optional[str]:
    """The command line of ``pid``, or None when it cannot be read."""
    if _proc._IS_WINDOWS:
        return _proc.command_line_windows(pid)
    try:
        out = subprocess.run(
            ["ps", "-p", str(int(pid)), "-o", "command="],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return None
    command = (out.stdout or "").strip()
    return command if out.returncode == 0 and command else None


def _is_server_command(command: str, port: int) -> bool:
    """Whether ``command`` is the uvicorn server the plugin starts on ``port``
    (the ``Popen`` in session-start.py). Stricter than
    ``_plugin_common._pid_looks_like_server``: this one decides what may be stopped."""
    command = (command or "").lower()
    return (
        "uvicorn" in command
        and "cognee.api.client:app" in command
        and re.search(rf"--port[=\s]+[\"']?{int(port)}(?!\d)", command) is not None
    )


# How long a stopping server gets to exit by itself before it is stopped.
_UNBOUND_SERVER_EXIT_WAIT_SECONDS = 10.0


def _unbound_server_grace() -> float:
    """Seconds after its start during which a server without a listener is
    still taken to be starting: the longest a boot is waited for
    (``COGNEE_SERVER_BOOT_DEADLINE`` in session-start.py). Read per call."""
    try:
        return float(os.environ.get("COGNEE_SERVER_BOOT_DEADLINE", "") or 600.0)
    except ValueError:
        return 600.0


def stop_unbound_server(service_url: str = "") -> dict:
    """Stop the plugin's server when it runs but no longer listens on its port.

    On Windows a failed accept makes asyncio close the listening socket, and
    uvicorn carries on without it: the process stays, holds the graph store and
    can never be reached again (#812). The boot point rightly refuses to start
    a server next to a live one, so such a process is stopped first.

    It is stopped only when the port is positively free, its pidfile is older
    than any startup, it did not exit by itself within a short wait (a server
    all of whose agents left closes its port a moment before it exits), and its
    command line is the server's. A pidfile whose process turns out to be
    something else is removed and the process left alone.

    Returns ``{"stopped": bool, "how" | "reason": str, ...}`` for hook_log;
    ``stopped`` means the pidfile no longer stands in the way of a boot.
    """
    base = _pc._normalize_service_url(service_url or _pc._local_api_url())
    if base and "://" not in base:
        base = f"http://{base}"
    try:
        parsed = urllib.parse.urlsplit(base)
        host = parsed.hostname or "localhost"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return {"stopped": False, "reason": "bad_url"}
    if not base or not _pc._is_loopback_host(host):
        return {"stopped": False, "reason": "not_local"}

    path = _pc._server_pidfile(port)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        pid = int(record.get("pid", 0) or 0)
        created_at = float(record.get("created_at", 0) or 0) or path.stat().st_mtime
    except Exception:
        return {"stopped": False, "reason": "no_record"}
    age = time.time() - created_at
    outcome: dict = {"stopped": False, "pid": pid, "age": round(age)}
    if pid <= 0 or not _proc.pid_alive(pid):
        return {**outcome, "reason": "no_live_pid"}
    if age < _unbound_server_grace():
        return {**outcome, "reason": "starting"}

    deadline = time.monotonic() + _UNBOUND_SERVER_EXIT_WAIT_SECONDS
    while True:
        if _pc.tcp_probe(host, port) != "refused":
            return {**outcome, "reason": "port_not_free"}
        if not _proc.pid_alive(pid):
            _pc.clear_server_pidfile(port)
            return {**outcome, "stopped": True, "how": "exited"}
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)

    command = _process_command_line(pid)
    if command is None:
        return {**outcome, "reason": "command_unreadable"}
    if not _is_server_command(command, port):
        _pc.clear_server_pidfile(port)
        outcome.update(stopped=True, how="stale_record")
    elif _proc.terminate_tree(pid):
        _pc.clear_server_pidfile(port)
        outcome.update(stopped=True, how="terminated")
    else:
        outcome["reason"] = "still_running"
    _pc.hook_log("server_unbound", {"port": port, **outcome})
    return outcome


def stop_orphan_servers(port: int) -> list[int]:
    """Stop servers for ``port`` that the plugin started and lost track of
    (Windows). Call only under the boot lock with the port positively free.

    Each session could leave one behind: a server that had
    lost its port and whose pidfile was deleted. They keep the graph store open,
    so the next server fails its health check (#812). A process counts only when
    it runs from the plugin's venv and its command line is the server's for this
    port; with the port free, none of them can be serving.
    """
    if not _proc._IS_WINDOWS:
        return []
    stopped: list[int] = []
    try:
        venv = str(_pc._VENV_DIR).replace("/", "\\").lower()
        keep = {os.getpid(), _pc._live_server_pid(port)}
        for pid, command in sorted(_proc.python_command_lines_windows().items()):
            if pid in keep or venv not in command.replace("/", "\\").lower():
                continue
            if not _is_server_command(command, port) or not _proc.pid_alive(pid):
                continue
            if _proc.terminate_tree(pid):
                stopped.append(pid)
    except Exception as exc:
        _pc.hook_log("server_orphans_stop_failed", {"port": port, "error": str(exc)[:200]})
    if stopped:
        _pc.hook_log("server_orphans_stopped", {"port": port, "pids": stopped})
    return stopped
