"""Decision types, record keys, log events and chat lines shared by the read hooks.

The gate loads this module before every Bash command. Keep all other imports
inside the functions that need them.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


class Denial(NamedTuple):
    """``reason`` is the text for Claude; ``line`` the one for the user, ``""`` if not shown."""

    reason: str
    line: str = ""


class ContextAddition(NamedTuple):
    """The call goes through: ``context`` is added for Claude, ``line`` shown to the user."""

    context: str = ""
    line: str = ""


class ReadCall(NamedTuple):
    """One tool call as the decision needs it: whose it is, and until when it may wait."""

    session_id: str
    context: str  # "main", or "agent-<id>": the record of this context
    agent_id: str
    prompt_id: str
    tool: str
    cwd: str
    deadline: float
    # The caller shows one line for several decisions (a chain of reads, SDK-2134):
    # ``admit_line`` hands the line back uncounted, for the caller to admit.
    defer_lines: bool = False
    # The number of parts of the Bash chain this decision is for, 0 outside a chain of
    # several parts: each part logs its own events, and ``chain`` says they are one call.
    chain_parts: int = 0


def log_read_event(event: str, call: ReadCall | None = None, **detail) -> None:
    """Log ``event`` with ``detail``; with ``call``, also its ``tool`` and ``chain``."""
    from _logfiles import append_event

    if call is not None:
        detail = {"tool": call.tool, **detail}
        if call.chain_parts:
            detail["chain"] = call.chain_parts
    append_event(_HOOK_LOG, "_read_gate", event, **detail)


OVERVIEW_KEY = "overview"


def search_key(name: str) -> str:
    return "search:" + name


def map_key(path: str) -> str:
    return "map:" + path


def repeat_key(path: str, stamp: dict, kind: str) -> str:
    """One claim for a whole read and one for ranges, for this version of a file."""
    return "repeat:{}:{}:{}:{}".format(path, stamp["size"], stamp["mtime_ns"], kind)


def memory_key(query: str) -> str:
    import hashlib

    return "memory:" + hashlib.sha256(query.encode("utf-8")).hexdigest()[:16]


def admit_line(call: ReadCall, kind: str, line: str) -> str:
    """Return the line if the turn admits it now; uncounted when ``call.defer_lines``."""
    if call.defer_lines:
        return line
    import _turn_lines

    return _turn_lines.admit_chat_line(
        call.session_id, call.prompt_id, kind, line, agent_id=call.agent_id
    )
