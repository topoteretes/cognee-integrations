"""Ask enola, the code analyser, about a checkout through the Cognee server (SDK-2025).

The local Cognee server keeps one enola process per checkout (cognee SDK-2021).
``ask_enola`` sends it one tool call through ``POST /api/v1/enola/call`` and waits at
most ``_server_wait``'s 2 s. ``EnolaQuestions`` is a hook's several questions about
one checkout under one limit. ``request_enola_refresh`` asks for a new index of a
checkout, which the server builds in the background; a session asks at its start, so
that the first question does not wait for the checkout to load, and a read hook asks
when it finds the index older than the files.

enola cannot answer when the server does not read this disk (Cognee Cloud), when it
does not accept local paths (``ACCEPT_LOCAL_FILE_PATH``), or when it predates these
routes and answers 404. None of that is a failure: the caller gets ``available``
false, logs nothing to chat, and lets its tool call through.

enola answers from its earlier index while it builds a new one, and that index can
date from an earlier session. ``_index_age.is_index_older_than_files`` compares the
index's own date with the files on disk, so that an answer about older code is never given.
"""

from __future__ import annotations

import hashlib
import os
import time
import urllib.error
from pathlib import Path
from typing import NamedTuple

import _code_graph
import _plugin_loader
import _server_wait
from _deadlines import bounded_call
from _file_lock import file_lock
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
# This marker is per checkout. The breaker in _cognee_client is per server and
# shared by prompt and skill recall. It counts only unreachable servers and 5xx
# responses. A server can return 404 for enola while still serving recall.
_PAUSES = Path.home() / ".cognee-plugin" / "claude-code" / "enola-unavailable"
#: After a server could not answer for a checkout, it is not asked again for this long.
UNAVAILABLE_SECONDS = 300
REFRESH_EVERY_SECONDS = 30
CALL_PATH = "/api/v1/enola/call"
REFRESH_PATH = "/api/v1/enola/refresh"
# Beginning of enola's explore answer for an unknown name.
_NO_FACTS = "No facts matching"


class EnolaAnswer(NamedTuple):
    """What enola said about one tool call.

    ``available`` is false when enola could not be asked or did not answer in time;
    ``line`` is then the session's first late line, if this is it. ``is_error`` is
    enola's own "no": it knows the checkout and has nothing for this question, such
    as a name it does not know. ``text`` is its markdown or JSON.
    """

    available: bool = False
    is_error: bool = False
    text: str = ""
    line: str = ""


class RefreshResult(NamedTuple):
    took: bool
    reason: str = ""


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


def _find_pause_marker(checkout: str) -> Path:
    """The file whose change time says when ``checkout``'s server last could not answer."""
    return _PAUSES / hashlib.sha256(checkout.encode("utf-8")).hexdigest()[:16]


def log_and_pause_unavailable(
    checkout: str, tool: str, reason: str, *, pause: bool = True, **detail
) -> None:
    """Log that the server could not answer, and do not ask it again for a while.

    A server from before these routes answers 404 to every question: without the
    pause each search would ask it, and log it, again. A server that nothing reached
    (``pause`` false) may only be starting, as at the start of a session.
    """
    append_event(_HOOK_LOG, "_enola", "unavailable", tool=tool, reason=reason, **detail)
    if not pause:
        return
    try:
        _PAUSES.mkdir(parents=True, exist_ok=True)
        _find_pause_marker(checkout).touch()
    except OSError:
        pass  # without the marker the server is asked again: slower, not wrong


def _log_request_error(checkout: str, tool: str, error: Exception) -> None:
    answered = isinstance(error, urllib.error.HTTPError)
    log_and_pause_unavailable(checkout, tool, "http_error", pause=answered, error=str(error)[:200])


