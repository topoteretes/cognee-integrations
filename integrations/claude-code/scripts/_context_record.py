"""What each context of a session has read, and which lessons it received.

One file per context under ``sessions/<session_id>/contexts/``: ``main.json`` for
the main conversation, ``agent-<agent_id>.json`` for each subagent, holding
``{"reads": {path: [[first, last], ...]}, "lessons": [id, ...]}``. Paths, line
numbers and lesson ids only, never content.
"""

from __future__ import annotations

import json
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


def record_lines_read(
    session_id: str, context: str, path: str, first: int = 0, last: int = 0
) -> None:
    """Record lines ``first``..``last`` of ``path``; without line numbers, the file only."""

    def change(data: dict) -> None:
        ranges = data.setdefault("reads", {}).get(path, [])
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
