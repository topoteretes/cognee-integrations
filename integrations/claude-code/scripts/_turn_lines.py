"""How many Cognee lines one turn shows (SDK-2022): four, plus one summary line.

A turn runs from a prompt to Claude's answer; Claude Code names it with the
``prompt_id`` it puts in every hook payload. Each line a hook wants to show in chat
goes through ``admit``, which decides by the group of the line's type (``TYPES``):

- ``problem``: always shown, and not counted;
- ``info`` (Cognee gave Claude information or redirected its work): shown while
  fewer than ``MAX_LINES`` lines of the info and routine groups have been shown;
- ``routine``: shown while fewer than ``ROUTINE_LINES`` of them have been shown, so
  that the rest stays for info lines.

In the info and routine groups each type is shown once per turn, and a repetition
is only counted. The user does not see a line sent from inside a subagent, so such a
line waits for the end of the turn. There the Stop hook (``turn-summary.py``) calls
``end_of_turn``: the waiting lines go through the same budget, and when a line was
not shown, one summary line gives the counts.

Every line, shown or not, goes to hook.log. The counts live in
``sessions/<id>/turn.json``, under a lock, since the hooks of one turn can run at the
same time. It keeps the last few turns apart, so that a line arriving late for an
earlier turn (from a subagent still running in the background) never resets the
current one. Without a ``prompt_id`` (an older Claude Code) there is no budget, and a
record that cannot be read or written never costs a line: both show it.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import _messages
from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _logfiles import append_line
from event_names import event_fields

#: Lines of the info and routine groups a turn shows.
MAX_LINES = 4
#: How many of them routine lines may use.
ROUTINE_LINES = 2

PROBLEM, INFO, ROUTINE = "problem", "info", "routine"

#: Line type -> (group, what the summary calls one, what it calls several).
TYPES = {
    "problem": (PROBLEM, "problem", "problems"),
    "lessons_given": (INFO, "lesson given", "lessons given"),
    "lesson_applied": (INFO, "lesson applied", "lessons applied"),
    "search_answered": (
        INFO,
        "search answered from the code index",
        "searches answered from the code index",
    ),
    "map_sent": (INFO, "overview or file map sent", "overviews or file maps sent"),
    "change_handed": (INFO, "change handed to a subagent", "changes handed to a subagent"),
    "review_passed": (INFO, "review passed", "reviews passed"),
    "small_edit": (ROUTINE, "small edit", "small edits"),
    "check_approved": (ROUTINE, "check approved", "checks approved"),
    "read_skipped": (ROUTINE, "repeated read skipped", "repeated reads skipped"),
    "no_review": (ROUTINE, "review not needed", "reviews not needed"),
    "review_started": (ROUTINE, "review started", "reviews started"),
    "learning_started": (ROUTINE, "learning run started", "learning runs started"),
}

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_LINE_CAP = 4096
#: Turns the record keeps.
_TURNS_KEPT = 8


def _log(event: str, **detail) -> None:
    try:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        fields = event_fields(event, "_turn_lines")
        line = {"ts": stamp, "pid": os.getpid(), "event": event, **fields, "detail": detail}
        append_line(_HOOK_LOG, json.dumps(line, default=str))
    except Exception:
        pass


def _path(session_id: str) -> Path:
    return session_dir(session_id) / "turn.json"


def _load(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if not isinstance(record, dict) or not isinstance(record.get("turns"), dict):
        return {"order": [], "turns": {}}
    return record


def _change(session_id: str, prompt_id: str, change, *, start: bool = True):
    """Run ``change(turn)`` on this turn's counts under the record's lock, and save.

    A turn the record does not know is started, unless ``start`` is false: then
    nothing changes and the result is None.
    """
    path = _path(session_id)
    with file_lock(path.with_name(path.name + ".lock"), timeout=0.5) as acquired:
        if not acquired:
            raise OSError("turn record is busy")
        record = _load(path)
        turn = record["turns"].get(prompt_id)
        if turn is None:
            if not start:
                return None
            turn = {"shown": 0, "held": False, "types": {}, "waiting": []}
            record["turns"][prompt_id] = turn
            order = [p for p in record.get("order") or [] if p in record["turns"]]
            order.append(prompt_id)
            for old in order[:-_TURNS_KEPT]:
                record["turns"].pop(old, None)
            record["order"] = order[-_TURNS_KEPT:]
        result = change(turn)
        atomic_json(path, record)
    return result


def _decide(state: dict, kind: str, line: str, count: int, quote: str) -> str:
    """Whether the main conversation shows the line now: shown, repeated or held."""
    group = TYPES[kind][0]
    if group == PROBLEM:
        return "shown"
    entry = state["types"].setdefault(kind, {"count": 0, "shown": False})
    entry["count"] += count
    limit = MAX_LINES if group == INFO else ROUTINE_LINES
    if entry["shown"]:
        decision = "repeated"
    elif state["shown"] < limit:
        entry["shown"] = True
        state["shown"] += 1
        return "shown"
    else:
        decision = "held"
    state["held"] = True
    if kind == "lesson_applied" and quote and not state.get("applied"):
        state["applied"] = quote
    return decision


def admit(
    session_id: str,
    prompt_id: str,
    kind: str,
    line: str,
    *,
    count: int = 1,
    agent_id: str = "",
    quote: str = "",
) -> str:
    """``line`` when the turn shows it now, else ``""``; every call is counted and logged.

    ``kind`` is a key of ``TYPES``. ``count`` is what the line adds to the summary (3
    for "gave Claude 3 lessons"). ``agent_id`` marks a line from inside a subagent,
    which waits for the end of the turn. ``quote`` names the lesson of a
    ``lesson_applied`` line, for the summary.
    """
    if kind not in TYPES:
        raise ValueError("unknown line type: {!r}".format(kind))
    count = max(1, int(count))

    def change(state: dict) -> str:
        if agent_id:
            item = {"kind": kind, "line": line[:_LINE_CAP], "count": count, "quote": quote}
            state["waiting"].append(item)
            return "waiting"
        return _decide(state, kind, line, count, quote)

    decision = "shown"
    if session_id and prompt_id:
        try:
            decision = _change(session_id, prompt_id, change)
        except Exception as exc:
            decision = "shown"  # a broken record never costs a line
            _log("failed", error=str(exc)[:200])
    _log(
        "line",
        kind=kind,
        group=TYPES[kind][0],
        decision=decision,
        line=line[:_LINE_CAP],
        prompt_id=prompt_id,
        **({"agent_id": agent_id} if agent_id else {}),
    )
    return line if decision == "shown" else ""


def _summary(state: dict) -> str:
    parts = []
    applied = (state["types"].get("lesson_applied") or {}).get("count", 0)
    if state.get("applied"):
        more = " and {} more".format(applied - 1) if applied > 1 else ""
        parts.append("applied {}{}".format(_messages.quote(state["applied"]), more))
    for kind, (group, one, many) in TYPES.items():
        count = (state["types"].get(kind) or {}).get("count", 0)
        if group == PROBLEM or not count or (kind == "lesson_applied" and state.get("applied")):
            continue
        parts.append("{} {}".format(count, one if count == 1 else many))
    return _messages.line("this turn: " + ", ".join(parts)) if parts else ""


def end_of_turn(session_id: str, prompt_id: str) -> list:
    """The lines the Stop hook shows: waiting lines that fit, then the summary line."""
    if not (session_id and prompt_id) or not _path(session_id).is_file():
        return []

    def close(state: dict):
        if state.get("closed"):
            return [], ""
        released = []
        for item in state.get("waiting") or []:
            kind = item.get("kind")
            if kind in TYPES:
                line = str(item.get("line") or "")
                decision = _decide(
                    state, kind, line, int(item.get("count") or 1), str(item.get("quote") or "")
                )
                released.append((kind, line, decision))
        state["waiting"] = []
        state["closed"] = True
        return released, (_summary(state) if state.get("held") else "")

    closed = _change(session_id, prompt_id, close, start=False)
    if closed is None:
        return []
    released, summary = closed
    shown = []
    for kind, line, decision in released:
        _log(
            "line",
            kind=kind,
            group=TYPES[kind][0],
            decision=decision,
            line=line,
            prompt_id=prompt_id,
            released=True,
        )
        if decision == "shown":
            shown.append(line)
    if summary:
        _log("summary", line=summary, prompt_id=prompt_id)
        shown.append(summary)
    return shown