def was_unavailable_lately(checkout: str) -> bool:
    try:
        paused_at = _find_pause_marker(checkout).stat().st_mtime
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
) -> EnolaAnswer:
    """Call one enola ``tool`` for ``checkout`` and wait at most 2 s for its answer.

    ``instead`` says what happened in place of the answer, for the late line:
    "this search went through unchanged". ``seconds`` is what is left of the limit
    when a hook asks more than one question.
    """
    if not can_ask_enola():
        return EnolaAnswer()
    if was_unavailable_lately(checkout):
        return EnolaAnswer()  # a state, not an event: nothing is logged per call
    common = _plugin_loader.load_plugin_common_without_reexec()

    def request():
        return common._json_http_request(
            CALL_PATH,
            {"checkout": checkout, "tool": tool, "arguments": arguments},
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
        return EnolaAnswer(line=answer.line)
    body = answer.value if isinstance(answer.value, dict) else {}
    if not body.get("available"):
        reason = str(body.get("reason") or "")[:200]
        log_and_pause_unavailable(checkout, tool, "available_false", server_reason=reason)
        return EnolaAnswer()
    return EnolaAnswer(True, bool(body.get("is_error")), str(body.get("text") or ""))


class EnolaQuestions:
    """The questions one hook asks about one checkout, under one time limit.

    ``late_line`` is the session's first late line when one of the questions earned
    it. ``all_answered`` says whether every question got a result or enola's "no"
    for an unknown name.
    """

    def __init__(self, checkout: str, *, session_id, prompt_id, agent_id, instead, deadline):
        self.checkout = checkout
        self.deadline = deadline
        self.late_line = ""
        self.all_answered = True
        self._who = {"session_id": session_id, "prompt_id": prompt_id, "agent_id": agent_id}
        self._instead = instead

    def ask(self, tool: str, arguments: dict) -> EnolaAnswer:
        answer = ask_enola(
            self.checkout,
            tool,
            arguments,
            instead=self._instead,
            seconds=_server_wait.seconds_left(self.deadline),
            **self._who,
        )
        self.late_line = self.late_line or answer.line
        settled = answer.available and (not answer.is_error or answer.text.startswith(_NO_FACTS))
        self.all_answered = self.all_answered and settled
        return answer


def request_enola_refresh(checkout: str, *, seconds: float | None = None) -> RefreshResult:
    """Ask the server for a new index of ``checkout``.

    The result says whether the server took the request and carries the server
    reason when it explicitly refused.

    The server answers at once and builds the index in the background, and enola
    answers from the earlier index meanwhile. So a request says nothing about the age
    of an answer: ``_index_age.parse_snapshot_time`` of a ``snapshot_receipt`` does.
    """
    if not can_ask_enola():
        return RefreshResult(False)
    # A read and SessionStart can both observe an expired marker. Claim the
    # checkout without waiting so only one hook sends a request and updates it.
    lock_path = _find_pause_marker(checkout).with_suffix(".refresh.lock")
    try:
        with file_lock(lock_path) as acquired:
            if acquired:
                return _refresh_if_due(checkout, seconds)
    except OSError:
        pass
    return RefreshResult(False)


def _refresh_if_due(checkout: str, seconds: float | None) -> RefreshResult:
    if was_unavailable_lately(checkout):
        return RefreshResult(False)
    common = _plugin_loader.load_plugin_common_without_reexec()
    marker = "refresh:" + checkout
    if _server_wait.is_marker_recent(marker, REFRESH_EVERY_SECONDS):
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
        return RefreshResult(False)
    if not (isinstance(body, dict) and body.get("available")):
        reason = str(body.get("reason") or "") if isinstance(body, dict) else ""
        log_and_pause_unavailable(
            checkout, "refresh", "available_false", server_reason=reason[:200]
        )
        return RefreshResult(False, reason)
    _server_wait.touch_marker(marker)
    return RefreshResult(True)


# ---------------------------------------------------------------------------
# The checkout
# ---------------------------------------------------------------------------

#: How long git has outside a hook's own limit (session start).
_GIT_SECONDS = 2.0


def find_checkout(cwd: str, deadline: float | None = None) -> str:
    """The checkout containing ``cwd``, as a real path.

    Return an empty string outside git or when git is late. Session start passes
    no deadline, so git gets 2 s.
    """
    folder = cwd or os.getcwd()
    if deadline is None:
        deadline = time.monotonic() + _GIT_SECONDS
    try:
        root = _code_graph.git_repo_root(folder, deadline=deadline)
    except TimeoutError:
        root = ""
    return root
