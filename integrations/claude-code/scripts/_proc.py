#!/usr/bin/env python3
"""Cross-platform process helpers for the cognee-memory plugin scripts.

Kept stdlib-only so the detached watchers can import it without pulling in the
rest of the plugin. The plugin decides a session has ended by polling the host
(Claude/Codex) PID; the POSIX ``os.kill(pid, 0)`` liveness probe is unsupported
on Windows, where signal 0 raises ``OSError`` (``WinError 87``), so the check
needs a native Windows path.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from typing import Optional

_IS_WINDOWS = sys.platform == "win32"
# Keeps a console window from flashing up for each helper started on Windows.
_NO_WINDOW = 0x08000000 if _IS_WINDOWS else 0


def pid_alive(pid: int) -> bool:
    """Return ``True`` if a process with ``pid`` is currently running.

    Non-destructive on every platform: it never signals or terminates the
    target. PIDs <= 1 (unknown / init / kernel) are reported not-alive so the
    watchers never bind to them.
    """
    if pid <= 1:
        return False
    if _IS_WINDOWS:
        return _pid_alive_windows(pid)
    return _pid_alive_posix(pid)


def _pid_alive_posix(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Exists, owned by another user — still alive from our point of view.
        return True
    except Exception:
        # Any other failure (e.g. an out-of-range PID from a corrupt pidfile)
        # counts as not-alive — a liveness probe must never raise into a hook.
        return False
    return True


def _pid_alive_windows(pid: int) -> bool:
    if pid > 0xFFFFFFFF:
        # A Windows PID is a DWORD; a larger value (e.g. from a corrupt pidfile)
        # is not a real process and would otherwise truncate into DWORD range.
        return False
    # ``os.kill(pid, 0)`` raises WinError 87 here (signal 0 is unsupported), so
    # probe via a process handle instead. OpenProcess fails with
    # ERROR_ACCESS_DENIED for a live process we may not synchronise on (e.g. a
    # system process); an open handle is non-signalled (WAIT_TIMEOUT) while an
    # exited process signals immediately.
    import ctypes
    from ctypes import wintypes

    SYNCHRONIZE = 0x00100000
    WAIT_TIMEOUT = 0x00000102
    ERROR_ACCESS_DENIED = 5

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        return kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(handle)


def find_host_ancestor_windows(start_pid: int, host_stem: str) -> int:
    """Nearest ancestor of ``start_pid`` whose executable base name is ``host_stem``
    (e.g. "claude" / "codex"), found by walking the Windows process tree.

    Returns ``start_pid`` unchanged when the process table cannot be read or no
    matching ancestor is found, so the caller keeps its existing fallback. Used
    where POSIX shells out to ``ps``, which does not exist on Windows.
    """
    return _walk_ancestors(_process_table_windows(), start_pid, host_stem)


def _matches_host_exe(exe: str, host_stem: str) -> bool:
    base = os.path.splitext(exe)[0].casefold()
    stem = host_stem.casefold()
    return base == stem or base.startswith(stem + "-")


def _walk_ancestors(table: dict[int, tuple[int, str]], start_pid: int, host_stem: str) -> int:
    pid = start_pid
    seen: set[int] = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        ppid, exe = table.get(pid, (0, ""))
        if exe and _matches_host_exe(exe, host_stem):
            return pid
        pid = ppid
    return start_pid


def _process_table_windows() -> dict[int, tuple[int, str]]:
    """``{pid: (ppid, exe_basename)}`` for every process via Toolhelp; ``{}`` on failure."""
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    MAX_PATH = 260

    class PROCESSENTRY32W(ctypes.Structure):
        # ``th32DefaultHeapID`` is a pointer-sized ULONG_PTR: it must stay
        # pointer-wide so the fields after it keep the right offsets on 64-bit.
        _fields_ = (
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * MAX_PATH),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == INVALID_HANDLE_VALUE:
        return {}

    table: dict[int, tuple[int, str]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            table[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return table


def command_line_windows(pid: int) -> Optional[str]:
    """The command line of ``pid`` on Windows: "" when the process has none,
    ``None`` when it cannot be read (the process is gone or belongs to someone
    else).

    Windows has no ``ps``, and the one Git Bash ships has no ``-o`` (#812). The
    process itself is asked first, which takes microseconds; PowerShell is the
    fallback and takes about a second.
    """
    if pid <= 0 or pid > 0xFFFFFFFF:
        return None
    try:
        command = _command_line_native_windows(pid)
    except Exception:
        command = None
    if command is not None:
        return command
    try:
        return _command_line_powershell(pid)
    except Exception:
        return None


def _command_line_native_windows(pid: int) -> Optional[str]:
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_COMMAND_LINE_INFORMATION = 60  # Windows 8.1 and later

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = (
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    ntdll.NtQueryInformationProcess.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    )

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        needed = wintypes.ULONG(0)
        # The first call only reports the size the answer needs.
        ntdll.NtQueryInformationProcess(
            handle, PROCESS_COMMAND_LINE_INFORMATION, None, 0, ctypes.byref(needed)
        )
        if needed.value < ctypes.sizeof(UNICODE_STRING):
            return None
        buffer = ctypes.create_string_buffer(needed.value)
        status = ntdll.NtQueryInformationProcess(
            handle, PROCESS_COMMAND_LINE_INFORMATION, buffer, needed.value, ctypes.byref(needed)
        )
        if status != 0:
            return None
        text = UNICODE_STRING.from_buffer(buffer)
        if not text.Buffer or not text.Length:
            return ""
        return ctypes.wstring_at(text.Buffer, text.Length // ctypes.sizeof(ctypes.c_wchar))
    finally:
        kernel32.CloseHandle(handle)


def _command_line_powershell(pid: int) -> Optional[str]:
    out = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine",
        ],
        capture_output=True,
        text=True,
        timeout=15,
        creationflags=_NO_WINDOW,
    )
    if out.returncode != 0:
        return None
    return (out.stdout or "").strip()


def python_command_lines_windows() -> dict[int, str]:
    """``{pid: command line}`` of every running Python process whose command
    line can be read (Windows)."""
    commands: dict[int, str] = {}
    for pid, (_ppid, exe) in _process_table_windows().items():
        if not exe.casefold().startswith("python"):
            continue
        command = command_line_windows(pid)
        if command:
            commands[pid] = command
    return commands


def terminate_tree(pid: int, wait: float = 5.0) -> bool:
    """Stop ``pid`` and the processes it started. True when ``pid`` is gone.

    Windows has no polite stop for a process without a console, so the tree is
    ended at once (``taskkill /T /F``). Elsewhere the process, or its group
    when it leads one, gets SIGTERM, and SIGKILL after ``wait`` seconds.
    """
    if pid <= 1 or pid == os.getpid():
        return False
    if not pid_alive(pid):
        return True
    if _IS_WINDOWS:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                capture_output=True,
                timeout=30,
                creationflags=_NO_WINDOW,
            )
        except Exception:
            pass
        return _wait_gone(pid, wait)
    for sig, patience in ((signal.SIGTERM, wait), (signal.SIGKILL, 2.0)):
        _signal_posix(pid, sig)
        if _wait_gone(pid, patience):
            return True
    return False


def _signal_posix(pid: int, sig: int) -> None:
    try:
        if os.getpgid(pid) == pid and pid != os.getpgrp():
            os.killpg(pid, sig)
        else:
            os.kill(pid, sig)
    except Exception:
        pass


def _wait_gone(pid: int, wait: float) -> bool:
    deadline = time.monotonic() + max(wait, 0.0)
    while True:
        if not pid_alive(pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
