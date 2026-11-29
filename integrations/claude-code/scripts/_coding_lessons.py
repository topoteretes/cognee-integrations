#!/usr/bin/env python3
"""Lessons while the agent works (coding memory, Claude Code).

``_coding_memory`` gives one lessons block on the first prompt. This module adds
the two lists shown during the session, from the same lessons and the same
ranking (``_coding_memory.select_lessons``):

* ``at_session_start``: up to ten lessons of the project with no query, so the
  newest ``test-baseline``, the two newest pitfalls, then the newest lessons.
  The project's open items (``_worklist``) follow the list, from the same read.
* ``for_prompt``: up to five lessons relevant to one prompt. A lesson is
  relevant when the server's lesson recall for the prompt returns it (the
  recall ``build_block`` uses) and it shares a word with the prompt
  (``shares_a_term``): the recall returns its nearest lessons whatever the
  distance and reports no score, so on its own it would list a lesson for
  every prompt.

* ``for_file``: the lessons that name one file (in their files or stamped
  symbols), for the Read hook to print with the file's code-graph map. No
  request once the session has read the project's lessons.

Where the lessons come from (``_project_lessons``): a server with
``coding_memory_v1`` gives them in one request (``_coding_read``), which the
session start and each prompt refresh and a file read reuses. A server without
it is read through the dataset listing, where the session-start list and a
file's lessons use only lessons whose text is already in the lesson cache
(with a cold cache there is no list, and the first prompt's block covers the
session).

A lesson is printed in full once per session (the injection ledger remembers
which, and forgets with the context at a compaction or ``/clear``). When it is
relevant again it is one reference line: its first sentence and "shown earlier".

Every function fails quiet: no list, one line in ``hook.log``.
"""

from __future__ import annotations

import os
import re
import time

import _coding_memory
import _coding_read
from _plugin_common import hook_log

MAX_LESSONS = 5
#: Lessons in the session-start list, and the characters their lines may take in
#: the model's context. The list is the session's first view of the project, so
#: it is longer than a prompt's list.
START_MAX_LESSONS = 10
START_LINES_CAP = 3600
#: Seconds SessionStart may spend on its list and the open items (one request).
START_BUDGET_SECONDS = 3.0
#: Characters of a lesson's first sentence in a "shown earlier" line.
REFERENCE_CHARS = 100
PROMPT_TITLE = "=== Lessons for this prompt (Cognee) ==="
SHOWN_EARLIER = "(shown earlier)"
_UNBOUNDED = 10**9
#: Terms match when equal or when they share this many leading characters.
_SHARED_PREFIX = 5
_TERM_RE = re.compile(r"[A-Za-z][a-z0-9]+|[A-Z0-9]{2,}")
_STOPWORDS = frozenset(
    "the and for with that this from have has had are was were not but you your can how why "
    "what when where which who does did should would could into use used using please make "
    "need want about there their then than also all any get set add fix new run let its out "
    "will just like some more most here very been being they them these those our was now "
    "one two see show tell give take look still only over under after before".split()
)


def terms(text: str) -> set:
    """The content words of ``text``: runs of letters and digits (``snake_case``,
    paths and ``camelCase`` split), lower case, three or more characters, no stopwords."""
    found = {match.group(0).lower() for match in _TERM_RE.finditer(str(text or ""))}
    return {term for term in found if len(term) >= 3 and term not in _STOPWORDS}


def shares_a_term(prompt_terms: set, lesson: dict) -> bool:
    """True when the prompt and the lesson (statement, files, symbols, state key)
    have a content word in common, or two that start with the same five characters."""
    symbols = " ".join(str(s.get("name") or "") for s in lesson.get("symbols") or [])
    files = " ".join(str(f) for f in lesson.get("files") or [])
    lesson_terms = terms(" ".join([str(lesson.get("body") or ""), files, symbols]))
    lesson_terms |= terms(str(lesson.get("state_key") or ""))
    if prompt_terms & lesson_terms:
        return True
    stems = {term[:_SHARED_PREFIX] for term in lesson_terms if len(term) >= _SHARED_PREFIX}
    return any(
        len(term) >= _SHARED_PREFIX and term[:_SHARED_PREFIX] in stems for term in prompt_terms
    )


