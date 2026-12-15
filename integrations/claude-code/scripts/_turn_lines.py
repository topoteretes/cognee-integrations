"""How many Cognee lines one turn shows: every one by default (SDK-2136), and with
``COGNEE_TURN_LINES=limit`` four, plus one summary line (SDK-2022).

A turn runs from a prompt to Claude's answer; Claude Code names it with the
``prompt_id`` it puts in every hook payload. Each line a hook wants to show in chat
goes through ``admit_chat_line``. With the budget on, it decides by the group of the
line's type (``LINE_KINDS``):

- ``problem``: always shown, and not counted. The review of the whole change
  (SDK-2028) puts its start and its results that need attention here: its start
  explains a wait of minutes, and each comes at most once a turn;
- ``info`` (Cognee gave Claude information or redirected its work): shown while
  fewer than ``MAX_COUNTED_LINES`` lines of the info and routine groups have been shown;
- ``routine``: shown while fewer than ``MAX_ROUTINE_LINES`` of them have been shown, so
  that the rest stays for info lines.

In the info and routine groups each type is shown once per turn, and a repetition
is only counted. The user does not see a line sent from inside a subagent, so such a
line waits, in a list kept for the session. A subagent can run in the background,
and then its hooks run after the Stop of the turn that started it: so the list is
emptied at the next Stop of the main conversation, whichever turn that ends. There
the Stop hook (``turn-summary.py``) calls ``close_turn_and_collect_lines``: the
waiting lines go through the budget of the turn that ends, and when a line was not
shown, one summary line gives the counts.

Every line, shown or not, goes to hook.log. The counts live in
``sessions/<id>/turn.json``, under a lock, since the hooks of one turn can run at the
same time. It keeps the last few turns apart, so that a line counted late for an
earlier turn never resets the current one. Without a ``prompt_id`` (an older Claude
Code) there is no budget, and a record that cannot be read or written never costs a
line: both show it.

The budget is on only with ``COGNEE_TURN_LINES=limit`` (SDK-2136). Without it every
line is shown, also a type already shown in the turn, and the summary line has
nothing left to tell. A line from a subagent still waits for the next Stop, where it
is shown. The lines are counted either way. With the budget on, each ``turn.line``
event says ``budget: limit``, so hook.log tells which lines the budget decided.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import _messages
from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _logfiles import append_event

#: Lines of the info and routine groups a turn shows.
MAX_COUNTED_LINES = 4
#: How many of them routine lines may use.
MAX_ROUTINE_LINES = 2
#: Only the value ``limit`` turns the budget on; otherwise every line is shown (SDK-2136).
TURN_LINES_ENV = "COGNEE_TURN_LINES"

PROBLEM, INFO, ROUTINE = "problem", "info", "routine"

#: Line type -> (group, what the summary calls one, what it calls several).
LINE_KINDS = {
    "problem": (PROBLEM, "problem", "problems"),
    "lessons_given": (INFO, "lesson given", "lessons given"),
    "lesson_for_file": (INFO, "lesson given for a file", "lessons given for files"),
    "lesson_applied": (INFO, "lesson applied", "lessons applied"),
    "lesson_learned": (INFO, "lesson learned", "lessons learned"),
    "search_answered": (
        INFO,
        "search answered from the code index",
        "searches answered from the code index",
    ),
    "map_sent": (INFO, "overview or file map sent", "overviews or file maps sent"),
    "memory_added": (INFO, "search given memory", "searches given memory"),
    "change_handed": (INFO, "change handed to a subagent", "changes handed to a subagent"),
    "edit_stopped": (INFO, "edit to shared code stopped", "edits to shared code stopped"),
    # The result of a check of a handed change is information, with a place among the
    # turn's four lines. ``check_approved`` below is the routine kind SDK-2022
    # declared, and its tests count it among the six routine ones: left as it is.
    "change_checked": (INFO, "change checked", "changes checked"),
    "review_passed": (INFO, "review passed", "reviews passed"),
    "review_problems": (PROBLEM, "review with problems", "reviews with problems"),
    "review_limit": (PROBLEM, "review at its time limit", "reviews at their time limit"),
    "review_incomplete": (PROBLEM, "review not finished", "reviews not finished"),
    "small_edit": (ROUTINE, "small edit", "small edits"),
    "check_approved": (ROUTINE, "check approved", "checks approved"),
    "read_skipped": (ROUTINE, "repeated read skipped", "repeated reads skipped"),
    "no_review": (ROUTINE, "review not needed", "reviews not needed"),
    "review_unknown": (ROUTINE, "review not possible", "reviews not possible"),
    "review_started": (PROBLEM, "review started", "reviews started"),
    "learning_started": (ROUTINE, "learning run started", "learning runs started"),
}

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_LINE_CAP = 4096
#: Turns the record keeps.
_TURNS_KEPT = 8
#: Lines from subagents the record keeps for the next Stop; the oldest go first.
_WAITING_KEPT = 200


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "_turn_lines", event, **detail)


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


def _change(session_id: str, change):
    """Run ``change(record)`` on the session's record under its lock, and save."""
    path = _path(session_id)
    with file_lock(path.with_name(path.name + ".lock"), timeout=0.5) as acquired:
        if not acquired:
            raise OSError("turn record is busy")
        record = _load(path)
        result = change(record)
        atomic_json(path, record)
    return result


