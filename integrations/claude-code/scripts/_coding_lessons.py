"""Lessons at the moments they matter, and shown to the user (SDK-2027).

A lesson is a short statement about a project that Cognee learned in an earlier
session. With coding memory on, Claude gets lessons at three moments, each from
the server's lessons request (``POST /api/v1/datasets/{id}/lessons``, cognee
SDK-2023, capability ``coding_lessons_v1``):

* **Session start**: up to ``START_LIMIT`` lessons of the project and the to-do
  items earlier sessions on this branch left open. A new conversation (a fresh
  start or ``/clear``) has asked nothing yet, so its first prompt gives them,
  nearest to that prompt first (``for_prompt``). A resumed or compacted one gets
  them at SessionStart (``at_start``), the most used first; so does any session
  whose SessionStart could not ask the server, at its first prompt.
  The project's lessons are read from the session's dataset and, while recall is
  auto, from the other datasets a learning run of the project was sent to on this
  machine (``note_learning_dataset``): a session that had switched datasets learned
  them there.
* **Each prompt** (``for_prompt``): the project's lessons near the prompt. While
  the project has no lessons of its own, lessons of the user's other projects
  that name no code, from the datasets recall may read.
* **The first read of a file in a context** (``for_file``): the lessons stamped
  on that file, with what happened to the code since (``status_note``). A
  server that names the files with a stamped lesson (``stampedFiles``, cognee
  #7313) is asked only for those.

A lesson whose statement one of the checkout's instruction files already holds word
for word (``CLAUDE.md`` and what it imports, which Claude Code gives Claude itself)
is given at none of them (``instruction_texts``).

A context (the main conversation, or one subagent) gets a lesson at most once:
``_context_record`` keeps the ids. Every lesson carries a tag such as
``[L-3f2a1c]`` that Claude writes where it follows the lesson; ``end_of_turn``
counts a lesson as used when the turn cites its tag in brackets, ``[L-3f2a1c]``,
and tells the server.

Each moment returns the text for the model and the line for the user. Nothing
here raises into a hook: a failure is logged and the moment gives nothing. The
``coding.*`` events name lesson ids; a line shown to the user, which quotes the
lesson, is also written to the local log as ``turn.line`` (``EVENTS.md``).
"""

from __future__ import annotations

import math
import os
import re
import threading
import time
import urllib.error
from collections import deque
from datetime import date
from pathlib import Path

import _context_record as record
import _messages
import _turn_lines
from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _plugin_common import hook_log

#: The server capability that says the lessons request exists.
CAPABILITY = "coding_lessons_v1"
#: Lessons given at session start.
START_LIMIT = 10
#: SessionStart sources of a new conversation: nothing has been asked yet, so the
#: start lessons wait for the first prompt and are ranked by it.
PROMPT_RANKED_SOURCES = ("startup", "clear")
#: New lessons one prompt gives, of ``PROMPT_CANDIDATES`` asked for (some of the
#: nearest were given before).
PROMPT_LIMIT = 3
PROMPT_CANDIDATES = 10
#: Lessons of other projects one prompt gives.
CROSS_LIMIT = 5
#: Datasets asked for lessons of other projects, and for the project's own lessons.
CROSS_DATASETS = 6
#: Open to-do items shown at session start.
OPEN_ITEMS_SHOWN = 5
#: The farthest a lesson may be from the prompt (cosine distance): the project's
#: own lessons, and lessons of other projects.
DEFAULT_CUTOFF = 0.5
DEFAULT_CROSS_CUTOFF = 0.8
ENV_CUTOFF = "COGNEE_LESSON_CUTOFF"
ENV_CROSS_CUTOFF = "COGNEE_LESSON_CROSS_CUTOFF"
#: One request's socket timeout; a hook inside a turn waits less (``_server_wait``).
CALL_TIMEOUT = 4.0
#: The start request also loads the checkout into enola, which takes seconds.
START_TIMEOUT = 12.0
#: How long the first prompt waits when it gives the start lessons.
START_WAIT = 8.0
#: After a late answer, every hook skips its requests for lessons for a minute
#: (``_server_wait.read_within_limit``), so that a slow server does not hold up
#: every prompt and every first read.
SLOW_KEY = "lessons"
#: How long a verdict on the server's capability is kept.
SUPPORTED_TTL = 3600.0
UNSUPPORTED_TTL = 300.0
#: Characters of a lesson kept in a block, and of all the lessons of one block.
STATEMENT_CAP = 400
BLOCK_CAP = 6000
QUERY_CAP = 2000
#: Bytes read of the detail of an error the server answers.
MAX_ERROR_DETAIL = 4000

INSTRUCTION = (
    "Cognee learned these in earlier sessions. Each has a tag such as [L-3f2a1c]: when "
    "you follow a lesson, write its tag next to that step in your answer. A lesson marked "
    "(code changed), (code may have changed), (moved to ...), (code removed) or (several "
    "matches) may be out of date, so check the code it names first."
)

_STATUS_NOTES = {
    "changed": "(code changed)",
    # The file of the code changed after the server's last code index, so the server
    # could not check the code yet (cognee answers from the index it has).
    "not_checked": "(code may have changed)",
    "removed": "(code removed)",
    "several_matches": "(several matches)",
}
#: A cited tag: the bracketed form the block asks for. A bare ``L-xxxxxx`` is not a
#: citation ("I will not follow L-3f2a1c here").
_TAG_RE = re.compile(r"\[L-([0-9a-f]{6})\]")
_PROJECT_TAG_RE = re.compile(r"^project-(.+)-[0-9a-f]{16}$")
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
#: The files Claude Code loads as instructions from a folder of the checkout.
INSTRUCTION_FILES = ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")
#: An import in an instruction file: ``@AGENTS.md``. Code blocks and code spans hold none.
_IMPORT_RE = re.compile(r"(?:^|\s)@([^\s`]+)")
_CODE_RE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
#: How far imports are followed: as many in a row as Claude Code follows, and bounds on
#: what one request for lessons reads, since a checkout's files can name any path.
IMPORT_HOPS = 4
MAX_INSTRUCTION_FILES = 50
MAX_INSTRUCTION_BYTES = 256 * 1024