def ranked(lessons: list, recalled: list) -> list:
    """``select_lessons``' order over every lesson: the one ranking path, with
    its size budgets lifted (the callers cut to ``MAX_LESSONS``)."""
    return _coding_memory.select_lessons(lessons, recalled, budget=_UNBOUNDED, lines_cap=_UNBOUNDED)


def relevant(lessons: list, recalled: list, prompt: str) -> list:
    """The lessons of ``ranked`` that the recall returned and that share a term
    with the prompt, at most ``MAX_LESSONS``."""
    recalled_keys = {
        _coding_memory._match_key(_coding_memory._passage_body(passage)) for passage in recalled
    }
    prompt_terms = terms(prompt)
    chosen = [
        lesson
        for lesson in ranked(lessons, recalled)
        if _coding_memory._match_key(lesson["body"]) in recalled_keys
        and shares_a_term(prompt_terms, lesson)
    ]
    return chosen[:MAX_LESSONS]


def _flat(body: str) -> str:
    return " ".join(str(body or "").split())


def first_sentence(body: str, cap: int = REFERENCE_CHARS) -> str:
    text = _flat(body)
    match = re.search(r"[.!?](?=\s)", text)
    text = text[: match.end()] if match else text
    return text if len(text) <= cap else text[: cap - 1].rstrip() + "…"


def reference_line(lesson: dict) -> str:
    return "- %s %s" % (first_sentence(lesson.get("body")), SHOWN_EARLIER)


def already_shown(lesson: dict, shown: dict) -> bool:
    """Whether the session's context already holds the lesson in full: listed by
    this module (by id), or a line of the first-prompt block (by its opening)."""
    if str(lesson.get("data_id") or "") in shown.get("ids", []):
        return True
    opening = "- " + _flat(lesson.get("body"))[: _coding_memory.RECALL_MATCH_PREFIX]
    return any(line.startswith(opening) for line in shown.get("lines", []))


def _shown(session_key: str) -> dict:
    try:
        from _injection_ledger import lessons_shown

        return lessons_shown(session_key)
    except Exception:
        return {"ids": [], "lines": [], "at_start": False}


def start_list_shown(session_key: str) -> bool:
    return bool(session_key) and _shown(session_key)["at_start"]


def mark_shown(session_key: str, lessons=(), block: str = "", at_start: bool = False) -> None:
    """Remember what was printed in full: listed lessons, or a delivered block's lines."""
    if not session_key:
        return
    try:
        from _injection_ledger import mark_lessons_shown

        mark_lessons_shown(
            session_key,
            ids=[str(lesson.get("data_id") or "") for lesson in lessons if lesson.get("data_id")],
            lines=[line for line in str(block or "").splitlines() if line.startswith("- ")],
            at_start=at_start,
        )
    except Exception as exc:
        hook_log("coding_lessons_mark_failed", {"error": str(exc)[:200]})


def _project_lessons(
    cwd: str, deadline: float, max_fetches: int | None, *, kept: bool = False
) -> tuple:
    """``(dataset, dataset id, lessons)`` of the session's project. ``kept`` takes
    the answer this session already read, without a request, when there is one.
    ``max_fetches`` bounds the downloads of the listing path (0: the cache only)."""
    session_id, dataset = _coding_memory._session()
    if not dataset:
        return "", "", []
    project = _coding_memory.project_scope(dataset, session_id, cwd)
    held = _coding_read.stored(dataset, project) if kept else None
    if held is not None:
        return dataset, held["dataset_id"], held["lessons"]
    kwargs = {} if max_fetches is None else {"max_fetches": max_fetches}
    dataset_id, lessons = _coding_memory.list_lessons(dataset, project, deadline, **kwargs)
    return dataset, dataset_id, lessons


def _line_for(cwd: str, lessons: list, deadline: float):
    """``(line_for, root)``: lines with their git tags, the stamped symbols of
    ``lessons`` compared with the code graph first (one bounded call), as the block does."""
    root = _coding_memory.git_root(cwd)
    in_git = bool(root)
    root = root or cwd
    stamps = _coding_memory._stamps()
    if in_git and lessons and stamps is not None:
        stamps.mark_changed(lessons, root, _coding_memory._remaining(deadline))
    return _coding_memory._line_maker(root, in_git)


