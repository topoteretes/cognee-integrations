#!/usr/bin/env python3
"""Bounded append-only logs for the plugin state dir.

Every log the plugin keeps — hook.log, watcher.log, subprocess.log,
exit-watcher.log, recall-audit.log, bootstrap.log, activity.log — used to be a
plain ``open("a")`` with no ceiling. A hook that loops, a watcher that logs once a
minute for months, or a server that prints a traceback per request then grows the
file until the disk complains; bootstrap.log has been seen at several gigabytes,
which no editor opens and no one reads. Diagnostics only need the recent past.

Two entry points, for the two ways a log gets written:

* :func:`append_line` — for code that writes lines itself. Rotates first when the
  file is over the cap, then appends.
* :func:`rotate_if_oversized` — for logs handed to a child process as its
  stdout/stderr (the detached workers). The writer is another process, so the
  only place to enforce the cap is the moment the file is opened for it.

Rotation keeps exactly one previous generation (``<name>.1``): the useful part of
a failure is usually the stretch right before the cap hit, and that survives the
rotation. Two generations bound every log at ``2 * cap``.

The cap is ``COGNEE_PLUGIN_LOG_MAX_BYTES`` (bytes; default 20 MiB), the same for every
log — a number small enough to open and grep comfortably and large enough for
months of normal hook traffic (hook.log runs at roughly 0.5 MB a day). ``0``
disables rotation. (Not ``COGNEE_LOG_MAX_BYTES``: cognee itself reads that one
for its own file-log rotation, and the spawned server inherits our environment.)
Everything here is best-effort and never raises: a log we
cannot rotate or write must never be the reason a hook fails.

Kept stdlib-only, like ``_proc`` and ``_env_file``, so the detached watchers can
import it without the rest of the plugin.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

DEFAULT_MAX_BYTES = 20 * 1024 * 1024
MAX_BYTES_ENV = "COGNEE_PLUGIN_LOG_MAX_BYTES"
#: Suffix of the single kept generation.
ROTATED_SUFFIX = ".1"


def log_stamp(epoch: float | None = None) -> str:
    """UTC now, or ``epoch``, as every log line stamps it: ``2026-12-09T10:43:15.482+00:00``.

    To the millisecond, so the lines of hooks that run in the same second keep
    their order on one timeline (the inspector, SDK-2024).
    """
    epoch = time.time() if epoch is None else epoch
    seconds, millis = divmod(int(round(epoch * 1000)), 1000)
    return "{}.{:03d}+00:00".format(
        time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)), millis
    )


def max_bytes(default: int | None = None) -> int:
    """The cap in bytes: ``COGNEE_PLUGIN_LOG_MAX_BYTES`` when set and numeric, else ``default``."""
    fallback = DEFAULT_MAX_BYTES if default is None else default
    raw = os.environ.get(MAX_BYTES_ENV, "").strip()
    if not raw:
        return fallback
    try:
        return max(0, int(float(raw)))
    except (ValueError, OverflowError):
        return fallback


def rotated_path(path) -> Path:
    path = Path(path)
    return path.with_name(path.name + ROTATED_SUFFIX)


def _rotate_unlocked(path, cap: int | None = None) -> bool:
    """Move ``path`` to ``path.1`` when it is larger than the cap.

    Replaces any previous ``.1`` (one generation, not a growing chain). Returns
    True when a rotation happened. Never raises.
    """
    limit = max_bytes() if cap is None else cap
    if limit <= 0:
        return False
    path = Path(path)
    try:
        if path.stat().st_size <= limit:
            return False
        os.replace(path, rotated_path(path))
        return True
    except OSError:
        # Missing file, a concurrent rotation that got there first, or a
        # filesystem that refuses: the append proceeds either way.
        return False


def rotate_if_oversized(path, cap: int | None = None) -> bool:
    """Rotate only while holding the file's lock; another writer may have rotated."""
    from _file_lock import file_lock

    path = Path(path)
    if not path.exists():
        return False
    try:
        with file_lock(path.with_name(path.name + ".lock")) as acquired:
            return _rotate_unlocked(path, cap) if acquired else False
    except OSError:
        return False