def _find_or_start_turn(record: dict, prompt_id: str, *, start: bool = True):
    """This turn's counts in ``record``; a turn it does not know is started, or None."""
    turn = record["turns"].get(prompt_id)
    if turn is None and start:
        turn = {"shown": 0, "held": False, "types": {}}
        record["turns"][prompt_id] = turn
        order = [p for p in record.get("order") or [] if p in record["turns"]]
        order.append(prompt_id)
        for old in order[:-_TURNS_KEPT]:
            record["turns"].pop(old, None)
        record["order"] = order[-_TURNS_KEPT:]
    return turn


def _budget_is_on() -> bool:
    """Whether ``COGNEE_TURN_LINES=limit`` turns the budget on (shell or ``~/.cognee/.env``)."""
    from _env_file import load_env_file

    load_env_file()  # once per process: the setting may live in the env file
    return os.environ.get(TURN_LINES_ENV, "").strip().lower() == "limit"


def _count_and_decide(state: dict, kind: str, count: int, quote: str) -> str:
    """Whether the main conversation shows the line now: shown, repeated or held."""
    group = LINE_KINDS[kind][0]
    if group == PROBLEM:
        return "shown"
    entry = state["types"].setdefault(kind, {"count": 0, "shown": False})
    entry["count"] += count
    if not _budget_is_on():
        # Counted as with the budget, and never held: no summary line follows.
        entry["shown"] = True
        return "shown"
    limit = MAX_COUNTED_LINES if group == INFO else MAX_ROUTINE_LINES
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


def admit_chat_line(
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

    ``kind`` is a key of ``LINE_KINDS``. ``count`` is what the line adds to the summary (3
    for "gave Claude 3 lessons"). ``agent_id`` marks a line from inside a subagent,
    which waits for the next Stop of the main conversation. ``quote`` names the lesson
    of a ``lesson_applied`` line, for the summary.
    """
    if kind not in LINE_KINDS:
        raise ValueError("unknown line type: {!r}".format(kind))
    count = max(1, int(count))

    def change(record: dict) -> str:
        if agent_id:
            item = {"kind": kind, "line": line[:_LINE_CAP], "count": count, "quote": quote}
            record["waiting"] = [*(record.get("waiting") or []), item][-_WAITING_KEPT:]
            return "waiting"
        return _count_and_decide(_find_or_start_turn(record, prompt_id), kind, count, quote)

    decision = "shown"
    if session_id and prompt_id:
        try:
            decision = _change(session_id, change)
        except Exception as exc:
            decision = "shown"  # a broken record never costs a line
            _log("failed", error=str(exc)[:200])
    _log(
        "line",
        kind=kind,
        group=LINE_KINDS[kind][0],
        decision=decision,
        line=line[:_LINE_CAP],
        prompt_id=prompt_id,
        **({"agent_id": agent_id} if agent_id else {}),
        **({"budget": "limit"} if _budget_is_on() else {}),
    )
    return line if decision == "shown" else ""


def _summary(state: dict) -> str:
    parts = []
    applied = (state["types"].get("lesson_applied") or {}).get("count", 0)
    if state.get("applied"):
        more = " and {} more".format(applied - 1) if applied > 1 else ""
        parts.append("applied {}{}".format(_messages.shorten_quote(state["applied"]), more))
    for kind, (group, one, many) in LINE_KINDS.items():
        count = (state["types"].get(kind) or {}).get("count", 0)
        if group == PROBLEM or not count or (kind == "lesson_applied" and state.get("applied")):
            continue
        parts.append("{} {}".format(count, one if count == 1 else many))
    return _messages.line("this turn: " + ", ".join(parts)) if parts else ""


def close_turn_and_collect_lines(session_id: str, prompt_id: str) -> list:
    """The lines the Stop hook shows: waiting lines that fit, then the summary line.

    The waiting lines are the session's, from whichever turn started their subagent:
    they count in the turn that ends now, since this is where the user sees them.
    """
    if not (session_id and prompt_id) or not _path(session_id).is_file():
        return []

    def close(record: dict):
        waiting = [item for item in record.get("waiting") or [] if isinstance(item, dict)]
        state = _find_or_start_turn(record, prompt_id, start=bool(waiting))
        if state is None or (state.get("closed") and not waiting):
            return None
        ended_before = bool(state.get("closed"))
        released = []
        for item in waiting:
            kind = item.get("kind")
            if kind in LINE_KINDS:
                line = str(item.get("line") or "")
                decision = _count_and_decide(
                    state, kind, int(item.get("count") or 1), str(item.get("quote") or "")
                )
                released.append((kind, line, decision))
        record["waiting"] = []
        state["closed"] = True
        # A turn ends once. A Stop that comes again for it only tells of lines that
        # arrived since and were not shown.
        newly_held = any(decision != "shown" for _, _, decision in released)
        tell = state.get("held") and (newly_held or not ended_before)
        return released, (_summary(state) if tell else "")

    closed = _change(session_id, close)
    if closed is None:
        return []
    released, summary = closed
    shown = []
    budget_on = _budget_is_on()
    for kind, line, decision in released:
        _log(
            "line",
            kind=kind,
            group=LINE_KINDS[kind][0],
            decision=decision,
            line=line,
            prompt_id=prompt_id,
            released=True,
            **({"budget": "limit"} if budget_on else {}),
        )
        if decision == "shown":
            shown.append(line)
    if summary:
        _log("summary", line=summary, prompt_id=prompt_id)
        shown.append(summary)
    return shown
