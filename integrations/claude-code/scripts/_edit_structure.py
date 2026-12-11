"""What an edit did to the structure of the code (SDK-2026b).

Some damage is not in the lines an edit changed: a new import that closes a
dependency cycle, a call across a layer. enola sees it when it compares two indexes
(``diff_snapshot``): the one before a change and the one after it.

- ``note_changed_code`` runs when an edit to code is recorded: that file, as it is
  now, is waited for.
- ``collect_findings`` runs at the next hooks of the session. Once the index holds a
  waited file, enola is asked what the new index added. A finding is given to Claude
  with that hook's output, and shown to the user as a problem, once.

The comparison is against the index just before the newest one, so it shows what the
latest edits added and nothing older. When several edits land in one new index they
are compared together; a finding of an edit whose index was replaced before any hook
ran again is not seen. enola finds cycles between modules (packages), not between two
files of one package.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import NamedTuple

from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_REPORTED_KEPT = 50
_TITLE = re.compile(r"^### \d+\. (?P<title>.+)$")
_COUNT = re.compile(r"^## Regressions introduced \((\d+)\)$", re.MULTILINE)
_CYCLE = re.compile(r"form a dependency cycle: (?P<cycle>[^.]+)\.")


class Regression(NamedTuple):
    """One finding the newest index added: its title, and enola's sentence about it."""

    title: str
    description: str


class Finding(NamedTuple):
    """What a hook does with new regressions: ``context`` for Claude, ``line`` for the user."""

    context: str
    line: str


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "_edit_structure", event, **detail)


def parse_regressions(text: str):
    """The regressions in ``diff_snapshot``'s answer (compact); None when it is not that."""
    count = _COUNT.search(text or "")
    if not (text or "").startswith("# Architecture diff") or not count:
        return None
    section = text[count.end() :].split("\n## ", 1)[0]
    found, title = [], ""
    for line in section.splitlines():
        match = _TITLE.match(line)
        if match:
            title = match["title"].strip()
        elif title and line.startswith("- ") and not line.startswith("- explainer:"):
            found.append(Regression(title, line[2:].strip()))
            title = ""
    return found if len(found) == int(count[1]) else None


def _find_state_path(session_id: str) -> Path:
    return session_dir(session_id) / "structure.json"


def _change_state(session_id: str, change):
    """Run ``change(state)`` on the session's waiting files and reported findings, under a lock."""
    path = _find_state_path(session_id)
    with file_lock(path.with_name(path.name + ".lock"), timeout=1.0) as acquired:
        if not acquired:
            raise OSError("structure record is busy")
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        state = state if isinstance(state, dict) else {}
        for key, empty in (("waiting", {}), ("reported", []), ("for_claude", [])):
            state.setdefault(key, empty)
        result = change(state)
        atomic_json(path, state)
    return result


def note_changed_code(session_id: str, root: str, changed: dict) -> None:
    """Wait for the index to hold ``changed``: ``{absolute path: hash of its content now}``."""
    if not (session_id and changed):
        return
    try:

        def change(state: dict) -> None:
            state["root"] = root
            state["waiting"].update(changed)

        _change_state(session_id, change)
    except Exception as exc:
        _log("failed", step="note", error=str(exc)[:200])


def _find_files_index_caught_up_with(root: str, waiting: dict) -> list:
    """Those of the waited files the index now holds as they were when they were noted."""
    import _enola

    state = _enola.index_state(root, list(waiting))
    return [path for path, content in waiting.items() if state["hashes"].get(path) == content]


def _ask_what_newest_index_added(root: str, payload: dict):
    """The regressions of the newest index against the one before it; None for no answer."""
    import _enola

    answer = _enola.ask_enola(
        root,
        "diff_snapshot",
        {"baseline": "previous", "output_mode": "compact"},
        session_id=str(payload.get("session_id") or ""),
        prompt_id=str(payload.get("prompt_id") or ""),
        agent_id=str(payload.get("agent_id") or ""),
        instead="the structure of this change was not compared",
    )
    if not answer.available or answer.is_error:
        return None
    return parse_regressions(answer.text)


def _describe_regression(regression: Regression) -> str:
    """A regression in a few words, for the user's line."""
    cycle = _CYCLE.search(regression.description)
    if cycle:
        return "added a dependency cycle: " + cycle["cycle"].strip().replace(" -> ", " → ")
    return "added a structural problem: " + regression.title


def _write_finding(payload: dict, files: list, regressions: list) -> Finding:
    import _messages
    import _turn_lines

    names = sorted({os.path.basename(path) for path in files})
    edit = (
        "the edit to " + names[0] if len(names) == 1 else "the edits to {} files".format(len(names))
    )
    more = "" if len(regressions) == 1 else " and {} more".format(len(regressions) - 1)
    line = _messages.line(
        "{} {}{}".format(edit, _describe_regression(regressions[0]), more), reason="sent to Claude"
    )
    listed = ["- {}: {}".format(r.title, r.description) for r in regressions]
    context = "\n".join(
        [
            _messages.header("this change added a problem to the structure of the code"),
            "The code index compared the code before and after {}:".format(edit),
            *listed,
            "Fix it, or say in your answer why it stays.",
        ]
    )
    shown = _turn_lines.admit_chat_line(
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
        "problem",
        line,
        agent_id=str(payload.get("agent_id") or ""),
    )
    return Finding(context, shown)


def _take_new_regressions(session_id: str, files: list, regressions: list) -> list:
    """Stop waiting for ``files``, and keep of ``regressions`` those not reported before."""

    def change(state: dict) -> list:
        for path in files:
            state["waiting"].pop(path, None)
        known = set(state["reported"])
        new = [r for r in regressions if "{}: {}".format(*r) not in known]
        state["reported"] = [*state["reported"], *("{}: {}".format(*r) for r in new)][
            -_REPORTED_KEPT:
        ]
        return new

    return _change_state(session_id, change)


def collect_findings(payload: dict):
    """A ``Finding`` for what the newest index added to the structure, or None.

    For any hook of a session with the edits area on. Asks nothing while no edit to
    code is waited for, or while the index does not hold one yet. Never raises.
    """
    try:
        session_id = str(payload.get("session_id") or "")
        if not session_id or not _find_state_path(session_id).exists():
            return None
        state = _change_state(
            session_id, lambda s: {"root": s.get("root"), "waiting": dict(s["waiting"])}
        )
        root, waiting = str(state["root"] or ""), state["waiting"]
        if not root or not waiting:
            return None
        files = _find_files_index_caught_up_with(root, waiting)
        if not files:
            return None
        regressions = _ask_what_newest_index_added(root, payload)
        if regressions is None:
            return None  # no answer: the files stay waited for, and the next hook asks again
        new = _take_new_regressions(session_id, files, regressions)
        if not new:
            return None
        _log(
            "finding",
            prompt_id=str(payload.get("prompt_id") or ""),
            files=len(files),
            found=len(new),
        )
        return _write_finding(payload, files, new)
    except Exception as exc:
        _log("failed", step="collect", error=str(exc)[:200])
        return None
