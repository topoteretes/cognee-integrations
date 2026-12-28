"""Whether an edit changes code that another file uses (SDK-2026a).

``classify_change`` asks enola two things about one file's change: which symbols the
changed lines belong to (``locate`` with the change's diff), and who uses each of
them directly (``impact_analysis`` at depth 1). From the answers it gives one of
three verdicts:

- ``trivial``: every changed symbol was asked about, and none has a user in
  another file; or the change created the file (``NEW_FILE``), and enola is not asked;
- ``nontrivial``: one of them has, with those files;
- ``unknown``, with a reason: enola could not say. Never trivial by default.

A large change is asked about up to ``MAX_SYMBOLS_ASKED`` symbols, the public ones
of the module first (SDK-2161): one of them with a user elsewhere is enough for
``nontrivial``. The questions go in groups, and no further group is asked once one
answer has settled that, or when the hook's time would not hold it: the symbols not
asked about leave a change that is otherwise trivial ``unknown`` (``too_many_symbols``).

enola places a diff's lines in the index it holds, so the caller says which side of
the diff that index has (``old`` for the file before the edit, ``new`` after it) and
asks only when it has one of them. Against any other content the same question names
the wrong symbols, without an error.
"""

from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

TRIVIAL, NONTRIVIAL, UNKNOWN = "trivial", "nontrivial", "unknown"
#: How many of an edit's changed symbols are asked about (``choose_symbols_to_ask``). An
#: edit that changes more is non-trivial when one of those has a user in another file;
#: otherwise it stays unknown (``too_many_symbols``): the others were not asked about.
#: On cognee's repository (4,045 Python files) 64 questions took 434 ms, 8 took 58 ms,
#: within the hook's 2 s.
MAX_SYMBOLS_ASKED = 64
#: How many "who uses this" questions are sent at once: a group, whose answers are read
#: before the next group is sent.
_QUESTIONS_AT_ONCE = 8
#: How many users enola lists for one symbol. One in another file is enough.
_MAX_USERS = 200
#: The folder of the check scripts Cognee's subagents write (``_adhoc.ADHOC``). enola
#: indexes them as any other file, and a script that tests a function is not code
#: that depends on it.
_CHECK_SCRIPTS = ".cognee/adhoc/"
_USER = re.compile(r"^- (?P<name>.+?) \((?P<kind>\w+)\) — (?P<file>.+?)(?::\d+)?$")


#: How much of an answer that could not be read is logged, from its first line.
ANSWER_START_CHARS = 80
#: How much of that line a verdict keeps. Secrets are masked on the line before it is
#: cut to ``ANSWER_START_CHARS``, so that no secret is cut short of its pattern.
_ANSWER_LINE_CHARS = 1000


class Verdict(NamedTuple):
    """``users`` are the other files that use what changed. ``symbols`` are the symbols
    that changed; for a non-trivial verdict, those of them that other files use.
    ``answer_start``, for ``enola_unparseable``, is the first line of the answer that
    could not be read (``_read_answer_start``), so the log says what enola wrote instead."""

    verdict: str
    reason: str = ""
    users: tuple = ()
    symbols: tuple = ()
    answer_start: str = ""


def _read_answer_start(text) -> str:
    """The first line of an answer that could not be read, at most ``_ANSWER_LINE_CHARS``."""
    return str(text or "").lstrip().split("\n", 1)[0][:_ANSWER_LINE_CHARS]


class ChangedSymbols(NamedTuple):
    """What ``locate`` says a diff touches. ``indexed`` is false for a file enola has
    no code of (not a language it reads, or not in its index)."""

    names: tuple
    indexed: bool


class DirectUsers(NamedTuple):
    """The files of a symbol's direct users. ``complete`` is false when enola cut its list."""

    files: tuple
    complete: bool


