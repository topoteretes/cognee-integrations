"""How long a hook waits for the Cognee server inside a turn (SDK-2022).

A synchronous hook holds Claude Code while it runs. So a hook that asks the
server something during a turn goes through ``call``, which waits at most
``wait_seconds()``: 2 s, or ``COGNEE_HOOK_SERVER_WAIT``. The wait counts from
the request, not from the hook's start. A late answer is dropped and the hook
adds nothing, so the prompt or the tool call goes through unchanged. The first
late answer in a session comes back as one problem line for the hook to show
(through the turn's budget, ``_turn_lines``); later ones only reach hook.log.

For reads only: a late request is not cancelled, so a write could still land
after the hook has moved on (``_deadlines.bounded_call``).
"""

from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from typing import Any, Callable, NamedTuple

import _messages
import _turn_lines
from _deadlines import bounded_call
from _injection_ledger import session_dir
from _logfiles import append_line, log_stamp
from event_names import event_fields

#: How long a hook waits for the server unless ``COGNEE_HOOK_SERVER_WAIT`` says otherwise.
DEFAULT_SECONDS = 2.0
ENV = "COGNEE_HOOK_SERVER_WAIT"
#: A longer wait than this is taken for a mistake, and the default applies.
_MAX_SECONDS = 60.0

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_MARK = "server-late"


class Answer(NamedTuple):
    """What ``call`` got: the server's ``value``, or ``late`` with the ``line`` to show."""

    value: Any = None
    late: bool = False
    line: str = ""


def wait_seconds() -> float:
    """The longest wait for the server, in seconds: ``COGNEE_HOOK_SERVER_WAIT`` or 2."""
    try:
        value = float(os.environ.get(ENV, "").strip())
    except ValueError:
        return DEFAULT_SECONDS
    return value if math.isfinite(value) and 0 < value <= _MAX_SECONDS else DEFAULT_SECONDS


def _log(event: str, **detail) -> None:
    try:
        fields = event_fields(event, "_server_wait")
        line = {"ts": log_stamp(), "pid": os.getpid(), "event": event, **fields, "detail": detail}
        append_line(_HOOK_LOG, json.dumps(line, default=str))
    except Exception:
        pass


def _first_in_session(session_id: str) -> bool:
    """Claim the session's one late line: True for the first caller only."""
    if not session_id:
        return False
    try:
        folder = session_dir(session_id)
        folder.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(folder / _MARK), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    except (OSError, ValueError):
        return False  # no record to keep it once: the log has every late answer
    os.close(fd)
    return True


def call(
    request: Callable[[], Any],
    *,
    session_id: str,
    prompt_id: str = "",
    what: str,
    instead: str,
    seconds: float | None = None,
) -> Answer:
    """Run ``request`` (a read) and wait for it at most ``wait_seconds()``.

    ``what`` names who did not answer and ``instead`` what happened in its place,
    for the line: ``Cognee · the code index did not answer in 2 s; this read went
    through unchanged``. An error ``request`` raises is the caller's, as before.
    """
    limit = wait_seconds() if seconds is None else seconds
    started = time.monotonic()
    try:
        return Answer(value=bounded_call(request, limit))
    except TimeoutError:
        pass
    first = _first_in_session(session_id)
    _log(
        "late",
        what=what,
        waited_s=round(time.monotonic() - started, 3),
        limit_s=limit,
        first=first,
        prompt_id=prompt_id,
    )
    if not first:
        return Answer(late=True)
    line = _messages.line(f"{what} did not answer in {limit:g} s; {instead}")
    return Answer(late=True, line=_turn_lines.admit(session_id, prompt_id, "problem", line))
