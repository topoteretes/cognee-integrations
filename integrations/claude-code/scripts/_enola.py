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
date from an earlier session. ``is_index_older_than_files`` compares the index's own
date with the files on disk, so that an answer about older code is never given.
"""

from __future__ import annotations

import calendar
import hashlib
import os
import re
import subprocess
import time
import urllib.error
from pathlib import Path
from typing import NamedTuple

import _plugin_loader
import _server_wait
from _deadlines import bounded_call
from _logfiles import append_event
from _read_intent import resolve_path

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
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


def _does_server_read_this_disk(common) -> bool:
    """Whether the server is one that can open the checkout: a local one, or one that
    is declared to share these files (``COGNEE_CODE_SERVER_SHARES_FILES``)."""
    shares = str(os.environ.get("COGNEE_CODE_SERVER_SHARES_FILES", "") or "").strip().lower()
    return shares in ("1", "true", "yes", "on") or common.service_url_is_local()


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
    common = _plugin_loader.load_plugin_common_without_reexec()
    if not _does_server_read_this_disk(common) or was_unavailable_lately(checkout):
        return EnolaAnswer()  # a state, not an event: nothing is logged per call

    def request():
        return common._json_http_request(
            CALL_PATH,
            {"checkout": checkout, "tool": tool, "arguments": arguments},
            timeout=_server_wait.wait_seconds() if seconds is None else max(seconds, 0.05),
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


def request_enola_refresh(checkout: str, *, seconds: float | None = None) -> bool:
    """Ask the server for a new index of ``checkout``; True when it took the request.

    The server answers at once and builds the index in the background, and enola
    answers from the earlier index meanwhile. So a request says nothing about the age
    of an answer: ``parse_snapshot_time`` of a ``snapshot_receipt`` does.
    """
    common = _plugin_loader.load_plugin_common_without_reexec()
    if not _does_server_read_this_disk(common) or was_unavailable_lately(checkout):
        return False
    marker = "refresh:" + checkout
    if _server_wait.is_marker_recent(marker, REFRESH_EVERY_SECONDS):
        return False

    limit = _server_wait.wait_seconds() if seconds is None else seconds

    def request():
        return common._json_http_request(
            REFRESH_PATH, {"checkout": checkout}, timeout=max(limit, 0.05)
        )

    try:
        body = bounded_call(request, limit)
    except TimeoutError:
        _server_wait.touch_marker(marker)
        return False
    except Exception as exc:
        _log_request_error(checkout, "refresh", exc)
        return False
    if not (isinstance(body, dict) and body.get("available")):
        reason = str((body or {}).get("reason") or "")[:200] if isinstance(body, dict) else ""
        log_and_pause_unavailable(checkout, "refresh", "available_false", server_reason=reason)
        return False
    _server_wait.touch_marker(marker)
    return True


# ---------------------------------------------------------------------------
# The checkout, and the age of its index
# ---------------------------------------------------------------------------

#: How long git has outside a hook's own limit (session start).
_GIT_SECONDS = 2.0
_GENERATED = re.compile(r"\*\*Generated:\*\* (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")


def run_git(folder: str, seconds: float, *args: str) -> str:
    """git's output for ``args`` in ``folder``, within ``seconds``.

    Raises OSError when git fails or does not answer in that time, so that "no
    output" is never taken for "no change". The plugin's other git helpers either
    turn a failure into an empty answer or live in modules too heavy for a hook that
    runs before every search.
    """
    try:
        done = subprocess.run(
            ["git", "-C", folder, *args],
            capture_output=True,
            text=True,
            timeout=max(seconds, 0.05),
        )
    except subprocess.SubprocessError as exc:
        raise OSError(str(exc)[:200]) from exc
    if done.returncode:
        raise OSError(done.stderr.strip()[:200])
    return done.stdout


def find_checkout(cwd: str, seconds: float = _GIT_SECONDS) -> str:
    """The checkout that contains ``cwd``, in the one form paths have in this area.

    The folder itself outside git, or when git does not answer in time. Session
    start and the read hooks both name the checkout to the server with this.
    """
    folder = cwd or os.getcwd()
    try:
        root = run_git(folder, seconds, "rev-parse", "--show-toplevel").strip()
    except OSError:
        root = ""
    return resolve_path(root or folder, folder)


def parse_snapshot_time(text: str) -> float:
    """When enola built the index it answers from, in epoch seconds; 0 when unknown.

    Read from the answer of ``snapshot_receipt``, which dates the index to the second.
    """
    match = _GENERATED.search(text or "")
    if not match:
        return 0.0
    return float(calendar.timegm(time.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ")))


def _find_git_index_file(checkout: str) -> str:
    """The path of git's own index file.

    Git rewrites it on add, restore, commit, checkout, stash, reset and when
    git status refreshes it.

    Found without starting git, which on some machines takes a good part of the
    hook's limit: in ``.git``, or for a worktree in the folder its ``.git`` file names.
    """
    git_dir = os.path.join(checkout, ".git")
    if os.path.isfile(git_dir):
        with open(git_dir, encoding="utf-8") as pointer:
            named = pointer.read().strip()
        if not named.startswith("gitdir:"):
            raise OSError("not a git checkout")
        git_dir = os.path.join(checkout, named[len("gitdir:") :].strip())
    return os.path.join(git_dir, "index")


def _list_changed_files(checkout: str, seconds: float) -> list:
    """What may differ from an index of ``checkout``: files git sees as changed, deleted
    or new, and the path of git's own index file."""
    listed = run_git(
        checkout, seconds, "ls-files", "--modified", "--others", "--exclude-standard", "-z"
    ).split("\0")
    changed = [os.path.join(checkout, name) for name in listed if name]
    return [*changed, _find_git_index_file(checkout)]


def _read_change_time(path: str) -> int:
    """When ``path`` last changed, to the second. For a file that is gone, when its
    folder last changed: deleting a file changes the folder it was in."""
    while not os.path.lexists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return int(os.stat(path).st_mtime)


def is_index_older_than_files(indexed_at: float, checkout: str, path: str, deadline: float) -> bool:
    """Whether ``path``, or without it anything in ``checkout``, is newer than the index.

    Raises OSError when the age cannot be determined, for example when there is no
    index time or git fails to answer within the deadline.
    """
    if not indexed_at:
        raise OSError("index age unknown")
    seconds = _server_wait.seconds_left(deadline)
    paths = [path] if path else _list_changed_files(checkout, seconds)
    # enola dates its index to the second: a change in that second counts as later.
    return any(_read_change_time(each) >= int(indexed_at) for each in paths)