def at_session_start(session_key: str, cwd: str, budget: float = START_BUDGET_SECONDS) -> dict:
    """``{"context", "message", "shown", "total", "open_items"}`` for SessionStart,
    or {} when there is nothing to say (no lessons and no open items, a server
    that did not answer).

    ``context`` is for the model: whole statements with their git tags, then the
    project's open items (``_worklist``). ``message`` is the user's copy: one
    short line per lesson and per item.
    """
    if not _coding_memory.server_supported():
        return {}
    deadline = time.monotonic() + budget
    listed = _start_lessons(session_key, cwd, deadline)
    import _worklist

    work = _worklist.at_start(cwd, deadline)
    if not work:
        return listed
    # Once per context, like the lessons: a resumed session still holds the items.
    mark_shown(session_key, at_start=True)
    return {
        "context": "\n\n".join(part for part in (listed.get("context"), work["context"]) if part),
        "message": "\n\n".join(part for part in (listed.get("message"), work["message"]) if part),
        "shown": listed.get("shown", 0),
        "total": listed.get("total", 0),
        "open_items": work["items"],
    }


def _start_lessons(session_key: str, cwd: str, deadline: float) -> dict:
    """The lessons part of ``at_session_start``: ``{"context", "message", "shown",
    "total"}``, or {} without lessons."""
    try:
        dataset, _, lessons = _project_lessons(cwd, deadline, 0)
        if not lessons:
            hook_log("coding_start_lessons", {"shown": 0, "cached": 0})
            return {}
        # No query: after the baseline and the pitfalls, the newest lessons.
        candidates = ranked(lessons, [lesson["body"] for lesson in lessons])[:START_MAX_LESSONS]
        line_for = _line_for(cwd, candidates, deadline)
        # A lesson whose line no longer fits is left out with its line, so the
        # two lists stay paired.
        chosen, lines, used = [], [], 0
        for lesson in candidates:
            line = line_for(lesson)
            if used + len(line) + 1 > START_LINES_CAP:
                continue
            chosen.append(lesson)
            lines.append(line)
            used += len(line) + 1
        if not lines:
            return {}
        head = (
            "Cognee lessons for this project (%d of %d, from earlier sessions in the %s dataset)"
            % (len(lines), len(lessons), dataset)
        )
        count = (
            "%d" % len(lines)
            if len(lines) == len(lessons)
            else "%d of %d" % (len(lines), len(lessons))
        )
        title = "Cognee: %s %s for this project" % (
            count,
            "lesson" if len(lessons) == 1 else "lessons",
        )
        short = [_message_line(lesson, line) for lesson, line in zip(chosen, lines)]
        mark_shown(session_key, chosen, at_start=True)
        hook_log(
            "coding_start_lessons",
            {"shown": len(lines), "cached": len(lessons), "lessons": _ids(chosen)},
        )
        return {
            "context": "\n".join([head + ". Check them before exploring:", *lines]),
            "message": "\n".join([title, *short]),
            "shown": len(lines),
            "total": len(lessons),
        }
    except _coding_read.ReadFailed:
        return {}
    except Exception as exc:
        hook_log("coding_start_lessons_failed", {"error": str(exc)[:200]})
        return {}


def _message_line(lesson: dict, line: str) -> str:
    """The user's line for a lesson: its first sentence, and the tag's markers
    (``changed since``, ``no longer exists``) without the session and commit."""
    tag = line[len("- " + _flat(lesson.get("body"))) :].strip()
    markers = "; ".join(tag.strip("()").split("; ")[1:])
    text = "- " + first_sentence(lesson.get("body"))
    return "%s (%s)" % (text, markers) if markers else text


def _ids(lessons: list) -> list:
    """The stored document ids of these lessons, for the event log."""
    return [str(lesson.get("data_id") or "") for lesson in lessons if lesson.get("data_id")]


