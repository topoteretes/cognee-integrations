"""How long a hook waits for the Cognee server inside a turn (SDK-2022).

A synchronous hook holds Claude Code while it runs. So a hook that asks the
server something during a turn goes through ``read_within_limit``, which waits at most
``wait_seconds()``: 2 s, or ``COGNEE_HOOK_SERVER_WAIT``. The wait counts from
the request, not from the hook's start. A late answer is dropped and the hook
adds nothing, so the prompt or the tool call goes through unchanged. The first
late answer in a session comes back as one problem line for the hook to show
(through the turn's budget, ``_turn_lines``); later ones only reach hook.log. A hook
inside a subagent passes its ``agent_id``: the user does not see a line sent from
there, so the line waits for the next Stop of the main conversation.

A late answer pauses the same slow_key for 60 s. Calls during the pause do not wait.

For reads only: a late request is not cancelled, so a write could still land
after the hook has moved on (``_deadlines.bounded_call``).
"""

from __future__ import annotations

import hashlib
import math
import os
import time
from pathlib import Path
from typing import Any, Callable, NamedTuple

import _messages
import _turn_lines
from _deadlines import bounded_call
from _injection_ledger import session_dir
from _logfiles import append_event

#: How long a hook waits for the server unless ``COGNEE_HOOK_SERVER_WAIT`` says otherwise.
DEFAULT_SECONDS = 2.0
ENV_WAIT = "COGNEE_HOOK_SERVER_WAIT"
#: A longer wait than this is taken for a mistake, and the default applies.
_MAX_SECONDS = 60.0
#: Requests and git need a positive timeout even after ``seconds_left`` reaches zero.
MIN_REQUEST_SECONDS = 0.05

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_LATE_MARKER = "server-late"


class Answer(NamedTuple):
    """What ``read_within_limit`` got: the server's ``value``, or ``late`` with its ``line``."""

    value: Any = None
    late: bool = False
    line: str = ""


def wait_seconds() -> float:
    """The longest wait for the server, in seconds: ``COGNEE_HOOK_SERVER_WAIT`` or 2."""
    try:
        value = float(os.environ.get(ENV_WAIT, "").strip())
    except ValueError:
        return DEFAULT_SECONDS
    return value if math.isfinite(value) and 0 < value <= _MAX_SECONDS else DEFAULT_SECONDS


def start_deadline() -> float:
    """The moment a hook's limit for the server ends, on the monotonic clock."""
    return time.monotonic() + wait_seconds()


def seconds_left(deadline: float) -> float:
    """What is left of a limit that ends at ``deadline``; 0 when it is over."""
    return max(deadline - time.monotonic(), 0.0)


SLOW_SECONDS = 60
_MARKERS = Path.home() / ".cognee-plugin" / "claude-code" / "markers"


def _marker_path(key: str) -> Path:
    return _MARKERS / hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def touch_marker(key: str) -> None:
    try:
        _MARKERS.mkdir(parents=True, exist_ok=True)
        _marker_path(key).touch()
    except OSError:
        pass


def is_marker_recent(key: str, seconds: float) -> bool:
    try:
        return time.time() - _marker_path(key).stat().st_mtime < seconds
    except OSError:
        return False


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "_server_wait", event, **detail)


def _claim_first_late_line(session_id: str) -> bool:
    """Claim the session's one late line: True for the first caller only."""
    if not session_id:
        return False
    try:
        folder = session_dir(session_id)
        folder.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(folder / _LATE_MARKER), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    except (OSError, ValueError):
        return False  # no record to keep it once: the log has every late answer
    os.close(fd)
    return True


def read_within_limit(
    request: Callable[[], Any],
    *,
    session_id: str,
    prompt_id: str = "",
    agent_id: str = "",
    waited_for: str,
    instead: str,
    seconds: float | None = None,
    hook_seconds: float | None = None,
    slow_key: str = "",
) -> Answer:
    """Run ``request`` (a read) and wait for it at most ``wait_seconds()``.

    ``waited_for`` names who did not answer and ``instead`` what happened in its place,
    for the line: ``Cognee · the code index did not answer in 2 s; this read went
    through unchanged``. ``agent_id`` is the subagent the hook runs in, if any. An
    error ``request`` raises is the caller's, also a ``TimeoutError`` of its own (a
    socket that timed out): only this function's limit makes an answer late.

    A hook that asks several questions shares one limit among them and passes what is
    left as ``seconds``. The line names the whole limit either way: ``wait_seconds()``,
    or ``hook_seconds`` from a hook whose limit is another one. A late answer
    pauses later requests with the same nonempty ``slow_key`` for a minute. A request
    with less than ``MIN_REQUEST_SECONDS`` left is not sent: it comes back as an empty
    ``late`` answer, without a pause or a line, because the server was never asked.
    """
    if slow_key and is_marker_recent(slow_key, SLOW_SECONDS):
        return Answer(late=True)
    limit = wait_seconds() if seconds is None else seconds
    if limit < MIN_REQUEST_SECONDS:
        _log(
            "skipped",
            reason="no_time_left",
            what=waited_for,
            limit_s=limit,
            prompt_id=prompt_id,
            **({"agent_id": agent_id} if agent_id else {}),
        )
        return Answer(late=True)
    started = time.monotonic()

    def run():
        try:
            return True, request()
        except Exception as exc:
            return False, exc

    try:
        answered, value = bounded_call(run, limit)
    except TimeoutError:
        answered = None
    if answered is not None:
        if not answered:
            raise value
        return Answer(value=value)

    if slow_key:
        touch_marker(slow_key)
    first = _claim_first_late_line(session_id)
    _log(
        "late",
        what=waited_for,
        waited_s=round(time.monotonic() - started, 3),
        limit_s=limit,
        first=first,
        prompt_id=prompt_id,
        **({"agent_id": agent_id} if agent_id else {}),
    )
    if not first:
        return Answer(late=True)
    whole = wait_seconds() if hook_seconds is None else hook_seconds
    line = _messages.line(f"{waited_for} did not answer in {whole:g} s; {instead}")
    shown = _turn_lines.admit_chat_line(session_id, prompt_id, "problem", line, agent_id=agent_id)
    return Answer(late=True, line=shown)