# -- Settings and server support ----------------------------------------------------


def enabled() -> bool:
    """Coding memory is on and lessons are not switched off."""
    import _coding_memory

    return _coding_memory.enabled() and _coding_memory.lessons_enabled()


def _distance_env(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, "").strip())
    except ValueError:
        return default
    return value if math.isfinite(value) and 0 < value <= 2 else default


def _support_file() -> Path:
    import _coding_memory

    return _coding_memory._root() / "lessons-support.json"


def supported(*, refresh: bool = False, timeout: float = 3.0):
    """Whether the server has the lessons request: True, False, or None for unknown.

    ``/health`` lists ``coding_lessons_v1``. A verdict is kept an hour (five
    minutes for a server without it, so an update is noticed); an unknown (the
    server could not be asked) is not kept.
    """
    import _coding_memory
    from _plugin_common import _json_http_request, _local_api_url, _normalize_service_url

    url = _normalize_service_url(_local_api_url())
    cache = _coding_memory._read_json(_support_file())
    entry = cache.get(url) if isinstance(cache.get(url), dict) else None
    if entry and not refresh:
        ttl = SUPPORTED_TTL if entry.get("ok") else UNSUPPORTED_TTL
        if time.time() - float(entry.get("at") or 0) < ttl:
            return bool(entry.get("ok"))
    try:
        health = _json_http_request("/health", None, method="GET", timeout=timeout)
    except Exception:
        return None
    if not isinstance(health, dict):
        return None
    ok = CAPABILITY in (health.get("capabilities") or [])
    cache[url] = {"ok": ok, "at": time.time()}
    try:
        _coding_memory._write_json(_support_file(), cache)
    except OSError:
        pass
    if not ok:
        hook_log("coding_lessons_unsupported", {"base_url": url})
    return ok


def unsupported_notice() -> str:
    """The line for a server known to have no lessons request, else ""."""
    if not enabled() or supported(refresh=True) is not False:
        return ""
    return _messages.problem(
        "lessons are off", "this Cognee server has no lesson store; update cognee"
    )


# -- The session's lesson state -------------------------------------------------------


def _state_path(session_id: str) -> Path:
    return session_dir(session_id) / "lessons.json"


def read_state(session_id: str) -> dict:
    """``{"start_given", "own_total", "stamped": {"root", "files"}, "known": {id:
    {"s", "d"}}, "counted"}``."""
    import _coding_memory

    try:
        return _coding_memory._read_json(_state_path(session_id))
    except ValueError:
        return {}


def _update_state(session_id: str, change) -> None:
    path = _state_path(session_id)
    with file_lock(path.with_name(path.name + ".lock"), timeout=0.5) as acquired:
        if not acquired:
            raise OSError("lesson state is busy")
        data = read_state(session_id)
        change(data)
        atomic_json(path, data)


def _remember(session_id: str, context: str, lessons: list, **fields) -> None:
    """Record that ``context`` received ``lessons``, and what Stop needs of them."""
    record.record_lessons_received(session_id, context, [item["id"] for item in lessons])

    def change(data: dict) -> None:
        known = data.setdefault("known", {})
        for item in lessons:
            known[item["id"]] = {
                "s": item["statement"][:STATEMENT_CAP],
                "d": item["dataset_id"],
            }
        data.update(fields)

    _update_state(session_id, change)


# -- The project and the request ------------------------------------------------------


def project_of(cwd: str) -> dict | None:
    """Where this session's lessons live, or None without a dataset.

    ``scopes`` are the node sets the project's lessons may carry (the server
    takes one per request). ``checkout`` is sent only to a server on this
    machine, the only one that can read it. ``folder`` is the session's folder
    inside ``root``, for the instruction files Claude Code loads there.
    """
    import _coding_memory
    from _plugin_common import service_url_is_local
    from _project_identity import identify_project_and_checkout

    session_id, dataset = _coding_memory._session()
    if not dataset:
        return None
    dataset_id = _coding_memory.resolve_dataset_id(dataset, time.monotonic() + CALL_TIMEOUT)
    if not dataset_id:
        return None
    identity = identify_project_and_checkout(cwd)
    return {
        "key": identity["key"],
        "dataset_id": dataset_id,
        "scopes": _coding_memory.project_read_scopes(dataset, session_id, cwd),
        "name": identity["name"],
        "root": identity["checkout"],
        "folder": cwd,
        "checkout": identity["checkout"] if service_url_is_local() else "",
        "branch": _coding_memory.git_branch(cwd),
        "first_lessons_dataset_id": _first_lessons_dataset(cwd),
        "other_dataset_ids": _other_datasets(identity["key"], dataset_id),
    }


def _first_lessons_dataset(cwd: str) -> str:
    """The indexed repository has a dataset of its own, and its first lessons are there."""
    try:
        from _code_graph import first_lessons_dataset
        from _plugin_common import _local_api_url

        return first_lessons_dataset(cwd, _local_api_url())
    except Exception as exc:
        hook_log("coding_lessons_failed", {"moment": "index", "error": str(exc)[:200]})
        return ""


def _learning_datasets_file(project_key: str) -> Path:
    import _coding_learning

    return _coding_learning.project_dir(project_key) / "datasets.json"


def _server() -> str:
    from _plugin_common import _local_api_url, _normalize_service_url

    return _normalize_service_url(_local_api_url())


def _change_learning_datasets(project_key: str, change) -> None:
    """Apply ``change`` to the project's datasets of this server, ``{id: time}``."""
    import _coding_memory

    path = _learning_datasets_file(project_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_name(path.name + ".lock"), timeout=0.5) as acquired:
        if not acquired:
            raise OSError("the project's datasets are busy")
        data = _coding_memory._read_json(path)
        known = data.get(_server()) if isinstance(data.get(_server()), dict) else {}
        change(known)
        newest = sorted(known, key=lambda each: float(known[each] or 0), reverse=True)
        data[_server()] = {each: known[each] for each in newest[:CROSS_DATASETS]}
        atomic_json(path, data)


