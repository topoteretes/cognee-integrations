"""Whose run of a plugin command this is (SDK-2026a).

``cognee-adhoc`` and ``cognee-enola`` are started by a shell and cannot know the
session, the turn or the subagent that ran them. The hook before the Bash command
knows: ``leave_run_notes`` leaves a note for each run the command starts, by checkout
and by name (a check script's name, or ``cognee-enola``), and the command takes one
when it starts (``take_run_note``).

Each run takes one note, the oldest. So two reviewers that run the same thing at the
same time each get a note of the right session and turn, even if not their own. A
note nobody took goes after ``NOTE_SECONDS``. A run without a note was started by
hand, or with the hooks off.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import time
from pathlib import Path

import _adhoc
from _file_lock import file_lock

#: How long after a hook left a note a run may take it for its own.
NOTE_SECONDS = 120


def find_runs_in_command(command: str) -> list:
    """The runs a Bash command starts that want a note: the name of each check script
    ``cognee-adhoc`` runs, and ``cognee-enola`` for each call of it."""
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    runs = []
    for index, word in enumerate(words):
        name = os.path.basename(word)
        if name == _adhoc.ENOLA_COMMAND:
            runs.append(name)
        if name != _adhoc.ADHOC_COMMAND:
            continue
        rest = words[index + 1 :]
        if rest[:1] == ["--timeout"]:
            rest = rest[2:]
        if rest and not rest[0].startswith("-"):
            runs.append(os.path.basename(rest[0]))
    return runs


def _find_notes_path(root: str, name: str) -> Path:
    digest = hashlib.sha256(os.path.realpath(root).encode("utf-8")).hexdigest()[:16]
    safe = "".join(c for c in name if c.isalnum() or c in "._-")
    return _adhoc.state_dir() / "adhoc" / "runs" / f"{digest}-{safe}.json"


def _change_notes(path: Path, change):
    """Run ``change(notes)`` on the fresh notes of one run name under a lock, and save."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_name(path.name + ".lock"), timeout=1.0) as acquired:
        if not acquired:
            return None
        try:
            notes = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            notes = []
        now = time.time()
        fresh = [
            n for n in notes if isinstance(n, dict) and 0 <= now - n.get("at", 0) <= NOTE_SECONDS
        ]
        result = change(fresh)
        path.write_text(json.dumps(fresh), encoding="utf-8")
    return result


def leave_run_notes(payload: dict) -> None:
    """PreToolUse ``Bash``: one note for each run the command is about to start. Never raises."""
    try:
        tool_input = payload.get("tool_input")
        command = str(tool_input.get("command") or "") if isinstance(tool_input, dict) else ""
        session_id = str(payload.get("session_id") or "")
        runs = find_runs_in_command(command) if session_id else []
        if not runs:
            return
        cwd = str(payload.get("cwd") or "")
        root = _adhoc.git_root(cwd) or cwd
        note = {
            "session_id": session_id,
            "prompt_id": str(payload.get("prompt_id") or ""),
            "agent_id": str(payload.get("agent_id") or ""),
            "at": time.time(),
        }
        for name in runs:
            _change_notes(_find_notes_path(root, name), lambda notes: notes.append(dict(note)))
    except Exception:
        pass  # without the note the run is in no manifest: it still runs


def take_run_note(root: str, name: str) -> dict:
    """Whose run this is, from the oldest note a hook left for it; {} when there is none."""
    try:
        note = _change_notes(
            _find_notes_path(root, name), lambda notes: notes.pop(0) if notes else {}
        )
    except Exception:
        return {}
    return note if isinstance(note, dict) and note.get("session_id") else {}
