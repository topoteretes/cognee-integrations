"""The record of a session's edits (SDK-2026a): ``sessions/<id>/edits.json``.

By ``prompt_id``, the last ``TURNS_KEPT`` turns::

    {"order": [...], "turns": {prompt_id: {"edits": [...], "changed_files": [...],
                                           "lined": [...], "agents": [...]}}}

An edit holds its path, tool, agent, hashes, verdict, the files that use what changed
and the reason; never its content. ``lined`` are the files whose small edit was
already handed to the turn's lines, and ``agents`` what the subagents of a handed
change returned: their counts and cost, their conclusions with secrets masked, and the
hashes of the files they changed or checked (``_edit_handover``). Changed under a lock: the
hooks of one turn run at the same time, in the main conversation and in every subagent.
"""

from __future__ import annotations

import json
from pathlib import Path

from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir

TURNS_KEPT = 8
#: How long a hook waits for the record. Several subagents may edit at once.
_LOCK_SECONDS = 2.0


def _find_record_path(session_id: str) -> Path:
    return session_dir(session_id) / "edits.json"


def _load_record(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if not isinstance(record, dict) or not isinstance(record.get("turns"), dict):
        return {"order": [], "turns": {}}
    return record


def _change_record(session_id: str, change):
    """Run ``change(record)`` on the session's record under its lock, and save."""
    path = _find_record_path(session_id)
    with file_lock(path.with_name(path.name + ".lock"), timeout=_LOCK_SECONDS) as acquired:
        if not acquired:
            raise OSError("edits record is busy")
        record = _load_record(path)
        result = change(record)
        atomic_json(path, record)
    return result


def _find_or_start_turn(record: dict, prompt_id: str) -> dict:
    turn = record["turns"].get(prompt_id)
    if turn is None:
        turn = {"edits": [], "changed_files": [], "lined": []}
        record["turns"][prompt_id] = turn
        order = [each for each in record.get("order") or [] if each in record["turns"]]
        order.append(prompt_id)
        for old in order[:-TURNS_KEPT]:
            record["turns"].pop(old, None)
        record["order"] = order[-TURNS_KEPT:]
    return turn


def _read_turns(session_id: str) -> dict:
    try:
        return _load_record(_find_record_path(session_id))["turns"]
    except (OSError, ValueError):
        return {}


def read_turn_edits(session_id: str, prompt_id: str) -> dict:
    """``{edits: [...], changed_files: [...]}`` of the turn, or {}."""
    turn = _read_turns(session_id).get(prompt_id)
    return turn if isinstance(turn, dict) else {}


def list_agent_edits(session_id: str, agent_id: str) -> list:
    """The edits one subagent made, from every turn kept, oldest turn first.

    By its id, not by turn: the edit subagent's edits are recorded under the turn that
    started it (``_edit_handover.at_launch_turn``), but an edit whose hook could not
    read that launch stays under the ``prompt_id`` its hook carries, the prompt
    current when it ran (SDK-2158).
    """
    if not agent_id:
        return []
    try:
        record = _load_record(_find_record_path(session_id))
    except (OSError, ValueError):
        return []
    edits = []
    for prompt_id in record.get("order") or []:
        turn = record["turns"].get(prompt_id)
        for edit in (turn.get("edits") or []) if isinstance(turn, dict) else []:
            if isinstance(edit, dict) and edit.get("agent_id") == agent_id:
                edits.append(edit)
    return edits


def list_turn_files(session_id: str, prompt_id: str) -> list:
    """The files the turn changed, as absolute paths."""
    files = read_turn_edits(session_id, prompt_id).get("changed_files") or []
    return list(dict.fromkeys(str(path) for path in files))


def list_session_files(session_id: str) -> list:
    """The files the turns kept changed, as absolute paths."""
    files = [path for turn in _read_turns(session_id).values() for path in _files_of(turn)]
    return list(dict.fromkeys(files))


def _files_of(turn) -> list:
    files = turn.get("changed_files") if isinstance(turn, dict) else None
    return [str(path) for path in files or [] if path]


def list_recorded_contents(session_id: str) -> set:
    """``(path, hash of its content after the edit)`` of every edit the session recorded."""
    turns = _read_turns(session_id).values()
    edits = [edit for turn in turns for edit in turn.get("edits") or []]
    return {(str(edit.get("path")), edit.get("after_hash")) for edit in edits}


def add_edits(session_id: str, prompt_id: str, edits: list, small: list) -> list:
    """Add ``edits`` to their turn in one write.

    ``small`` says for each whether it is a small edit, which may show a line. Returns
    for each whether its file's small edit is handed to the turn's lines now: once
    per file per turn, so that two edits of one file count as one small edit, and
    only when an edit of the file is small, so that an unknown first one does not
    spend it.
    """

    def change(record: dict) -> list:
        turn, due = _find_or_start_turn(record, prompt_id), []
        for edit, is_small in zip(edits, small):
            turn["edits"].append(edit)
            if edit["path"] not in turn["changed_files"]:
                turn["changed_files"].append(edit["path"])
            due.append(is_small and edit["path"] not in turn["lined"])
            if due[-1]:
                turn["lined"].append(edit["path"])
        return due

    return _change_record(session_id, change)


def add_agent_return(session_id: str, prompt_id: str, entry: dict) -> None:
    """Keep what a subagent of a handed change returned, with its turn: for the turn's
    numbers, and for the review of the whole change (``_review``)."""

    def change(record: dict) -> None:
        _find_or_start_turn(record, prompt_id).setdefault("agents", []).append(entry)

    _change_record(session_id, change)


def add_stopped_edit(session_id: str, prompt_id: str, path: str, users=()) -> None:
    """Keep that an edit to ``path`` was stopped in the turn, and the files that use
    what it changes.

    One entry in ``stops`` for each stopped edit, for the turn's numbers: the hold
    that stops an edit is one for a file, and two edits to one file can be stopped in
    a turn. ``stop_users`` has the users by file, for the check of the change: the
    edits that make it later may get no verdict, and then name none.
    """

    def change(record: dict) -> None:
        turn = _find_or_start_turn(record, prompt_id)
        turn.setdefault("stops", []).append(path)
        known = turn.setdefault("stop_users", {}).setdefault(path, [])
        known.extend(user for user in users if user not in known)

    _change_record(session_id, change)


def list_users_known_at_stop(session_id: str, prompt_id: str, paths) -> list:
    """The files that use what the turn's stopped edits to ``paths`` change."""
    known = read_turn_edits(session_id, prompt_id).get("stop_users") or {}
    return list(dict.fromkeys(user for path in paths for user in known.get(path) or []))


def claim_turn_numbers(session_id: str, prompt_id: str, numbers: dict) -> bool:
    """True when ``numbers`` differ from those last logged for the turn, which they replace."""

    def change(record: dict) -> bool:
        turn = record["turns"].get(prompt_id)
        if turn is None or turn.get("numbers") == numbers:
            return False
        turn["numbers"] = numbers
        return True

    return _change_record(session_id, change)


def update_unknown_edits(session_id: str, prompt_id: str, found: dict) -> None:
    """Give the turn's unknown edits of the files in ``found`` (absolute path → verdict,
    reason, users) what was found for their file."""

    def change(record: dict) -> None:
        turn = record["turns"].get(prompt_id) or {}
        for edit in turn.get("edits") or []:
            new = found.get(edit.get("path"))
            if new is not None and edit.get("verdict") == "unknown":
                edit.update(new)

    _change_record(session_id, change)