#: The reason of an edit the index had neither side of: the end of the turn settles it.
INDEX_BEHIND = "index_behind"
#: The reason of an edit to a file enola has no code of: a language it does not read,
#: or a file its index leaves out (test files, among others). No build will add it.
NOT_INDEXED = "not_indexed"
#: The reason of an edit that changed more symbols than are asked about, none of which
#: has a user elsewhere: the others were not asked about. The review takes it (SDK-2161).
TOO_MANY_SYMBOLS = "too_many_symbols"
#: The reason of the trivial verdict of a file the change created: no file can use
#: code that was not there. What uses it later was written after it, in view of it.
NEW_FILE = "new_file"


def find_side_index_holds(state: dict, path: str, before_hash, after_hash) -> str:
    """Which side of a change the index holds, by content: ``old``, ``new``, or "".

    ``state`` is ``_enola.index_state``'s answer; the hashes are those of the file
    before and after the change (None for a side that does not exist or is not known).
    """
    held = (state.get("hashes") or {}).get(path)
    if held and held == after_hash:
        return "new"
    return "old" if held and held == before_hash else ""


def read_changed_at(path: str):
    """When the file last changed, or came to be at its path; None for no such file.

    The later of its modification and status-change times: a command that moves or
    copies a file (``mv``, ``git mv``, ``cp -p``) keeps its old modification time. On
    Linux and macOS it still sets the other one to now, which nothing can set back.
    On Windows ``st_ctime`` is the creation time, which a move keeps.
    """
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return max(stat.st_mtime, stat.st_ctime)


def is_left_out_of_index(state: dict, path: str, changed_at) -> bool:
    """Whether the index leaves ``path`` out, rather than being behind it.

    ``state`` is ``_enola.index_state``'s answer and ``changed_at`` when the file last
    changed. True when the index holds no content of the file although its build
    started after that change and has finished: enola left the file out (it leaves out
    test files, among others), and no later build will add it. False while a build
    runs or is asked for, after a failed one, and when the server does not say when
    its build started: the index may still catch up then.

    A file a command moved keeps its old modification time, so ``changed_at`` must come
    from ``read_changed_at``. That tells such a file apart on Linux and macOS only: on
    Windows a move keeps every time the rule reads. There a moved file is still waited
    for, but only because the hook that recorded the move asked for a new build
    (``refreshing``). If that request is lost, the file can be taken for one the
    index leaves out.
    """
    if (state.get("hashes") or {}).get(path):
        return False
    if state.get("refreshing") or state.get("last_error"):
        return False
    indexed_at = state.get("indexed_at")
    if not isinstance(indexed_at, (int, float)) or changed_at is None:
        return False
    return indexed_at > changed_at


def explain_missing_side(
    state: dict, path: str = "", created: bool = False, changed_at=None
) -> Verdict:
    """The verdict of a change to ``path`` when the index holds neither side of it.

    - enola cannot be asked: unknown (``enola_unavailable``).
    - The change created the file, and the index holds no content of it: trivial
      (``NEW_FILE``). A path that was removed and written again still has its earlier
      content in the index until the next build, and is behind like any other.
    - The index leaves the file out (``is_left_out_of_index``): ``NOT_INDEXED``.
      ``changed_at`` is when the file last changed before this change, kept by the
      hook before it. The last build is then one that saw the file and took no code
      of it, which holds while no other build runs or is asked for; the end of the
      turn settles the rest.
    - Otherwise the index is behind.
    """
    held = state.get("hashes") or {}
    if state.get("last_error") and not any(held.values()):
        return Verdict(UNKNOWN, "enola_unavailable")
    if created:
        return Verdict(UNKNOWN, INDEX_BEHIND) if held.get(path) else Verdict(TRIVIAL, NEW_FILE)
    if path and is_left_out_of_index(state, path, changed_at):
        return Verdict(UNKNOWN, NOT_INDEXED)
    return Verdict(UNKNOWN, INDEX_BEHIND)