def append_line(path, text: str, cap: int | None = None) -> bool:
    """Append ``text`` (a newline is added if missing) to a capped log.

    Creates the parent directory, rotates when over the cap, then appends.
    Returns True when the line was written. Never raises.
    """
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        from _file_lock import file_lock

        # A small bound keeps diagnostics from holding up a prompt on contention.
        with file_lock(path.with_name(path.name + ".lock"), timeout=0.05) as acquired:
            if not acquired:
                return False
            _rotate_unlocked(path, cap)
            if not text.endswith("\n"):
                text += "\n"
            with path.open("a", encoding="utf-8") as fh:
                fh.write(text)
            return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Console capture for a child that outlives us (the local cognee server).
# ---------------------------------------------------------------------------
#
# The server's console output is a stream nobody can cap after the fact: the
# worker that spawns it exits as soon as /health answers, and cognee's console
# handler cannot be switched off. Sending it to a file recreated the gigabyte
# log; sending it to /dev/null lost the one thing that matters — the traceback
# from a boot that never got as far as opening its own log (import error,
# broken venv, port already bound). So the child writes into a pipe read by
# this pump: a detached, stdlib-only process that writes everything to
# ``server-console.log`` and rotates it like every other plugin log: past the
# cap it becomes ``.1`` (at a line end) and a new file starts. A boot moves the
# previous boot's file to ``.1`` first, so a boot that fails, which prints a few
# KB, always has its whole output in one of the two. The server never blocks on
# a full pipe: a file the pump cannot write is dropped and the pipe still
# drained. Two generations bound the capture at ``2 * cap``. A capture left a
# week without a write is deleted by the SessionStart sweep; a pump whose file
# was deleted starts a new one.
#
# It used to keep only the first megabyte of each boot and discard the rest, so
# the errors of a server that had run for a few minutes were lost; the inspector
# (SDK-2024) reads this file for them.

_CONSOLE_PUMP_SOURCE = r"""
import os, sys
path, cap = sys.argv[1], int(sys.argv[2])


def fresh(keep_old):
    # The previous file becomes .1; when it cannot be moved it is emptied, so
    # the capture stays bounded. None when no file can be opened at all.
    try:
        os.replace(path, path + ".1")
    except OSError:
        if not keep_old:
            try:
                return open(path, "wb")
            except OSError:
                return None
    try:
        return open(path, "ab")
    except OSError:
        return None


out = fresh(keep_old=True)
written = 0
while True:
    try:
        chunk = os.read(0, 65536)
    except OSError:
        break
    if not chunk:
        break
    try:
        if out is not None and not os.path.exists(path):
            # Deleted while open (the SessionStart sweep removes a capture left
            # a week without a write): start a new file rather than write into
            # one nobody can read.
            out.close()
            out = fresh(keep_old=False)
            written = 0
        while chunk and out is not None:
            room = cap - written
            if cap <= 0 or len(chunk) <= room:
                out.write(chunk)
                written += len(chunk)
                break
            # Whole lines up to the cap stay in this file; a line longer than the
            # cap goes whole into a file of its own.
            cut = chunk.rfind(b"\n", 0, room) + 1
            if not cut and not written:
                cut = chunk.find(b"\n") + 1 or len(chunk)
            out.write(chunk[:cut])
            written += cut
            chunk = chunk[cut:]
            if chunk:
                out.close()
                out = fresh(keep_old=False)
                written = 0
        if out is not None:
            out.flush()
    except OSError:
        # A full disk or a vanished file: stop writing, keep draining.
        out = None
if out is not None:
    out.close()
"""


def start_console_capture(path, cap: int | None = None):
    """Start the capture pump; returns the ``Popen`` whose ``stdin`` is the sink
    to hand a child as its stdout/stderr, or ``None`` when the pump could not be
    started (callers then fall back to discarding the child's output). Close
    ``pump.stdin`` in the parent once the child holds it, or the pump never
    sees EOF.

    ``cap`` is the size at which the file rotates: :func:`max_bytes` by default,
    ``0`` never rotates. Only a single line longer than the cap makes a file larger."""
    import subprocess
    import sys

    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return subprocess.Popen(
            [
                sys.executable,
                "-c",
                _CONSOLE_PUMP_SOURCE,
                str(path),
                str(max_bytes() if cap is None else max(0, int(cap))),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        return None


def console_capture_tail(path, max_bytes: int = 2000) -> str:
    """The last ``max_bytes`` of a capture file, for error messages. '' if none."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ""
    return data[-max_bytes:].decode("utf-8", "replace").strip()
