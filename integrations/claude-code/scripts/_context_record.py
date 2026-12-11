"""What each context of a session has read, and which lessons it received.

One file per context under ``sessions/<session_id>/contexts/``: ``main.json`` for
the main conversation, ``agent-<agent_id>.json`` for each subagent, holding
``{"reads": {path: [[first, last], ...]}, "lessons": [id, ...]}``. With the reads
area (SDK-2025) it also holds ``stamps``, the size and change time each file had when
it was read and whether it was read whole, and ``handled``, the targets a read hook
has already answered once. Paths, numbers and ids only, never content.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir

MAIN = "main"


def context_name(agent_id: str = "") -> str:
    """``main`` for the main conversation, ``agent-<id>`` for a subagent."""
    if not agent_id:
        return MAIN
    if not all(c.isalnum() or c in "_-" for c in agent_id):
        raise ValueError("unsafe agent id")
    return "agent-" + agent_id


def _path(session_id: str, context: str) -> Path:
    if context != MAIN and not context.startswith("agent-"):
        raise ValueError("unknown context")
    return session_dir(session_id) / "contexts" / (context + ".json")


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update(session_id: str, context: str, change) -> None:
    path = _path(session_id, context)
    with file_lock(path.with_name(path.name + ".lock"), timeout=0.5) as acquired:
        if not acquired:
            raise OSError("context record is busy")
        data = _load(path)
        change(data)
        atomic_json(path, data)


def read_file_stamp(path: str):
    """``{"size", "mtime_ns"}`` of the file now, or None when it cannot be read."""
    try:
        status = os.stat(path)
    except (OSError, ValueError):
        return None
    return {"size": status.st_size, "mtime_ns": status.st_mtime_ns}


def record_lines_read(
    session_id: str,
    context: str,
    path: str,
    first: int = 0,
    last: int = 0,
    *,
    stamp: dict | None = None,
    whole: bool = False,
) -> None:
    """Record lines ``first``..``last`` of ``path``; without line numbers, the file only.

    ``stamp`` is the file's ``read_file_stamp`` at the read. When it differs from the one
    stored, the file has changed, and the lines recorded before are dropped: they
    describe other content. ``whole`` says the read returned the whole file.
    """

    def change(data: dict) -> None:
        ranges = data.setdefault("reads", {}).get(path, [])
        if stamp is not None:
            stamps = data.setdefault("stamps", {})
            before = stamps.get(path) or {}
            same = all(before.get(key) == stamp[key] for key in ("size", "mtime_ns"))
            if not same:
                ranges = []
            stamps[path] = {**stamp, "whole": whole or (same and bool(before.get("whole")))}
        if 0 < first <= last:
            ranges = ranges + [[first, last]]
        merged = []
        for start, end in sorted(ranges):
            if merged and start <= merged[-1][1] + 1:  # overlapping or touching
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        data["reads"][path] = merged

    _update(session_id, context, change)


def reads(session_id: str, context: str) -> dict:
    """``{path: [[first, last], ...]}`` that ``context`` has read."""
    return _load(_path(session_id, context)).get("reads") or {}


def stamps(session_id: str, context: str) -> dict:
    """``{path: {"size", "mtime_ns", "whole"}}`` of the files ``context`` has read."""
    return _load(_path(session_id, context)).get("stamps") or {}


def record_handled_target(session_id: str, context: str, key: str) -> bool:
    """Record that a read hook answered ``key`` (``search:send_batch``) in ``context``.

    True when this call is the first to record it, so of two hooks that run at the
    same time only one answers.
    """
    first = []

    def change(data: dict) -> None:
        handled = data.setdefault("handled", {})
        if key not in handled:
            handled[key] = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            first.append(key)

    _update(session_id, context, change)
    return bool(first)


def was_target_handled(session_id: str, context: str, key: str) -> bool:
    """Whether a read hook already answered ``key`` in ``context``."""
    return key in (_load(_path(session_id, context)).get("handled") or {})


def record_lessons_received(session_id: str, context: str, lesson_ids) -> None:
    """Record that ``context`` received these lessons."""

    def change(data: dict) -> None:
        given = data.setdefault("lessons", [])
        for lesson_id in map(str, lesson_ids):
            if lesson_id not in given:
                given.append(lesson_id)

    _update(session_id, context, change)


def lessons(session_id: str, context: str) -> list:
    """The ids of the lessons ``context`` has received, in the order given."""
    return list(_load(_path(session_id, context)).get("lessons") or [])


def clear_record(session_id: str, context: str = MAIN) -> None:
    """Forget what ``context`` has read and received (after a compaction)."""
    _path(session_id, context).unlink(missing_ok=True)