def note_learning_dataset(dataset: str) -> None:
    """Remember that a learning run of this session's project was sent to ``dataset``
    (a name or an id): its lessons are stored there.

    Called where a session's ``improve`` reached the server, for a coding session. A
    later session of the project reads its lessons from there too, whichever dataset
    it writes to (``_other_datasets``). Kept on this machine, by project and server,
    in ``coding/projects/<project>/datasets.json``: the last ``CROSS_DATASETS``
    datasets. Never raises: a failure is logged and the run goes on.
    """
    import _coding_memory
    from _plugin_common import dataset_id_for, parse_dataset_id
    from _project_identity import identify_project_and_checkout

    try:
        cwd = _session_folder()
        if not dataset or not cwd:
            return
        dataset_id = parse_dataset_id(dataset) or dataset_id_for(dataset)
        if not dataset_id:
            deadline = time.monotonic() + CALL_TIMEOUT
            dataset_id = _coding_memory.resolve_dataset_id(dataset, deadline)
        if not dataset_id:
            return
        key = identify_project_and_checkout(cwd)["key"]
        _change_learning_datasets(key, lambda known: known.update({dataset_id: time.time()}))
    except Exception as exc:
        hook_log("coding_lessons_failed", {"moment": "learned_in", "error": str(exc)[:200]})


def _other_datasets(project_key: str, dataset_id: str) -> list:
    """The ids of the other datasets the project's lessons are in, the last learned in
    first: those a learning run of the project was sent to (``note_learning_dataset``).

    Read from this machine's record, so it costs no request, and a project that
    learned in one dataset only has none. None while recall is restricted (a picked
    dataset, ``COGNEE_PLUGIN_RECALL_MODE=pinned``, an explicit read set): nothing
    outside it is read. A run on another machine is not known here.
    """
    import _coding_memory

    try:
        from _plugin_common import auto_recall_active

        if not auto_recall_active():
            return []
        known = _coding_memory._read_json(_learning_datasets_file(project_key)).get(_server())
        known = known if isinstance(known, dict) else {}
        newest = sorted(known, key=lambda each: float(known[each] or 0), reverse=True)
        return [each for each in newest if each != dataset_id]
    except Exception as exc:
        hook_log("coding_lessons_failed", {"moment": "datasets", "error": str(exc)[:200]})
        return []


def _forget_learning_datasets(project: dict, gone: list) -> None:
    """Drop the datasets the server refuses to read (403: deleted, or no longer
    shared), so that they are not asked on every prompt."""
    try:
        _change_learning_datasets(
            project["key"], lambda known: [known.pop(each, None) for each in gone]
        )
        hook_log("coding_lessons_dataset_forgotten", {"datasets": len(gone)})
    except Exception as exc:
        hook_log("coding_lessons_failed", {"moment": "datasets", "error": str(exc)[:200]})


def _session_folder() -> str:
    """The folder of this session's last turn, or "" outside coding memory."""
    import _coding_memory
    from _plugin_common import get_session_key

    if not _coding_memory.enabled():
        return ""
    state = _coding_memory.read_state(get_session_key())
    turns = [turn for turn in state.get("turns") or [] if isinstance(turn, dict)]
    cwd = str(turns[-1].get("cwd") or "") if turns else ""
    return cwd if cwd and os.path.isdir(cwd) else ""


def session_checkout() -> str:
    """The checkout this session works in, for a learning run on a server on this
    machine (the server judges and stamps lessons against it); else ""."""
    from _plugin_common import service_url_is_local
    from _project_identity import identify_project_and_checkout

    cwd = _session_folder() if service_url_is_local() else ""
    return identify_project_and_checkout(cwd)["checkout"] if cwd else ""


def _together(calls: list) -> list:
    """Run ``calls`` at once on daemon threads: each one's answer, or its error."""
    answers: list = [None] * len(calls)

    def run(index: int) -> None:
        try:
            answers[index] = calls[index]()
        except Exception as exc:
            answers[index] = exc

    if len(calls) == 1:
        run(0)
        return answers
    threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return answers


def _lesson(row: dict, dataset_id: str) -> dict | None:
    data_id = str(row.get("dataId") or "")
    statement = " ".join(str(row.get("statement") or "").split())
    if not data_id or not statement:
        return None
    metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    try:
        uses = int(row.get("useCount") or 0)
    except (TypeError, ValueError):
        uses = 0
    distance = row.get("distance")
    return {
        "id": data_id,
        "dataset_id": dataset_id,
        "statement": statement,
        "origin": str(row.get("origin") or ""),
        "sets": [str(s) for s in row.get("projectNodeSets") or []],
        "date": str(metadata.get("session_date") or ""),
        "branch": str(metadata.get("git_branch") or ""),
        "source_file": str(metadata.get("source_file") or ""),
        "uses": uses,
        "distance": float(distance) if isinstance(distance, (int, float)) else None,
        "status": str(row.get("stampStatus") or ""),
        "moved_to": str(row.get("movedTo") or ""),
    }


def instruction_texts(project: dict) -> list:
    """The text of the files Claude Code gives Claude as this checkout's instructions.

    ``INSTRUCTION_FILES`` of every folder from the checkout's root down to the
    session's folder, and the files they import (``@AGENTS.md``; a relative path
    counts from the importing file), each with its whitespace collapsed as a
    lesson's statement is. A file that cannot be read holds nothing, and neither
    does one that is not a regular file (a pipe or a device would never end).
    Imports are followed ``IMPORT_HOPS`` deep, nearest first, up to
    ``MAX_INSTRUCTION_FILES`` files and ``MAX_INSTRUCTION_BYTES`` of each.
    """
    root = Path(project["root"])
    folders = [root]
    try:
        below = Path(os.path.realpath(project["folder"])).relative_to(os.path.realpath(root))
    except (OSError, ValueError):
        below = Path()
    for part in below.parts:
        folders.append(folders[-1] / part)
    waiting = deque((folder / name, 0) for folder in folders for name in INSTRUCTION_FILES)
    seen: set = set()
    texts = []
    while waiting and len(texts) < MAX_INSTRUCTION_FILES:
        path, hops = waiting.popleft()
        try:
            # The file itself, whatever links lead to it: links can form a loop.
            key = os.path.realpath(path)
            if key in seen:
                continue
            seen.add(key)
            if not os.path.isfile(key):
                continue
            with open(key, "rb") as file:
                text = file.read(MAX_INSTRUCTION_BYTES).decode("utf-8", "replace")
        except (OSError, ValueError):
            continue
        texts.append(" ".join(text.split()))
        if hops == IMPORT_HOPS:
            continue
        for target in _IMPORT_RE.findall(_CODE_RE.sub(" ", text)):
            target = os.path.expanduser(target.rstrip(".,;:!?)"))
            # An absolute target replaces the parent.
            waiting.append((path.parent / target, hops + 1))
    return texts


