"""Ask enola, the code analyser, about a checkout through the Cognee server (SDK-2025).

The local Cognee server keeps one enola process per checkout (cognee SDK-2021).
``ask_enola`` sends it one tool call through ``POST /api/v1/enola/call`` and waits at
most ``_server_wait.wait_seconds()``. ``EnolaCheckoutClient`` is a hook's several questions about
one checkout under one limit. ``request_enola_refresh`` asks for a new index of a
checkout, which the server builds in the background; a session asks at its start, so
that the first question does not wait for the checkout to load, and a read hook asks
when it finds the index older than the files. ``index_state`` says which content of
given files the index holds, by hash (SDK-2026a): an edit is classified only against
the file the index really has.

enola cannot answer when the server does not read this disk (Cognee Cloud), when it
does not accept local paths (``ACCEPT_LOCAL_FILE_PATH``), or when it predates these
routes and answers 404. None of that is a failure: the caller gets ``available``
false, logs nothing to chat, and lets its tool call through.

The code and log use enola, and lines shown to users call it the code index.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import time
import urllib.error
from pathlib import Path
from typing import NamedTuple

import _code_graph
import _plugin_loader
import _server_wait
from _deadlines import bounded_call
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
# This marker is per checkout. The breaker in _cognee_client is per server and
# shared by prompt and skill recall. It counts only unreachable servers and 5xx
# responses. A server can return 404 for enola while still serving recall.
_UNAVAILABLE_FOLDER = Path.home() / ".cognee-plugin" / "claude-code" / "enola-unavailable"
#: After a server could not answer for a checkout, it is not asked again for this long.
UNAVAILABLE_SECONDS = 300
#: The reason of a refresh a server answered with 404, and the route name of its marker:
#: a server from before the enola routes (``_request_enola_refresh_at_start`` says so).
NO_ROUTES = "no_routes"
REFRESH_EVERY_SECONDS = 30
CALL_PATH = "/api/v1/enola/call"
REFRESH_PATH = "/api/v1/enola/refresh"
STATUS_PATH = "/api/v1/enola/refresh/status"
# Beginning of enola's explore answer for an unknown name.
_NO_FACTS = "No facts matching"
#: The line enola puts before an answer when its receipt says the snapshot may be old:
#: "⚠️ Snapshot may be stale: shop (commit moved). Run generate_snapshot to refresh.",
#: then blank lines. The receipt is one file for the whole machine
#: (``~/.enola/receipt.json``), and the line stays after the server's own index has
#: caught up. The plugin knows what the index holds from ``index_state`` instead.
#: A stopgap: the line is matched by its words, so other words or another notice of
#: this kind make answers unreadable again. Then ``edit.classified`` logs the line in
#: ``answer_start``. The lasting fix is for the server or enola to return such notices
#: in a field of their own, outside the answer text.
_STALE_WARNING = re.compile(
    r"\A[ \t]*\u26a0\ufe0f?[ \t]*Snapshot may be stale:[^\n]*(?:\n|\Z)(?:[ \t]*\n)*"
)


class EnolaAnswer(NamedTuple):
    """What enola said about one tool call.

    ``available`` says whether enola replied, and ``is_error`` says whether it reported
    an error, including its answer for an unknown name. ``text`` holds its markdown or
    JSON. ``late_line`` holds the line for the first late answer in this session.
    ``indexed_at`` is when the server's latest build of the index started, in seconds
    since the epoch, or 0 when the server does not say.
    ``hashes`` says which content of the files the question named the answering index
    holds (cognee #7314): ``{file: sha256 or None}``, or ``{}`` when the server cannot
    say which index answered. None when the server sent none: no file was named, or
    the server is from before that field.
    """

    available: bool = False
    is_error: bool = False
    text: str = ""
    late_line: str = ""
    indexed_at: float = 0.0
    hashes: dict | None = None


class RefreshResult(NamedTuple):
    took: bool
    reason: str = ""


def strip_stale_warning(text: str) -> str:
    """``text`` without the stale-snapshot line enola may put before its answer.

    Every reader of enola's answers parses them: JSON, or markdown that starts with a
    heading. With that line first, none of them can.
    """
    return _STALE_WARNING.sub("", text, count=1)


def _read_answer_text(body: dict) -> str:
    return strip_stale_warning(str(body.get("text") or ""))


def _read_answer_hashes(body: dict):
    """``EnolaAnswer.hashes`` of the server's answer ``body``."""
    if "hashes" not in body:
        return None
    return dict(body["hashes"]) if isinstance(body["hashes"], dict) else {}


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


#: The pause of one route only: a server can have enola and not this route yet.
_STATUS_ROUTE = "refresh_status"


def _server_for_markers() -> str:
    """The server the markers are kept for: a pause is per checkout and per server, so
    pointing the hooks at another server asks it at once."""
    try:
        common = _plugin_loader.load_plugin_common_without_reexec()
        return str(common._local_api_url() or "")
    except Exception:
        return ""


def _unavailable_marker_path(checkout: str, route: str = "") -> Path:
    """The file whose change time says when ``checkout``'s server last could not answer:
    any enola question, or with ``route`` the questions of that one route."""
    key = checkout + "\n" + _server_for_markers()
    name = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return _UNAVAILABLE_FOLDER / (name + "-" + route if route else name)


def _mark_unavailable(checkout: str, route: str = "") -> None:
    try:
        _UNAVAILABLE_FOLDER.mkdir(parents=True, exist_ok=True)
        _unavailable_marker_path(checkout, route).touch()
    except OSError:
        pass  # without the marker the server is asked again: slower, not wrong


def _record_enola_unavailable(
    checkout: str, tool: str, reason: str, *, pause: bool = True, **detail
) -> None:
    """Log that the server could not answer, and do not ask it again for a while.

    A server from before these routes answers 404 to every question: without the
    pause each search would ask it, and log it, again. A server that nothing reached
    (``pause`` false) may only be starting, as at the start of a session.
    """
    append_event(_HOOK_LOG, "_enola", "unavailable", tool=tool, reason=reason, **detail)
    if pause:
        _mark_unavailable(checkout)


def _log_request_error(checkout: str, tool: str, error: Exception) -> None:
    answered = isinstance(error, urllib.error.HTTPError)
    _record_enola_unavailable(checkout, tool, "http_error", pause=answered, error=str(error)[:200])


def was_unavailable_lately(checkout: str, route: str = "") -> bool:
    try:
        paused_at = _unavailable_marker_path(checkout, route).stat().st_mtime
    except OSError:
        return False
    return time.time() - paused_at < UNAVAILABLE_SECONDS


def can_ask_enola() -> bool:
    """Whether indexing is enabled and the server can open this checkout."""
    if _code_graph.autoindex_mode() == "off":
        return False
    common = _plugin_loader.load_plugin_common_without_reexec()
    return _code_graph.server_shares_files() or common.service_url_is_local()


def ask_enola(
    checkout: str,
    tool: str,
    arguments: dict,
    *,
    session_id: str,
    prompt_id: str = "",
    agent_id: str = "",
    instead: str,
    seconds: float | None = None,
    files=(),
) -> EnolaAnswer:
    """Call one enola ``tool`` for ``checkout``.

    The wait is limited to ``seconds`` if given, or ``_server_wait.wait_seconds()``.
    ``files``, named as enola lists them, are those the answer is to say the indexed
    content of (``EnolaAnswer.hashes``).

    ``instead`` says what happened in place of the answer, for the late line:
    "this search went through unchanged". ``seconds`` is what is left of the limit
    when a hook asks more than one question.
    """
    if not can_ask_enola():
        return EnolaAnswer()
    if was_unavailable_lately(checkout):
        return EnolaAnswer()  # a state, not an event: nothing is logged per call
    common = _plugin_loader.load_plugin_common_without_reexec()
    question = {"checkout": checkout, "tool": tool, "arguments": arguments}
    if files:
        question["files"] = sorted(files)

    def request():
        return common._json_http_request(
            CALL_PATH,
            question,
            timeout=(
                _server_wait.wait_seconds()
                if seconds is None
                else max(seconds, _server_wait.MIN_REQUEST_SECONDS)
            ),
        )

    try:
        answer = _server_wait.read_within_limit(
            request,
            session_id=session_id,
            prompt_id=prompt_id,
            agent_id=agent_id,
            slow_key=checkout,
            waited_for="the code index",
            instead=instead,
            seconds=seconds,
        )
    except Exception as exc:  # a server without these routes (404), or one that is down
        _log_request_error(checkout, tool, exc)
        return EnolaAnswer()
    if answer.late:
        return EnolaAnswer(late_line=answer.line)
    body = answer.value if isinstance(answer.value, dict) else {}
    if not body.get("available"):
        reason = str(body.get("reason") or "")[:200]
        _record_enola_unavailable(checkout, tool, "available_false", server_reason=reason)
        return EnolaAnswer()
    indexed_at = body.get("indexed_at")
    return EnolaAnswer(
        True,
        bool(body.get("is_error")),
        _read_answer_text(body),
        indexed_at=float(indexed_at) if isinstance(indexed_at, (int, float)) else 0.0,
        hashes=_read_answer_hashes(body),
    )


def ask_enola_for_command_line(checkout: str, tool: str, arguments: dict, seconds: float):
    """One enola ``tool`` call for a command line, which may wait longer than a hook.

    ``(EnolaAnswer, reason)``: the reason says why enola is not available. No late
    line and no pause: a person or a subagent reads the answer of this one call.
    """
    if not can_ask_enola():
        return EnolaAnswer(), "the code index is off, or this server does not read this disk"
    common = _plugin_loader.load_plugin_common_without_reexec()
    request = {"checkout": checkout, "tool": tool, "arguments": arguments}
    try:
        body = common._json_http_request(CALL_PATH, request, timeout=seconds)
    except Exception as exc:
        return EnolaAnswer(), str(exc)[:200] or "the server did not answer"
    if not (isinstance(body, dict) and body.get("available")):
        reason = str(body.get("reason") or "") if isinstance(body, dict) else ""
        return EnolaAnswer(), reason[:200] or "the code index is not available"
    return EnolaAnswer(True, bool(body.get("is_error")), _read_answer_text(body)), ""


class EnolaCheckoutClient:
    """The questions one hook asks about one checkout, under one time limit.

    ``late_line`` is the session's first late line when one of the questions earned
    it. ``all_answered`` says whether every question got a result or enola's "no"
    for an unknown name. ``index_times`` are the build times of the indexes the
    answers came from, as the server gave them.

    ``content`` is the content the answers must come from: ``{path: sha256}``, each
    path absolute or relative to the checkout. Every question then names these files,
    and an answer from an index that holds other content of one of them, or from an
    index the server cannot name, is not handed back: the caller gets no answer, and
    ``index_behind`` is true. A status request before the questions cannot say this:
    the index can change between the two (cognee #7314). An answer without hashes,
    from a server before that field, is handed back as it is, unless
    ``needs_hashes``: the caller knows the index may be changing.
    """

    def __init__(
        self,
        checkout: str,
        *,
        session_id,
        prompt_id,
        agent_id,
        instead,
        deadline,
        content=None,
        needs_hashes: bool = False,
    ):
        self.checkout = checkout
        self.deadline = deadline
        self.late_line = ""
        self.all_answered = True
        self.index_times = set()
        self.index_behind = False
        self._who = {"session_id": session_id, "prompt_id": prompt_id, "agent_id": agent_id}
        self._instead = instead
        named = {
            _name_file_for_index(checkout, str(path)): held
            for path, held in (content or {}).items()
        }
        self._content = {file: held for file, held in named.items() if file}
        self._needs_hashes = needs_hashes

    def _is_from_content(self, answer: EnolaAnswer) -> bool:
        if answer.hashes is None:
            return not self._needs_hashes
        return all(answer.hashes.get(file) == held for file, held in self._content.items())

    def ask(self, tool: str, arguments: dict) -> EnolaAnswer:
        answer = ask_enola(
            self.checkout,
            tool,
            arguments,
            instead=self._instead,
            seconds=_server_wait.seconds_left(self.deadline),
            files=tuple(self._content),
            **self._who,
        )
        if answer.available and not self._is_from_content(answer):
            self.index_behind = True
            answer = EnolaAnswer()
        self.late_line = self.late_line or answer.late_line
        settled = answer.available and (not answer.is_error or answer.text.startswith(_NO_FACTS))
        self.all_answered = self.all_answered and settled
        if answer.available and answer.indexed_at:
            self.index_times.add(answer.indexed_at)
        return answer

    def answered_from_another_index(self, indexed_at) -> bool:
        """Whether an answer came from an index other than the one built at ``indexed_at``,
        the time ``index_state`` gave. False when the server does not say."""
        return bool(indexed_at) and any(time != indexed_at for time in self.index_times)


def request_enola_refresh(
    checkout: str, *, seconds: float | None = None, after_change: bool = False
) -> RefreshResult:
    """Ask the server for a new index of ``checkout``.

    The result says whether the server took the request and carries the server
    reason when it explicitly refused.

    The server answers at once and builds the index in the background, and enola
    answers from the earlier index meanwhile. So a request says nothing about the age
    of an answer: the date of a ``snapshot_receipt`` and its ``indexed_at`` do.

    At most one request is sent every ``REFRESH_EVERY_SECONDS``, because a search
    that finds the index old would otherwise ask again each time. ``after_change``
    is for the edits area (SDK-2026a): the request follows a change that was just
    recorded, so it is sent even within that time. Without it, the index would not
    get a second edit made within 30 s of the first, and that edit would stay
    ``unknown``.
    """
    if not can_ask_enola():
        return RefreshResult(False)
    if was_unavailable_lately(checkout):
        return RefreshResult(False)
    common = _plugin_loader.load_plugin_common_without_reexec()
    marker = "refresh:" + checkout
    if not after_change and _server_wait.is_marker_recent(marker, REFRESH_EVERY_SECONDS):
        return RefreshResult(False)

    limit = _server_wait.wait_seconds() if seconds is None else seconds

    def request():
        return common._json_http_request(
            REFRESH_PATH,
            {"checkout": checkout},
            timeout=max(limit, _server_wait.MIN_REQUEST_SECONDS),
        )

    try:
        body = bounded_call(request, limit)
    except TimeoutError:
        _server_wait.touch_marker(marker)
        return RefreshResult(False)
    except Exception as exc:
        _log_request_error(checkout, "refresh", exc)
        if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
            _mark_unavailable(checkout, NO_ROUTES)
            return RefreshResult(False, NO_ROUTES)
        return RefreshResult(False)
    if not (isinstance(body, dict) and body.get("available")):
        reason = str(body.get("reason") or "") if isinstance(body, dict) else ""
        _record_enola_unavailable(
            checkout, "refresh", "available_false", server_reason=reason[:200]
        )
        return RefreshResult(False, reason)
    _server_wait.touch_marker(marker)
    return RefreshResult(True)


def _name_file_for_index(checkout: str, path: str) -> str:
    """``path`` as enola lists a file: relative to ``checkout``, with forward slashes.

    "" for a file outside the checkout. The server refuses a whole request for one
    path in another form (absolute, with ``..`` or ``./``), so such a path is not sent.
    """
    if os.path.isabs(path):
        try:
            path = os.path.relpath(path, checkout)
        except ValueError:  # another drive on Windows: not in this checkout
            return ""
    name = posixpath.normpath(path.replace(os.sep, "/"))
    outside = name in (".", "..") or name.startswith("../") or posixpath.isabs(name)
    return "" if outside or "\\" in name else name


def _describe_unknown_index(files: list, error: str) -> dict:
    """The state of an index that could not be asked: no hash, and why."""
    return {
        "hashes": dict.fromkeys(files),
        "indexed_at": None,
        "refreshing": False,
        "last_error": error or "the code index is not available",
    }


def index_state(checkout: str, files, seconds: float | None = None) -> dict:
    """Which content of each of ``files`` the index of ``checkout`` holds (SDK-2026a).

    ``{"hashes": {path: sha256 or None}, "indexed_at": float or None, "refreshing": bool,
    "last_error": str or None}``.
    ``hashes`` has every path as it was given, absolute or relative to the checkout:
    the SHA-256 of the file's content as indexed, or None for a file the index does
    not have, and for a file outside the checkout. A file is in the index as it is on
    disk when the two hashes are equal; an edit is only classified then.
    ``indexed_at`` is when the build of that index started, the time enola's answers
    carry: an answer with another time came from another index. None when the server
    does not say. ``refreshing`` says a new index is being built or was asked for.

    When the server cannot say (it does not read this disk, has no such route, or
    did not answer in ``seconds``), every hash is None and ``last_error`` says why,
    so that a caller waiting for the index stops waiting.

    The same when the server reports that its last load or build failed. Its hashes
    may then be those of an index enola no longer answers from, and a caller that
    took them would ask enola about the wrong side of an edit, with no error to show
    it. "Unknown" is the only safe answer.
    """
    files = [str(each) for each in files]
    if not can_ask_enola() or was_unavailable_lately(checkout):
        return _describe_unknown_index(files, "")
    if was_unavailable_lately(checkout, _STATUS_ROUTE):
        return _describe_unknown_index(files, "this server cannot say what its index holds")
    common = _plugin_loader.load_plugin_common_without_reexec()
    named = {each: _name_file_for_index(checkout, each) for each in files}
    request = {"checkout": checkout, "files": sorted(set(named.values()) - {""})}
    limit = _server_wait.wait_seconds() if seconds is None else max(seconds, 0.05)
    try:
        body = common._json_http_request(STATUS_PATH, request, timeout=limit)
    except Exception as exc:
        # A server with enola and without this route answers 404. Only this question
        # is left alone then: the pause of every enola question would switch off the
        # answers the reads area gets from the same server. Any other error is of this
        # one request, and the next one is sent.
        error = str(exc)[:200]
        _record_enola_unavailable(checkout, _STATUS_ROUTE, "http_error", pause=False, error=error)
        if isinstance(exc, urllib.error.HTTPError) and exc.code in (404, 405):
            _mark_unavailable(checkout, _STATUS_ROUTE)
        return _describe_unknown_index(files, error)
    if not (isinstance(body, dict) and body.get("available")):
        # The server cannot serve this checkout at all: true of every enola question.
        reason = str(body.get("reason") or "")[:200] if isinstance(body, dict) else ""
        _record_enola_unavailable(checkout, _STATUS_ROUTE, "available_false", server_reason=reason)
        return _describe_unknown_index(files, reason)
    last_error = str(body.get("last_error") or "")[:200] or None
    held = body.get("hashes") if isinstance(body.get("hashes"), dict) else {}
    if last_error:
        held = {}  # see the docstring: these may describe an index enola has left
    indexed_at = body.get("indexed_at")
    return {
        "hashes": {each: held.get(named[each]) or None for each in files},
        "indexed_at": float(indexed_at) if isinstance(indexed_at, (int, float)) else None,
        "refreshing": bool(body.get("refreshing")),
        "last_error": last_error,
    }


# ---------------------------------------------------------------------------
# The checkout
# ---------------------------------------------------------------------------

#: How long git has outside a hook's own limit (session start).
_GIT_SECONDS = 2.0


def find_checkout(cwd: str, deadline: float | None = None) -> str:
    """The checkout containing ``cwd``, as a real path.

    Return an empty string outside git or when git is late. Session start passes
    no deadline, so git gets ``_GIT_SECONDS``.
    """
    folder = cwd or os.getcwd()
    if deadline is None:
        deadline = time.monotonic() + _GIT_SECONDS
    try:
        root = _code_graph.git_repo_root(folder, deadline=deadline)
    except TimeoutError:
        root = ""
    return root
