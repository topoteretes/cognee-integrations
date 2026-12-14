"""Hold something once per turn (SDK-2026a).

Two parts of the plugin stop Claude once and then let it go on: the review of the
whole change holds the end of a turn (SDK-2028), and the edits area refuses an edit
to code other files use the first time (SDK-2026b). Both need the same promise: the first
ask for a turn and a key holds, and no later one does, whichever hook process asks.

``hold`` makes that promise and ``release`` records how the hold ended. The record
is ``sessions/<id>/hold.json``, changed under a lock since the hooks of one turn run
at the same time. A record that cannot be read or locked holds nothing: a turn that
is not held is a smaller fault than a turn held twice.
"""

from __future__ import annotations

import json
from pathlib import Path

from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
#: Holds the record keeps; the oldest go first.
_HOLDS_KEPT = 64


def _find_hold_path(session_id: str) -> Path:
    return session_dir(session_id) / "hold.json"


def _load_holds(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if not isinstance(record, dict) or not isinstance(record.get("holds"), dict):
        return {"order": [], "holds": {}}
    return record


def _build_hold_name(prompt_id: str, key: str) -> str:
    return "{}:{}".format(prompt_id, key)


def _change_holds(session_id: str, change):
    """Run ``change(record)`` on the session's record under its lock, and save."""
    path = _find_hold_path(session_id)
    with file_lock(path.with_name(path.name + ".lock"), timeout=0.5) as acquired:
        if not acquired:
            raise OSError("hold record is busy")
        record = _load_holds(path)
        result = change(record)
        atomic_json(path, record)
    return result


def hold(session_id: str, prompt_id: str, key: str, note: str = "") -> bool:
    """True the first time this turn asks to hold ``key``, and never again.

    ``note`` is the caller's own word about what was held, such as which edit: kept
    with the hold, and read back with ``read_hold_note``.
    """

    def change(record: dict) -> bool:
        name = _build_hold_name(prompt_id, key)
        if name in record["holds"]:
            return False
        record["holds"][name] = {"outcome": None, "note": note}
        order = [each for each in record.get("order") or [] if each in record["holds"]]
        order.append(name)
        for old in order[:-_HOLDS_KEPT]:
            record["holds"].pop(old, None)
        record["order"] = order[-_HOLDS_KEPT:]
        return True

    try:
        first = bool(session_id and prompt_id and key) and _change_holds(session_id, change)
    except Exception as exc:
        append_event(_HOOK_LOG, "_hold", "failed", key=key, error=str(exc)[:200])
        return False
    if first:
        append_event(_HOOK_LOG, "_hold", "held", key=key, prompt_id=prompt_id)
    return first


def release(session_id: str, prompt_id: str, key: str, outcome: str) -> None:
    """Record how the hold of ``key`` ended in this turn: ``outcome`` is the caller's word.

    A release without a hold is recorded too, and then counts as the turn's hold: a
    turn that ended with "no review" is not held afterwards.
    """

    def change(record: dict) -> None:
        name = _build_hold_name(prompt_id, key)
        if name not in record["holds"]:
            record["order"] = [*(record.get("order") or []), name][-_HOLDS_KEPT:]
        record["holds"][name] = {"outcome": outcome}

    try:
        if session_id and prompt_id and key:
            _change_holds(session_id, change)
    except Exception as exc:
        append_event(_HOOK_LOG, "_hold", "failed", key=key, error=str(exc)[:200])
    append_event(_HOOK_LOG, "_hold", "released", key=key, prompt_id=prompt_id, outcome=outcome)


def list_holds_of_turn(session_id: str, prompt_id: str) -> dict:
    """``{key: outcome}`` of everything the turn held; the outcome is "" until released."""
    try:
        holds = _load_holds(_find_hold_path(session_id))["holds"]
    except Exception:
        return {}
    prefix = _build_hold_name(prompt_id, "")
    return {
        name[len(prefix) :]: str((hold or {}).get("outcome") or "")
        for name, hold in holds.items()
        if name.startswith(prefix)
    }


def read_hold_note(session_id: str, prompt_id: str, key: str) -> str:
    """The note of the turn's hold of ``key``; "" for none."""
    try:
        holds = _load_holds(_find_hold_path(session_id))["holds"]
        return str((holds.get(_build_hold_name(prompt_id, key)) or {}).get("note") or "")
    except Exception:
        return ""


#: How many words a hold's note keeps; the oldest go first.
_NOTE_WORDS_KEPT = 16


def add_to_hold_note(session_id: str, prompt_id: str, key: str, word: str) -> bool:
    """Add ``word`` to the note of a hold that has not ended; True when it is there now.

    The note is a list of words with a space between them: two hooks of one message
    that each add theirs keep both.
    """

    def change(record: dict) -> bool:
        held_ = record["holds"].get(_build_hold_name(prompt_id, key))
        if not held_ or held_.get("outcome"):
            return False
        words = [each for each in str(held_.get("note") or "").split() if each != word]
        held_["note"] = " ".join([*words, word][-_NOTE_WORDS_KEPT:])
        return True

    try:
        return bool(_change_holds(session_id, change))
    except Exception:
        return False


def read_hold_outcome(session_id: str, prompt_id: str, key: str) -> str:
    """How the turn's hold of ``key`` ended, as ``release`` recorded it; "" for none yet."""
    try:
        holds = _load_holds(_find_hold_path(session_id))["holds"]
        return str((holds.get(_build_hold_name(prompt_id, key)) or {}).get("outcome") or "")
    except Exception:
        return ""


def held(session_id: str, prompt_id: str, key: str) -> bool:
    """Whether this turn has held ``key``, released or not."""
    try:
        return _build_hold_name(prompt_id, key) in _load_holds(_find_hold_path(session_id))["holds"]
    except Exception:
        return False