def parse_changed_symbols(text: str):
    """The symbols a diff touches, from the JSON ``locate`` answers; None when it is not that."""
    try:
        files = json.loads(text)["diff"]["files"]
    except (ValueError, KeyError, TypeError):
        return None
    if files is None:
        return ChangedSymbols((), False)  # the diff's file is not on this side at all
    if not isinstance(files, list) or not all(isinstance(each, dict) for each in files):
        return None
    names = []
    for entry in files:
        for symbol in entry.get("symbols") or []:
            name = symbol.get("name") if isinstance(symbol, dict) else None
            if not isinstance(name, str) or not name:
                return None
            names.append(name)
    indexed = all(entry.get("match") != "no_file" for entry in files)
    return ChangedSymbols(tuple(dict.fromkeys(names)), indexed)


def parse_direct_users(text: str):
    """The files of the users ``impact_analysis`` (compact) lists; None when it is not that."""
    lines = (text or "").splitlines()
    if not lines or not lines[0].startswith("# Impact: "):
        return None
    if "No dependents found." in lines:
        return DirectUsers((), True)
    users = [match for match in map(_USER.match, lines) if match]
    if not users:
        return None
    files = tuple(dict.fromkeys(match["file"] for match in users))
    return DirectUsers(files, "truncated" not in lines[-1])


def _explain_missing_answer(questions) -> Verdict:
    """Why enola gave no answer: it cannot serve this checkout, or it was late."""
    import _enola

    paused = _enola.was_unavailable_lately(questions.checkout)
    return Verdict(UNKNOWN, "enola_unavailable" if paused else "enola_no_answer")


#: ``_ask_who_uses``'s result when enola gave no answer at all: late, or unavailable.
_NO_ANSWER = object()


class _Unread(NamedTuple):
    """``_ask_who_uses``'s result for an answer that is not a list of users."""

    start: str


def _ask_who_uses(questions, name: str):
    """A symbol's direct users; ``_Unread`` when enola's answer is not a list of them,
    and ``_NO_ANSWER`` when enola gave no answer."""
    answer = questions.ask(
        "impact_analysis",
        {"target": name, "max_depth": 1, "max_nodes": _MAX_USERS, "output_mode": "compact"},
    )
    if not answer.available:
        return _NO_ANSWER
    users = None if answer.is_error else parse_direct_users(answer.text)
    return _Unread(_read_answer_start(answer.text)) if users is None else users


def _is_other_code(file: str, rel_path: str) -> bool:
    """Whether ``file`` is a user that counts: not the edited file, not a check script."""
    return file != rel_path and _CHECK_SCRIPTS not in "/" + file.replace("\\", "/")


def _used_elsewhere(answer, rel_path: str) -> list:
    """The files other than ``rel_path`` that an answer names as users."""
    if not isinstance(answer, DirectUsers):
        return []
    return [file for file in answer.files if _is_other_code(file, rel_path)]


def _seconds_left(questions) -> float | None:
    """What is left of the questions' time; None when they have no limit."""
    deadline = getattr(questions, "deadline", None)
    if deadline is None:
        return None
    import _server_wait

    return _server_wait.seconds_left(deadline)


def _ask_in_groups(questions, rel_path: str, names: tuple) -> tuple:
    """``(asked, answers)``: who uses each of ``names``, asked ``_QUESTIONS_AT_ONCE``
    at a time. No group is sent after one whose answers name a user in another file,
    nor when the time left is shorter than the last group took: a late answer is no
    answer, and stops the questions about the checkout for a while."""
    asked, answers, took = (), [], 0.0
    with ThreadPoolExecutor(max_workers=min(len(names), _QUESTIONS_AT_ONCE)) as pool:
        for start in range(0, len(names), _QUESTIONS_AT_ONCE):
            left = _seconds_left(questions)
            if asked and left is not None and took > left:
                break
            group = names[start : start + _QUESTIONS_AT_ONCE]
            began = time.monotonic()
            found = list(pool.map(lambda name: _ask_who_uses(questions, name), group))
            took = time.monotonic() - began
            asked, answers = asked + group, answers + found
            if any(_used_elsewhere(answer, rel_path) for answer in found):
                break
    return asked, answers