def _without_restated(project: dict, lessons: list) -> list:
    """``lessons`` without those an instruction file of the checkout holds word for
    word: Claude has that file, so the lesson would tell it nothing."""
    if not lessons:
        return lessons
    texts = instruction_texts(project)
    kept = [item for item in lessons if not any(item["statement"] in text for text in texts)]
    if len(kept) < len(lessons):
        restated = [item["id"] for item in lessons if item not in kept]
        hook_log("coding_lessons_restated", {"lessons": restated})
    return kept


def _ask(dataset_id: str, body: dict, timeout: float) -> dict:
    from _plugin_common import _json_http_request

    answer = _json_http_request(f"/api/v1/datasets/{dataset_id}/lessons", body, timeout=timeout)
    return answer if isinstance(answer, dict) else {}


def _ask_unchecked_if_failed(dataset_id: str, body: dict, timeout: float) -> dict:
    """``_ask``, and once more without the checkout when the server fails on it (5xx).

    The server checks lessons against the checkout with its code index, and fails the
    whole request when it cannot read what the index answers: cognee does
    after a commit. Without the checkout the same lessons come unchecked, and the answer
    has ``check_failed``, the HTTP status. A request for one file's lessons is not sent
    again: without the checkout the server finds none by file.
    """
    try:
        return _ask(dataset_id, body, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code < 500 or "checkout" not in body or "file" in body:
            raise
        hook_log("coding_lessons_check_failed", {"status": exc.code})
        unchecked = {key: value for key, value in body.items() if key != "checkout"}
        return {**_ask(dataset_id, unchecked, timeout), "check_failed": exc.code}


def _has_nothing_to_search(answer) -> bool:
    """Whether ``answer`` is the server's error for a query on a dataset without any
    stored text: a new user's sessions' dataset, or one that was just made.

    Such a dataset has no lessons yet, which is not a failure. cognee answers it as a
    search of that dataset: 404, with a detail that names ``NoDataError``; before
    cognee #7458 it answered 422. Another 404 (a route the server lacks) is a failure.
    The detail is read from the error, so ask once for each error.
    """
    if not isinstance(answer, urllib.error.HTTPError):
        return False
    if answer.code == 422:
        return True
    if answer.code != 404:
        return False
    try:
        detail = answer.read(MAX_ERROR_DETAIL).decode("utf-8", "replace")
    except Exception:
        return False
    return "NoDataError" in detail


def fetch(project: dict, *, timeout: float = CALL_TIMEOUT, **options) -> dict:
    """The project's lessons: one request per scope, one for the first lessons of an
    indexed repository, which are in the dataset of its code graph, and one for each
    other dataset the project learned in (``_other_datasets``). Merged.

    At most ``CROSS_DATASETS`` datasets are asked. The other datasets are asked for
    the scope the project writes with, and not at all when that scope is empty: there
    it names the lessons without a project, which in another dataset are of any
    project. They are sent the checkout too, since their lessons have stamps like any
    other. One that fails costs no lesson of the session's; one the server refuses to
    read (403) is forgotten (``_forget_learning_datasets``).

    ``options`` are the request's own (``query``, ``file``, ``limit``,
    ``maxDistance``, ``projects``, ``gitBranch``). Returns ``{"lessons", "total",
    "todo", "stamps_checked", "stamped_files", "check_failed", "empty"}``, in the
    server's order: nearest first with a query, else most used first. ``check_failed``
    is the HTTP status of a request the server failed because of the checkout, or 0
    (``_ask_unchecked_if_failed``). The first scope is the one the project
    writes with: its failure is the caller's; an earlier scope's is ignored.
    A dataset with nothing to search yet (``_has_nothing_to_search``) has no lessons,
    and the other requests still count. ``empty`` says that no request answered for
    that reason alone: nothing then tells whether the server read the checkout.
    A lesson that restates the checkout's instruction files is left out
    (``_without_restated``), after the server's ``limit``: the server cannot leave
    it out, so fewer than ``limit`` may come back. ``total`` still counts it.
    """
    options = {key: value for key, value in options.items() if value not in (None, "")}

    def one(dataset_id: str, scope: list):
        body = {"projectNodeSets": scope, **options}
        if project["checkout"]:
            body["checkout"] = project["checkout"]
        return lambda: _ask_unchecked_if_failed(dataset_id, body, timeout)

    asked = [(project["dataset_id"], scope) for scope in project["scopes"]]
    written = project["scopes"][0]
    others = list(project.get("other_dataset_ids") or []) if written else []
    elsewhere = [
        dataset_id
        for dataset_id in dict.fromkeys([project.get("first_lessons_dataset_id"), *others])
        if dataset_id and dataset_id != project["dataset_id"]
    ][: CROSS_DATASETS - 1]
    asked.extend((dataset_id, written) for dataset_id in elsewhere)
    answers = _together([one(*each) for each in asked])
    gone = [
        dataset_id
        for (dataset_id, _scope), answer in zip(asked, answers)
        if dataset_id in others
        and isinstance(answer, urllib.error.HTTPError)
        and answer.code == 403
    ]
    if gone:
        _forget_learning_datasets(project, gone)
    if isinstance(answers[0], Exception) and not _has_nothing_to_search(answers[0]):
        raise answers[0]
    lessons: dict = {}
    todo: dict = {}
    total = 0
    checked = False
    check_failed = 0
    # The files with a stamped lesson, or None for "not known": a scope that did
    # not answer, an answer to a ``file`` request and an older server name none.
    stamped: set | None = set()
    for (dataset_id, _scope), answer in zip(asked, answers):
        if not isinstance(answer, dict):
            stamped = None
            continue
        try:
            total += int(answer.get("totalLessons") or 0)
        except (TypeError, ValueError):
            pass
        checked = checked or bool(answer.get("stampsChecked"))
        check_failed = check_failed or int(answer.get("check_failed") or 0)
        named = answer.get("stampedFiles")
        if stamped is not None and isinstance(named, list):
            stamped.update(str(path) for path in named)
        else:
            stamped = None
        for row in answer.get("lessons") or []:
            item = _lesson(row, dataset_id) if isinstance(row, dict) else None
            if item and item["id"] not in lessons:
                lessons[item["id"]] = item
        for row in answer.get("todoItems") or []:
            if isinstance(row, dict) and str(row.get("text") or "").strip():
                todo.setdefault(str(row.get("id") or row.get("text")), row)
    merged = _without_restated(project, list(lessons.values()))
    if "query" in options:
        merged.sort(key=lambda item: item["distance"] if item["distance"] is not None else 9.0)
    else:
        merged.sort(key=lambda item: item["date"], reverse=True)
        merged.sort(key=lambda item: item["uses"], reverse=True)
    if options.get("limit"):
        merged = merged[: int(options["limit"])]
    return {
        "lessons": merged,
        "total": max(total, len(merged)),
        "todo": list(todo.values()),
        "stamps_checked": checked,
        "stamped_files": None if stamped is None else sorted(stamped),
        "check_failed": check_failed,
        "empty": not any(isinstance(answer, dict) for answer in answers),
    }


def _stamped_state(project: dict, answer: dict) -> dict:
    """The state field for the files an answer names as having a stamped lesson,
    with the checkout their paths count from. Nothing when it names none: an
    earlier answer's list stays."""
    if answer["stamped_files"] is None:
        return {}
    return {"stamped": {"root": project["root"], "files": answer["stamped_files"]}}


def fetch_others(project: dict, query: str) -> list:
    """Lessons of the user's other projects near ``query`` that name no code.

    One request per dataset recall may read; the nearest ``CROSS_LIMIT`` within
    the cutoff. A lesson of this project under an earlier scope is not another
    project's.
    """
    from _plugin_common import resolve_active_dataset_ids

    _write_id, read_ids = resolve_active_dataset_ids()
    dataset_ids = list(dict.fromkeys([project["dataset_id"], *read_ids]))[:CROSS_DATASETS]
    body = {
        "projectNodeSets": project["scopes"][0],
        "query": query,
        "projects": "others",
        "onlyUnstampedFromOtherProjects": True,
        "maxDistance": _distance_env(ENV_CROSS_CUTOFF, DEFAULT_CROSS_CUTOFF),
        "limit": CROSS_LIMIT,
    }
    answers = _together(
        [
            lambda dataset_id=dataset_id: _ask(dataset_id, body, CALL_TIMEOUT)
            for dataset_id in dataset_ids
        ]
    )
    if all(isinstance(answer, Exception) for answer in answers):
        # A dataset with nothing to search yet has no lessons: only another error fails.
        failed = [answer for answer in answers if not _has_nothing_to_search(answer)]
        if failed:
            raise failed[0]
    own = [sorted(scope) for scope in project["scopes"]]
    found: dict = {}
    for dataset_id, answer in zip(dataset_ids, answers):
        if not isinstance(answer, dict):
            continue
        for row in answer.get("lessons") or []:
            item = _lesson(row, dataset_id) if isinstance(row, dict) else None
            if item and item["distance"] is not None and sorted(item["sets"]) not in own:
                found.setdefault(item["id"], item)
    return sorted(found.values(), key=lambda item: item["distance"])[:CROSS_LIMIT]


# -- What a lesson looks like ---------------------------------------------------------


def tag(lesson_id: str) -> str:
    """The lesson's tag: ``L-`` and the first six hex digits of its id."""
    return "L-" + str(lesson_id).replace("-", "")[:6].lower()


def status_note(lesson: dict) -> str:
    """What happened to the code the lesson names: ``(code changed)`` and so on."""
    if lesson["status"] == "moved":
        target = os.path.basename(lesson["moved_to"])
        return f"(moved to {target})" if target else "(code moved)"
    return _STATUS_NOTES.get(lesson["status"], "")


def _day(stamp: str) -> str:
    """``2026-12-03...`` as ``3 Dec``, with the year when it is not this one."""
    try:
        day = date.fromisoformat(str(stamp)[:10])
    except ValueError:
        return ""
    text = f"{day.day} {_MONTHS[day.month - 1]}"
    return text if day.year == date.today().year else f"{text} {day.year}"


def learned(lesson: dict) -> str:
    """When and from what the lesson was learned."""
    if lesson["origin"] == "markdown":
        return "from " + (lesson["source_file"] or "the project's documents")
    when = _day(lesson["date"])
    where = f"a session on {lesson['branch']}" if lesson["branch"] else "an earlier session"
    return f"learned {when} from {where}" if when else f"from {where}"


def project_name(sets: list) -> str:
    """A project's name from its node set (``repo:cognee``, ``project-cognee-<hash>``)."""
    for name in sets:
        match = _PROJECT_TAG_RE.match(name)
        if match:
            return match.group(1)
        if name:
            return name.split(":", 1)[-1]
    return "another project"


def _model_line(lesson: dict, *, other: bool = False) -> str:
    statement = lesson["statement"]
    if len(statement) > STATEMENT_CAP:
        statement = statement[: STATEMENT_CAP - 1].rstrip() + "…"
    source = f"from the project {project_name(lesson['sets'])}" if other else learned(lesson)
    note = status_note(lesson)
    return f"- [{tag(lesson['id'])}] {statement} ({source})" + (f" {note}" if note else "")


def _fit(lessons: list, *, other: bool = False) -> tuple[list, list]:
    """The lessons whose lines fit ``BLOCK_CAP`` together, and those lines."""
    kept, lines, used = [], [], 0
    for lesson in lessons:
        line = _model_line(lesson, other=other)
        if used + len(line) + 1 > BLOCK_CAP:
            continue
        kept.append(lesson)
        lines.append(line)
        used += len(line) + 1
    return kept, lines


def _block(title: str, lines: list, extra: list | None = None) -> str:
    return "\n".join([_messages.header(title), INSTRUCTION, *lines, *(extra or [])])


def _count(number: int, one: str) -> str:
    return f"{number} {one}" if number == 1 else f"{number} {one}s"


def _quoted(lessons: list) -> str:
    """The first lesson quoted, and how many more there are."""
    more = f" and {len(lessons) - 1} more" if len(lessons) > 1 else ""
    return _messages.shorten_quote(lessons[0]["statement"]) + more


def _todo_text(item: dict) -> str:
    when = _day(str(item.get("updatedAt") or ""))
    text = " ".join(str(item.get("text") or "").split())
    return text + (f" (from {when})" if when else "")


# -- Session start ----------------------------------------------------------------------


def _open_items(project: dict, answer: dict) -> list:
    """The newest ``OPEN_ITEMS_SHOWN`` to-do items of this branch, oldest first.

    Without a branch (a detached HEAD, a folder that is not a checkout) the
    request names none and the server answers every branch's items, which are
    not this branch's: none are shown.
    """
    if not project.get("branch"):
        return []
    items = sorted(answer["todo"], key=lambda item: str(item.get("updatedAt") or ""))
    return items[-OPEN_ITEMS_SHOWN:]


def _start_parts(project: dict, answer: dict, received: set) -> dict:
    """The start block, the user's lines and the lessons they hold."""
    new, lines = _fit([item for item in answer["lessons"] if item["id"] not in received])
    todo = _open_items(project, answer)
    open_count = len(answer["todo"]) if todo else 0
    if not new and not todo:
        return {"context": "", "message": "", "lessons": []}
    extra = []
    if todo:
        extra.append("Left open by earlier sessions on this branch:")
        extra.extend("- " + _todo_text(item) for item in todo)
    context = _block(f"lessons for {project['name']}", lines, extra)
    shown = [
        _messages.line(
            project["name"],
            _count(answer["total"], "lesson"),
            _count(open_count, "open item") if todo else "",
        )
    ]
    shown.extend(
        f"- {_messages.shorten_quote(item['statement'])} · {learned(item)}" for item in new
    )
    shown.extend(f"- open: {_messages.shorten_quote(_todo_text(item))}" for item in todo)
    return {"context": context, "message": "\n".join(shown), "lessons": new}


def at_start(session_id: str, cwd: str, source: str = "") -> tuple[str, str]:
    """SessionStart: the project's most used lessons and its open to-do items.

    Returns the block for the model and the lines for the user. A new
    conversation (``PROMPT_RANKED_SOURCES``) gets nothing here: its first prompt
    gives the start lessons, ranked by what it asks (``for_prompt``). After
    ``compact`` the conversation has lost what it got, so everything is given
    again. Gives nothing when the server cannot be asked: the first prompt then
    does it.
    """
    if not session_id or not enabled():
        return "", ""
    if source in PROMPT_RANKED_SOURCES:
        try:
            _update_state(session_id, lambda data: data.pop("start_given", None))
        except Exception as exc:
            hook_log("coding_lessons_failed", {"moment": "start", "error": str(exc)[:200]})
        return "", ""
    try:
        if supported(refresh=True) is not True:
            return "", ""
        project = project_of(cwd)
        if not project:
            return "", ""
        fresh = source in ("clear", "compact")
        received = set() if fresh else set(record.lessons(session_id, record.MAIN))
        answer = fetch(
            project, timeout=START_TIMEOUT, limit=START_LIMIT, gitBranch=project["branch"]
        )
        parts = _start_parts(project, answer, received)
        _remember(
            session_id,
            record.MAIN,
            parts["lessons"],
            start_given=True,
            own_total=answer["total"],
            check_failed_said=bool(answer["check_failed"]),
            **_stamped_state(project, answer),
        )
    except Exception as exc:
        hook_log("coding_lessons_failed", {"moment": "start", "error": str(exc)[:200]})
        return "", ""
    hook_log(
        "coding_start_lessons",
        {
            "lessons": [item["id"] for item in parts["lessons"]],
            "total": answer["total"],
            "open_items": len(_open_items(project, answer)),
            "stamps_checked": answer["stamps_checked"],
            "source": source,
        },
    )
    message = parts["message"]
    notice = _unchecked_notice(project, answer)
    if notice:
        message = f"{message}\n{notice}" if message else notice
    return parts["context"], message


def _unchecked_notice(project: dict, answer: dict) -> str:
    """The line for a server that was sent the checkout and could not read it, or failed
    on it (``check_failed``).

    Lessons are then stored unjudged and none are found by file. It is said once,
    with the start lessons. The cause and its fix, when the server refuses local
    paths, are in the line of the reads area (session-start.py), so this line
    names no fix. Not said while coding memory is on only by default: the plugin then
    starts the server without access to files on purpose. Not said either when no
    request answered because the dataset has nothing to search yet (``empty``).
    """
    from _env_file import coding_memory_is_default

    if not project["checkout"] or answer["stamps_checked"] or coding_memory_is_default():
        return ""
    if answer.get("empty"):
        return ""
    failed = answer.get("check_failed") or 0
    hook_log("coding_lessons_unchecked", {"checkout_sent": True, "status": failed})
    return _messages.problem(
        "lessons are not checked against your code",
        f"the Cognee server failed to check them, HTTP {failed}"
        if failed
        else "the Cognee server cannot read this checkout",
    )


# -- Each prompt ------------------------------------------------------------------------


def _prompt_answers(state: dict, prompt: str, cwd: str) -> dict | None:
    """What the server says for this prompt; runs inside the hook's wait."""
    if supported() is not True:
        return None
    project = project_of(cwd)
    if not project:
        return None
    answers: dict = {"project": project, "stamped": {}}
    total = state.get("own_total")
    query = prompt[:QUERY_CAP]
    owed = not state.get("start_given")
    if owed or not total:
        # The start lessons are still owed, or the project had none: look again.
        # Owed, they are ranked by this prompt, the first the conversation asks,
        # and they are the prompt's lessons too: no second request for those.
        ranked = {"query": query, "projects": "own"} if owed else {}
        answers["start"] = fetch(
            project,
            timeout=START_TIMEOUT if owed else CALL_TIMEOUT,
            limit=START_LIMIT,
            gitBranch=project["branch"],
            **ranked,
        )
        answers["stamped"] = _stamped_state(project, answers["start"])
        total = answers["start"]["total"]
        if owed and total:
            return answers
    if total:
        near = fetch(
            project,
            query=query,
            projects="own",
            maxDistance=_distance_env(ENV_CUTOFF, DEFAULT_CUTOFF),
            limit=PROMPT_CANDIDATES,
        )
        answers["near"] = near["lessons"]
        answers["near_answer"] = near
        answers["stamped"].update(_stamped_state(project, near))
    else:
        answers["others"] = fetch_others(project, query)
    return answers


def prompt_deadline(session_id: str) -> float:
    """When the prompt hook's limit for the server ends, on the monotonic clock.

    ``START_WAIT`` while the start lessons are still owed, because that request
    also loads the checkout. Otherwise the usual wait of ``_server_wait``. Every
    request of the hook shares this limit.
    """
    import _server_wait

    if session_id and not read_state(session_id).get("start_given"):
        return time.monotonic() + START_WAIT
    return _server_wait.start_deadline()


def for_prompt(
    session_id: str, prompt_id: str, prompt: str, cwd: str, deadline: float | None = None
) -> tuple[str, str]:
    """UserPromptSubmit: the lessons near the prompt that the conversation lacks.

    Returns the text for the model and the line for the user (already through
    the turn's line budget). Also gives the start lessons when SessionStart
    could not, and lessons of other projects while this one has none.
    ``deadline`` ends the hook's limit for the server (``prompt_deadline``).
    """
    import _server_wait

    if not session_id or not enabled() or not prompt.strip():
        return "", ""
    try:
        state = read_state(session_id)
        if deadline is None:
            deadline = prompt_deadline(session_id)
        answer = _server_wait.read_within_limit(
            lambda: _prompt_answers(state, prompt, cwd),
            session_id=session_id,
            prompt_id=prompt_id,
            slow_key=SLOW_KEY,
            waited_for="Cognee's lessons",
            instead="this prompt got none",
            seconds=_server_wait.seconds_left(deadline),
        )
        if answer.late or not answer.value:
            return "", answer.line
        answers = answer.value
        project = answers["project"]
        received = set(record.lessons(session_id, record.MAIN))
        blocks, shown, given = [], [], []
        fields: dict = {}
        notice = ""
        if "start" in answers:
            start = _start_parts(project, answers["start"], received)
            fields = {"start_given": True, "own_total": answers["start"]["total"]}
            if start["context"]:
                blocks.append(start["context"])
                shown.append(start["message"])
                given.extend(start["lessons"])
            if not state.get("start_given"):
                notice = _unchecked_notice(project, answers["start"])
            hook_log(
                "coding_start_lessons",
                {
                    "lessons": [item["id"] for item in start["lessons"]],
                    "total": answers["start"]["total"],
                    "open_items": len(_open_items(project, answers["start"])),
                    "stamps_checked": answers["start"]["stamps_checked"],
                    "source": "prompt",
                },
            )
        have = received | {item["id"] for item in given}
        near = [item for item in answers.get("near") or [] if item["id"] not in have]
        near, lines = _fit(near[:PROMPT_LIMIT])
        if near:
            blocks.append(_block("lessons for this prompt", lines))
            shown.append(
                _messages.line(f"{_count(len(near), 'lesson')} for this prompt: {_quoted(near)}")
            )
            given.extend(near)
            hook_log("coding_prompt_lessons", {"lessons": [item["id"] for item in near]})
        others = [item for item in answers.get("others") or [] if item["id"] not in have]
        others, lines = _fit(others, other=True)
        if others:
            names = list(dict.fromkeys(project_name(item["sets"]) for item in others))
            where = names[0] if len(names) == 1 else "other projects"
            blocks.append(_block("lessons from your other projects", lines))
            shown.append(
                _messages.line(f"{_count(len(others), 'lesson')} from {where}: {_quoted(others)}")
            )
            given.extend(others)
            hook_log("coding_cross_project_lessons", {"lessons": [item["id"] for item in others]})
        # The server can start to fail during the session, at a commit: said once.
        failing = [
            answer
            for answer in (answers.get("start"), answers.get("near_answer"))
            if answer and answer["check_failed"]
        ]
        if failing and not state.get("check_failed_said"):
            notice = notice or _unchecked_notice(project, failing[0])
            fields["check_failed_said"] = True
        # A learning run may stamp a lesson during the session: each prompt's
        # answer replaces the list of stamped files, written only when it differs.
        stamped = answers["stamped"]
        if stamped and stamped["stamped"] != state.get("stamped"):
            fields.update(stamped)
        if given or fields:
            _remember(session_id, record.MAIN, given, **fields)
    except Exception as exc:
        hook_log("coding_lessons_failed", {"moment": "prompt", "error": str(exc)[:200]})
        return "", ""
    lines = []
    if given:
        lines.append(
            _turn_lines.admit_chat_line(
                session_id, prompt_id, "lessons_given", "\n".join(shown), count=len(given)
            )
        )
    if notice:
        lines.append(_turn_lines.admit_chat_line(session_id, prompt_id, "problem", notice))
    if blocks:
        import _credit

        # First, not after the lessons: Claude Code puts a hook's text over 10,000
        # characters in a file and shows a preview, which would cut off the end.
        credit = _credit.instruction(session_id, prompt_id, lessons=True)
        blocks = [credit, *blocks] if credit else blocks
    return "\n\n".join(blocks), "\n".join(line for line in lines if line)


# -- The first read of a file -------------------------------------------------------------


def _in_repository(file_path: str, root: str) -> str:
    """``file_path`` as the stamps record it: from the repository root, with ``/``."""
    try:
        relative = Path(os.path.realpath(file_path)).relative_to(os.path.realpath(root))
    except (OSError, ValueError):
        return ""
    return relative.as_posix()


def _has_no_stamped_lesson(state: dict, file_path: str, cwd: str) -> bool:
    """Whether the server's last list of stamped files says ``file_path`` has none.

    False when the session holds no list (an older server), and when ``cwd`` is
    in another checkout than the list's (a subagent in a worktree): the list's
    project and paths are those of the checkout it was asked for.
    """
    from _project_identity import identify_project_and_checkout

    stamped = state.get("stamped")
    if not isinstance(stamped, dict) or not isinstance(stamped.get("files"), list):
        return False
    root = str(stamped.get("root") or "")
    checkout = identify_project_and_checkout(cwd)["checkout"]
    if not root or os.path.realpath(checkout) != os.path.realpath(root):
        return False
    relative = _in_repository(file_path, root)
    return bool(relative) and relative not in stamped["files"]


def for_file(
    session_id: str,
    prompt_id: str,
    agent_id: str,
    file_path: str,
    cwd: str,
    deadline: float | None = None,
) -> tuple[str, str]:
    """PreToolUse(Read): the lessons stamped on a file the context reads first.

    Returns the text for the model and the line for the user. A file the context
    has read, a file outside the repository, a project without lessons and a
    file the server named no stamped lesson for (``_has_no_stamped_lesson``) cost
    no request. ``deadline`` ends the hook's limit for the server, which the read
    gate of the same hook shares (``_server_wait.start_deadline``).
    """
    import _server_wait

    if not session_id or not file_path or not enabled():
        return "", ""
    try:
        context = record.context_name(agent_id)
        # A file counts as done once the server answered for it, not once it was
        # read: a late or failed answer is asked again on the next read.
        target = os.path.normpath(file_path)
        if target in {os.path.normpath(path) for path in record.asked(session_id, context)}:
            return "", ""
        state = read_state(session_id)
        if state.get("start_given") and not state.get("own_total"):
            return "", ""
        # Not noted as asked: a later list may name the file, and that read asks.
        if _has_no_stamped_lesson(state, file_path, cwd):
            return "", ""

        def request():
            if supported() is not True:
                return None
            project = project_of(cwd)
            relative = _in_repository(file_path, project["root"]) if project else ""
            return fetch(project, file=relative)["lessons"] if relative else None

        if deadline is None:
            deadline = _server_wait.start_deadline()
        answer = _server_wait.read_within_limit(
            request,
            session_id=session_id,
            prompt_id=prompt_id,
            agent_id=agent_id,
            slow_key=SLOW_KEY,
            waited_for="Cognee's lessons",
            instead="this read got none",
            seconds=_server_wait.seconds_left(deadline),
        )
        if answer.late:
            return "", answer.line
        record.note_asked(session_id, context, target)
        if not answer.value:
            return "", answer.line
        received = set(record.lessons(session_id, context))
        new, lines = _fit([item for item in answer.value if item["id"] not in received])
        if not new:
            return "", ""
        _remember(session_id, context, new)
    except Exception as exc:
        hook_log("coding_lessons_failed", {"moment": "file", "error": str(exc)[:200]})
        return "", ""
    name = os.path.basename(file_path)
    hook_log(
        "coding_file_lessons",
        {"lessons": [item["id"] for item in new], "context": context},
    )
    line = _turn_lines.admit_chat_line(
        session_id,
        prompt_id,
        "lesson_for_file",
        _messages.line(f"{_count(len(new), 'lesson')} for {name}: {_quoted(new)}"),
        count=len(new),
        agent_id=agent_id,
    )
    import _credit

    block = _block(f"lessons for {name}", lines)
    return _credit.add_instruction(block, session_id, prompt_id, agent_id, lessons=True), line


# -- The end of a turn ---------------------------------------------------------------------


def used_lessons(known: dict, texts: list) -> list:
    """The ids of the lessons a turn used, in the order ``known`` holds them.

    A lesson is used when a text of the turn (Claude's or a subagent's) cites its
    tag in brackets. Commands are not matched: a lesson that quotes a command is
    not followed just because the turn ran a command that contains it (a lesson
    may forbid that command, or quote one that is part of another).
    """
    cited = {match for text in texts for match in _TAG_RE.findall(str(text or ""))}
    return [lesson_id for lesson_id in known if tag(lesson_id)[2:] in cited]


def end_of_turn(session_id: str, prompt_id: str, turn: dict) -> list:
    """Stop: count the lessons this turn used, tell the server, and return the
    ``applied`` lines the turn shows now.

    ``turn`` is ``_turn_reader.read_turn``'s: the turn's texts and tool calls. A
    lesson is counted once per turn.
    """
    if not session_id or not enabled():
        return []
    try:
        state = read_state(session_id)
        known = state.get("known") if isinstance(state.get("known"), dict) else {}
        if not known:
            return []
        counted = set((state.get("counted") or {}).get(prompt_id) or []) if prompt_id else set()
        used = [i for i in used_lessons(known, turn.get("texts") or []) if i not in counted]
        if not used:
            return []

        def change(data: dict) -> None:
            if prompt_id:
                data["counted"] = {prompt_id: sorted(counted | set(used))}

        _update_state(session_id, change)
        sent = _send_uses({lesson_id: known[lesson_id].get("d") for lesson_id in used})
    except Exception as exc:
        hook_log("coding_lessons_failed", {"moment": "stop", "error": str(exc)[:200]})
        return []
    hook_log("coding_lessons_used", {"lessons": used, "sent": sent})
    lines = []
    for lesson_id in used:
        statement = str(known[lesson_id].get("s") or "")
        line = _turn_lines.admit_chat_line(
            session_id,
            prompt_id,
            "lesson_applied",
            _messages.line("applied " + _messages.shorten_quote(statement)),
            quote=statement,
        )
        if line:
            lines.append(line)
    return lines


def _send_uses(datasets: dict) -> bool:
    """Add one use to each lesson on the server, per dataset; True when all landed."""
    from _plugin_common import _json_http_request

    by_dataset: dict = {}
    for lesson_id, dataset_id in datasets.items():
        if dataset_id:
            by_dataset.setdefault(dataset_id, []).append(lesson_id)
    landed = bool(by_dataset)
    for dataset_id, lesson_ids in by_dataset.items():
        try:
            _json_http_request(
                f"/api/v1/datasets/{dataset_id}/lessons/use",
                {"lessonIds": lesson_ids},
                timeout=2.0,
            )
        except Exception as exc:
            landed = False
            hook_log("coding_lessons_failed", {"moment": "use", "error": str(exc)[:200]})
    return landed
