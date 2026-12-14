"""What an edit did to the structure of the code (SDK-2026b).

Some damage is not in the lines an edit changed: a new import that closes a
dependency cycle, a call across a layer. enola sees it when it compares two indexes
(``diff_snapshot``): the one before a change and the one after it.

- ``wait_for_index_of_changed_code`` runs when an edit to code is recorded: that file, as it is
  now, is waited for.
- ``collect_structure_finding`` runs at the next hooks of the session, after each has recorded
  its own change and with the time it has left. Once the index holds a waited file,
  enola is asked what the new index added. A finding is given to Claude with that
  hook's output, and shown to the user as a problem, once.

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
import time
from pathlib import Path
from typing import NamedTuple

from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_REPORTED_KEPT = 50
#: With less time than this left, enola is not asked to compare two indexes: the
#: files stay waited for, and a later hook asks.
MIN_COMPARE_SECONDS = 1.0
#: How long, and for how many files, the index is waited for.
WAIT_SECONDS = 600
MAX_WAITED_FILES = 50
_TITLE = re.compile(r"^### \d+\. (?P<title>.+)$")
_COUNT = re.compile(r"^## Regressions introduced \((\d+)\)$", re.MULTILINE)
#: The modules of a cycle, up to the end of their sentence: a module's name has dots.
_CYCLE = re.compile(r"form a dependency cycle: (?P<cycle>.+?)\.(?: |$)")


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
        for key, empty in (("waiting", {}), ("reported", [])):
            state.setdefault(key, empty)
        result = change(state)
        atomic_json(path, state)
    return result


def wait_for_index_of_changed_code(session_id: str, root: str, changed: dict) -> None:
    """Wait for the index to hold ``changed``: ``{absolute path: hash of its content now}``."""
    if not (session_id and changed):
        return
    try:
        now = time.time()

        def change(state: dict) -> None:
            state["root"] = root
            state["waiting"].update({path: [content, now] for path, content in changed.items()})
            # A file the index never gets to hold (a folder enola skips, a file changed
            # again by something that is not recorded) is not waited for without end.
            fresh = {p: w for p, w in state["waiting"].items() if now - w[1] <= WAIT_SECONDS}
            newest = sorted(fresh, key=lambda path: fresh[path][1])[-MAX_WAITED_FILES:]
            state["waiting"] = {path: fresh[path] for path in newest}

        _change_state(session_id, change)
    except Exception as exc:
        _log("failed", step="note", error=str(exc)[:200])


def read_waited_files(session_id: str):
    """``(root, {path: hash})`` of the files waited for now, or None when there are none.

    Read by a hook before it records its own change: what is compared is the edits
    before this one, as the index is about to hold them. Costs no question.
    """
    try:
        if not session_id or not _find_state_path(session_id).exists():
            return None
        state = json.loads(_find_state_path(session_id).read_text(encoding="utf-8"))
        now, waiting = time.time(), state.get("waiting") or {}
        waited = {p: w[0] for p, w in waiting.items() if now - w[1] <= WAIT_SECONDS}
        return (str(state.get("root") or ""), waited) if state.get("root") and waited else None
    except Exception:
        return None


def _find_files_index_caught_up_with(root: str, waited: dict, seconds: float) -> list:
    """Those of the waited files the index now holds as they were when they were noted."""
    import _enola

    state = _enola.index_state(root, list(waited), seconds)
    return [path for path, content in waited.items() if state["hashes"].get(path) == content]


def _ask_what_newest_index_added(root: str, payload: dict, seconds: float):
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
        seconds=seconds,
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


def _build_finding(payload: dict, files: list, regressions: list) -> Finding:
    import _messages
    import _turn_lines

    names = sorted({os.path.basename(path) for path in files})
    edit = "the edit to " + names[0]
    if len(names) > 1:
        edit = "the edits to {} files".format(len(names))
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


def _stop_waiting_and_keep_new_regressions(
    session_id: str, compared: dict, regressions: list
) -> list:
    """Stop waiting for the ``compared`` files, and keep of ``regressions`` those not
    reported before. A file noted again since, with other content, is still waited for."""

    def change(state: dict) -> list:
        for path, content in compared.items():
            if (state["waiting"].get(path) or [None])[0] == content:
                state["waiting"].pop(path)
        known = set(state["reported"])
        new = [r for r in regressions if "{}: {}".format(*r) not in known]
        said = ["{}: {}".format(*r) for r in new]
        state["reported"] = [*state["reported"], *said][-_REPORTED_KEPT:]
        return new

    return _change_state(session_id, change)


def collect_structure_finding(payload: dict, waited, hook_end: float):
    """A ``Finding`` for what the newest index added to the structure, or None.

    For a hook that has already recorded its own change. ``waited`` is what
    ``read_waited_files`` gave before that record, and ``hook_end`` when the hook has
    to be done (``time.monotonic``): the comparison is extra work, and never takes the
    time of the record. Never raises.

    Only for the main conversation. A subagent that received the finding would be
    told to fix what it may not edit, and the finding is given once: Claude would never
    see it. A subagent's hook leaves the files waited for.

    Nothing is asked, and nothing forgotten, while no file is waited for, while the
    index does not hold one, or with too little time left. A comparison enola was
    given time for and did not answer is not asked again: with a slow enola, every
    later hook of the session would wait for it.
    """
    try:
        import _server_wait

        session_id = str(payload.get("session_id") or "")
        if payload.get("agent_id") or not (session_id and waited):
            return None
        if hook_end - time.monotonic() < MIN_COMPARE_SECONDS:
            return None
        root, files = waited
        seconds = min(hook_end - time.monotonic(), _server_wait.wait_seconds())
        indexed = _find_files_index_caught_up_with(root, files, seconds)
        seconds = min(hook_end - time.monotonic(), _server_wait.wait_seconds())
        if not indexed or seconds < MIN_COMPARE_SECONDS:
            return None  # still waited for: a later hook compares
        regressions = _ask_what_newest_index_added(root, payload, seconds)
        compared = {path: files[path] for path in indexed}
        new = _stop_waiting_and_keep_new_regressions(session_id, compared, regressions or [])
        if regressions is None:
            _log("failed", step="compare", error="no answer in time: not asked again")
            return None
        if not new:
            return None
        prompt_id = str(payload.get("prompt_id") or "")
        _log("finding", prompt_id=prompt_id, files=len(indexed), found=len(new))
        return _build_finding(payload, indexed, new)
    except Exception as exc:
        _log("failed", step="collect", error=str(exc)[:200])
        return None