def _build_verdict_from_users(questions, rel_path: str, names: tuple) -> Verdict:
    """The verdict for the changed symbols ``names`` of the file ``rel_path``. A
    trivial one names the symbols asked about, which may be fewer (``_ask_in_groups``).

    Whether enola answered is told from the answers themselves. An error enola
    returns is an answer, which is not a list of users (``enola_unparseable``).
    """
    names, answers = _ask_in_groups(questions, rel_path, names)
    listed = [answer for answer in answers if isinstance(answer, DirectUsers)]
    used, users = [], []
    for name, answer in zip(names, answers):
        elsewhere = _used_elsewhere(answer, rel_path)
        if elsewhere:
            used.append(name)
            users.extend(elsewhere)
    if users:
        # The symbols named are those other files use, not every symbol that changed.
        return Verdict(NONTRIVIAL, "", tuple(dict.fromkeys(users)), tuple(used))
    if any(answer is _NO_ANSWER for answer in answers):
        return _explain_missing_answer(questions)._replace(symbols=names)
    if len(listed) < len(names) or not all(answer.complete for answer in listed):
        unread = [answer.start for answer in answers if isinstance(answer, _Unread)]
        start = unread[0] if unread else ""  # a list enola cut has no text to show
        return Verdict(UNKNOWN, "enola_unparseable", symbols=names, answer_start=start)
    return Verdict(TRIVIAL, "", symbols=names)


def classify_change(questions, rel_path: str, diff: str, side: str) -> Verdict:
    """The verdict for one file's change, asked through ``questions`` under their limit.

    ``diff`` is the change as a unified diff with ``rel_path`` as enola names the
    file, and ``side`` the side of it the index holds: ``old`` or ``new``.
    """
    located = questions.ask("locate", {"diff": diff, "side": side})
    if not located.available:
        return _explain_missing_answer(questions)
    changed = None if located.is_error else parse_changed_symbols(located.text)
    if changed is None:
        return Verdict(UNKNOWN, "enola_unparseable", answer_start=_read_answer_start(located.text))
    if not changed.indexed:
        return Verdict(UNKNOWN, NOT_INDEXED)
    if not changed.names:
        # Lines outside every function and class (an import, a constant): enola
        # does not say who uses those.
        return Verdict(UNKNOWN, "outside_symbols")
    verdict = _build_verdict_from_users(questions, rel_path, choose_symbols_to_ask(changed.names))
    if verdict.verdict == TRIVIAL and len(verdict.symbols) < len(changed.names):
        # None of those asked about has a user elsewhere, and the others were not asked.
        return Verdict(UNKNOWN, TOO_MANY_SYMBOLS, symbols=changed.names)
    return verdict


def _symbol_parts(name: str) -> list:
    """A symbol's names inside its module: ``app/queue.UploadQueue.drain`` gives
    ``["UploadQueue", "drain"]``."""
    return name.rsplit("/", 1)[-1].split(".")[1:]


def _is_private(name: str) -> bool:
    """Whether the symbol or what holds it is marked private: ``_backoff`` and
    ``_Cache.get``, not ``__init__``."""
    return any(
        part.startswith("_") and not (part.startswith("__") and part.endswith("__"))
        for part in _symbol_parts(name)
    )


def choose_symbols_to_ask(names: tuple) -> tuple:
    """The changed symbols to ask "who uses this" about: all of them, or, past
    ``MAX_SYMBOLS_ASKED``, that many, in the order other files most likely use them:
    public classes and functions of the module, then public members, then private
    ones (tests use those). One user elsewhere makes the edit non-trivial."""
    if len(names) <= MAX_SYMBOLS_ASKED:
        return names
    ordered = sorted(names, key=lambda name: (_is_private(name), len(_symbol_parts(name))))
    return tuple(ordered[:MAX_SYMBOLS_ASKED])
