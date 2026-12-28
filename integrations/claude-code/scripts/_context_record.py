"""What each context of a session has read, and which lessons it received.

One file per context under ``sessions/<session_id>/contexts/``: ``main.json`` for
the main conversation, ``agent-<agent_id>.json`` for each subagent, holding
``{"reads": {path: [[first, last], ...]}, "lessons": [id, ...]}``. With the reads
area (SDK-2025) it also holds ``stamps``, the size and change time each file had when
it was read and whether it was read whole, and ``handled``, the stored name of targets a read hook
has already answered once. With lessons (SDK-2027) it also holds ``asked``, the files whose
lessons the server has answered for in this context. Paths, numbers and ids only, never
content.
"""

from __future__ import annotations

import copy
import json
import os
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
        before = copy.deepcopy(data)
        change(data)
        if data != before:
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
            # A file read whole stays "read whole" while it is unchanged, also after a
            # later read of a part of it.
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


def list_files_read_by_any_context(session_id: str) -> set:
    """The paths the main conversation or any subagent of the session has read."""
    try:
        records = list((session_dir(session_id) / "contexts").glob("*.json"))
    except (OSError, ValueError):
        return set()
    return {path for record in records for path in (_load(record).get("reads") or {})}


def mark_target_answered(session_id: str, context: str, key: str) -> bool:
    """Record that a read hook answered ``key`` (``search:send_batch``) in ``context``.

    A refusal, an index answer with nothing to substitute, or a memory answer counts.
    True when this call is the first to record it, so of two hooks that run at the
    same time only one answers.
    """
    first = []

    def change(data: dict) -> None:
        handled = list(data.get("handled") or [])
        if key not in handled:
            data["handled"] = [*handled, key]
            first.append(key)

    _update(session_id, context, change)
    return bool(first)


def was_target_answered(session_id: str, context: str, key: str) -> bool:
    """Whether a read hook already answered ``key`` in ``context``."""
    return key in (_load(_path(session_id, context)).get("handled") or [])


def describe_repeated_lines(
    session_id: str,
    context: str,
    path: str,
    *,
    whole: bool,
    first: int,
    last: int,
    min_whole_bytes: int,
    min_range_lines: int,
):
    """``(which lines a read of path repeats, the file's stamp now)``.

    The description is ``"the whole file"`` for a read of the whole of a file that
    ``context`` read whole and that has ``min_whole_bytes`` or more, ``"lines 10 to
    20"`` for a range of at least ``min_range_lines`` inside the lines it read, and ``""`` for
    a read that repeats nothing: the file was never read here, or has changed since.
    The stamp is None for a file that cannot be read.
    """
    stamp = read_file_stamp(path)
    if stamp is None:
        return "", None
    data = _load(_path(session_id, context))
    stored = (data.get("stamps") or {}).get(path) or {}
    if any(stored.get(key) != stamp[key] for key in ("size", "mtime_ns")):
        return "", stamp
    if whole:
        repeats = stored.get("whole") and stamp["size"] >= min_whole_bytes
        return ("the whole file" if repeats else ""), stamp
    if 0 < first <= last and last - first + 1 >= min_range_lines:
        ranges = (data.get("reads") or {}).get(path) or []
        if any(start <= first and last <= end for start, end in ranges):
            return "lines {} to {}".format(first, last), stamp
    return "", stamp


def record_lessons_received(session_id: str, context: str, lesson_ids) -> None:
    """Record that ``context`` received these lessons."""

    def change(data: dict) -> None:
        given = data.setdefault("lessons", [])
        for lesson_id in map(str, lesson_ids):
            if lesson_id not in given:
                given.append(lesson_id)

    _update(session_id, context, change)


def note_asked(session_id: str, context: str, path: str) -> None:
    """Record that the server answered for ``path``'s lessons in ``context``."""

    def change(data: dict) -> None:
        asked = data.setdefault("asked", [])
        if path not in asked:
            asked.append(path)

    _update(session_id, context, change)


def asked(session_id: str, context: str) -> list:
    """The files whose lessons the server answered for in ``context``."""
    return list(_load(_path(session_id, context)).get("asked") or [])


def lessons(session_id: str, context: str) -> list:
    """The ids of the lessons ``context`` has received, in the order given."""
    return list(_load(_path(session_id, context)).get("lessons") or [])


def clear_record(session_id: str, context: str = MAIN) -> None:
    """Forget what ``context`` has read and received (after a compaction)."""
    _path(session_id, context).unlink(missing_ok=True)
