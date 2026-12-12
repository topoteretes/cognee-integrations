"""Types and logging shared by the read gate and its answer builders.

The gate loads this module before every Bash command. Keep all other imports
inside the functions that need them.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


class Refusal(NamedTuple):
    """``reason`` is the text for Claude; ``line`` the one for the user, ``""`` if not shown."""

    reason: str
    line: str = ""


class Addition(NamedTuple):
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


def log_read_event(event: str, **detail) -> None:
    from _logfiles import append_event

    append_event(_HOOK_LOG, "_read_gate", event, **detail)
