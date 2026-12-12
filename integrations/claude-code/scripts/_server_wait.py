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

For reads only: a late request is not cancelled, so a write could still land
after the hook has moved on (``_deadlines.bounded_call``).
"""

from __future__ import annotations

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


def load_plugin_common_without_reexec():
    """The plugin's common module, for a hook that has already read its input.

    Loading ``_plugin_common`` starts a hook again under the plugin's own Python
    when there is one (local mode). A hook that has read its input by then would
    find none at its second start, so this switches that off for the process. What
    such a hook then asks the server needs only the standard library. It lives here
    because it cannot live in the module it loads, and every hook that needs it
    reaches the server through this one.
    """
    os.environ["COGNEE_PLUGIN_IN_VENV"] = "1"
    import _plugin_common

    return _plugin_common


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
) -> Answer:
    """Run ``request`` (a read) and wait for it at most ``wait_seconds()``.

    ``waited_for`` names who did not answer and ``instead`` what happened in its place,
    for the line: ``Cognee · the code index did not answer in 2 s; this read went
    through unchanged``. ``agent_id`` is the subagent the hook runs in, if any. An
    error ``request`` raises is the caller's, also a ``TimeoutError`` of its own (a
    socket that timed out): only this function's limit makes an answer late.

    A hook that asks several questions shares one limit among them and passes what is
    left as ``seconds``. The line names the whole limit either way.
    """
    limit = wait_seconds() if seconds is None else seconds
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
    line = _messages.line(f"{waited_for} did not answer in {wait_seconds():g} s; {instead}")
    shown = _turn_lines.admit_chat_line(session_id, prompt_id, "problem", line, agent_id=agent_id)
    return Answer(late=True, line=shown)