def for_prompt(session_key: str, prompt: str, cwd: str, deadline: float) -> list:
    """The prompt's lessons as ``{"lesson", "line", "full"}``, most relevant first.

    ``full`` lines carry the statement and its markers; a lesson the session
    already holds is a reference line. [] when no lesson is relevant.
    """
    if not prompt.strip() or not _coding_memory.server_supported():
        return []
    deadline = min(deadline, time.monotonic() + _coding_memory.DELIVERY_BUDGET_SECONDS)
    try:
        dataset, dataset_id, lessons = _project_lessons(cwd, deadline, None)
        if not lessons:
            return []
        recalled = _coding_memory.recall_passages(prompt, dataset, dataset_id, deadline)
        chosen = relevant(lessons, recalled, prompt)
        shown = _shown(session_key)
        new = [lesson for lesson in chosen if not already_shown(lesson, shown)]
        line_for = _line_for(cwd, new, deadline) if new else None
        if chosen:
            # Ids only, like the session-start list: a log line names which lessons
            # were offered, never their text.
            hook_log(
                "coding_prompt_lessons",
                {"shown": len(chosen), "full": len(new), "lessons": _ids(chosen)},
            )
        return [
            {"lesson": lesson, "line": line_for(lesson), "full": True}
            if any(lesson is item for item in new)
            else {"lesson": lesson, "line": reference_line(lesson), "full": False}
            for lesson in chosen
        ]
    except _coding_read.ReadFailed:
        return []
    except Exception as exc:
        hook_log("coding_prompt_lessons_failed", {"error": str(exc)[:200]})
        return []


def _names_file(name: str, rel: str) -> bool:
    """Whether a lesson's file name means ``rel`` (a path from the repository
    root): the path or its tail (``store.py``), or the module form the
    distillation also writes (``inventory.store``)."""
    name = str(name or "").strip()
    if not name:
        return False
    if _coding_memory._match(name, [rel]):
        return True
    module = rel.rsplit(".", 1)[0].replace("/", ".").lower()
    lowered = name.lower()
    return "/" not in lowered and (module == lowered or module.endswith("." + lowered))


def symbols_in_file(lesson: dict, rel: str):
    """The names of the lesson's stamped symbols that live in ``rel``; None when
    the lesson names neither the file nor a symbol in it."""
    names = []
    for symbol in lesson.get("symbols") or []:
        if _names_file(symbol.get("file"), rel) and symbol.get("name"):
            names.append(str(symbol["name"]).rsplit(".", 1)[-1])
    if names or any(_names_file(name, rel) for name in lesson.get("files") or []):
        return sorted(set(names))
    return None


def for_file(session_key: str, cwd: str, file_path: str, deadline: float) -> dict:
    """``{"lines", "more"}`` for a file about to be read: its lessons, at most
    ``MAX_LESSONS`` lines (``more`` counts the rest), each opened with the
    symbols it is about. A lesson the session already holds is a reference line.

    The lessons are the ones this session already read (no request); a session
    that has read none yet reads them here. The file rule is applied here, on
    all of them. {} when the file is outside a git repository or no lesson names it. The
    caller checks that coding memory is on.
    """
    if not _coding_memory.server_supported():
        return {}
    try:
        root = _coding_memory.git_root(cwd) or _coding_memory.git_root(os.path.dirname(file_path))
        if not root:
            return {}
        rel = os.path.relpath(os.path.realpath(file_path), os.path.realpath(root))
        rel = rel.replace(os.sep, "/")
        if rel.startswith(".."):
            return {}
        _, _, lessons = _project_lessons(root, deadline, 0, kept=True)
        about = []
        for lesson in ranked(lessons, [lesson["body"] for lesson in lessons]):
            names = symbols_in_file(lesson, rel)
            if names is not None:
                about.append((lesson, names))
        if not about:
            return {}
        chosen = about[:MAX_LESSONS]
        shown = _shown(session_key)
        new = [lesson for lesson, _ in chosen if not already_shown(lesson, shown)]
        line_for = _line_for(root, new, deadline) if new else None
        lines = []
        for lesson, names in chosen:
            full = any(lesson is item for item in new)
            line = line_for(lesson) if full else reference_line(lesson)
            lines.append("- [%s] %s" % (", ".join(names), line[2:]) if names else line)
        mark_shown(session_key, new)
        hook_log(
            "coding_file_lessons",
            {
                "file": rel,
                "shown": len(chosen),
                "full": len(new),
                "more": len(about) - len(chosen),
                "lessons": _ids([lesson for lesson, _ in chosen]),
            },
        )
        return {"lines": lines, "more": len(about) - len(chosen)}
    except _coding_read.ReadFailed:
        return {}
    except Exception as exc:
        hook_log("coding_file_lessons_failed", {"error": str(exc)[:200]})
        return {}


def is_lesson_passage(passage: str) -> bool:
    """A recalled passage that is a lesson document (its ``Lesson-Type`` header,
    below an optional mark and ``source:`` lines): lessons reach the prompt
    through the list, not the recall section."""
    return any(
        line.strip().startswith("Lesson-Type:") for line in str(passage or "").splitlines()[:12]
    )
