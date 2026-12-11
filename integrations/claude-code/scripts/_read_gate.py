"""What happens to one read before it runs (SDK-2025).

``decide_read`` takes the payload of a PreToolUse hook and returns what the hook does
about the call, or None when the call goes through untouched:

- a ``Refusal`` for a read of content this context has already read and that has not
  changed since: a whole file of ``MIN_REPEAT_BYTES`` or more, or a range of lines
  inside the lines already read;
- an ``Addition`` for a text search, ``git log`` or ``git blame``: the call goes
  through, and Claude also gets what memory holds about that text or file, with one
  line for the user. The server has ``_server_wait``'s 2 s for it; a late answer adds
  nothing.

Each happens once per context: the same read sent again goes through, and so does
every later one while the file stays as it is (``_claim_refusal``); memory about a
text is added the first time it is searched. The record of what a context has read
and been given is ``_context_record``, kept apart for the main conversation and each
subagent. ``COGNEE_CODING_READS=false`` turns the area off. Any failure lets the call
through and only reaches hook.log.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import NamedTuple

from _read_intent import FileRead, History, Search, classify_read_intent

#: A repeated read of a whole file is refused from this size on.
MIN_REPEAT_BYTES = 4 * 1024
#: A shorter search text says too little to recall anything by.
MIN_MEMORY_QUERY = 3
#: How much memory one search or history lookup adds: hits, and characters of each.
MEMORY_HITS = 3
MEMORY_HIT_CHARS = 400

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


class Refusal(NamedTuple):
    """``reason`` is the text for Claude; ``line`` the one for the user, ``""`` if not shown."""

    reason: str
    line: str = ""


class Addition(NamedTuple):
    """The call goes through: ``context`` is added for Claude, ``line`` shown to the user."""

    context: str = ""
    line: str = ""


def _log(event: str, **detail) -> None:
    from _logfiles import append_event

    append_event(_HOOK_LOG, "_read_gate", event, **detail)


def _claim_refusal(session_id: str, context: str, key: str) -> bool:
    """True the first time ``key`` is refused in ``context``, and never again.

    This is the one place that says how often a refusal happens.
    """
    import _context_record as record

    return record.record_handled_target(session_id, context, key)


def _lines_read_before(intent: FileRead, stamp: dict, stored: dict, ranges: list) -> str:
    """Which lines the call repeats (``"the whole file"``, ``"lines 10 to 20"``), or ``""``."""
    if any(stored.get(key) != stamp[key] for key in ("size", "mtime_ns")):
        return ""  # never read, or changed since
    if intent.whole:
        whole = stored.get("whole") and stamp["size"] >= MIN_REPEAT_BYTES
        return "the whole file" if whole else ""
    if 0 < intent.first <= intent.last:
        inside = any(start <= intent.first and intent.last <= end for start, end in ranges)
        return "lines {} to {}".format(intent.first, intent.last) if inside else ""
    return ""


def _decide_file_read(intent: FileRead, payload: dict, session_id: str):
    import _context_record as record
    import _messages
    import _turn_lines

    agent_id = str(payload.get("agent_id") or "")
    context = record.context_name(agent_id)
    stamp = record.read_file_stamp(intent.path)
    if stamp is None:
        return None
    stored = record.stamps(session_id, context).get(intent.path) or {}
    ranges = record.reads(session_id, context).get(intent.path) or []
    repeated = _lines_read_before(intent, stamp, stored, ranges)
    if not repeated:
        return None
    tool = str(payload.get("tool_name") or "")
    key = "repeat:{}:{}:{}".format(intent.path, stamp["size"], stamp["mtime_ns"])
    if not _claim_refusal(session_id, context, key):
        _log("passed", reason="handled_before", tool=tool, target=intent.path)
        return None
    _log("refused", rule="repeat", tool=tool, target=intent.path, lines=repeated)
    line = _messages.line(
        "skipped a repeated read of " + os.path.basename(intent.path),
        reason="unchanged since you read it",
    )
    shown = _turn_lines.admit_chat_line(
        session_id, str(payload.get("prompt_id") or ""), "read_skipped", line, agent_id=agent_id
    )
    reason = (
        "You already read `{}` ({}) in this context and it has not changed since. "
        "If that text is no longer in your context, repeat this read and it goes through."
    ).format(intent.path, repeated)
    return Refusal(reason, shown)


def _memory_query(intent, cwd: str) -> str:
    """What to ask memory about: the search text, or the file's path under ``cwd``."""
    if isinstance(intent, Search):
        return intent.pattern.strip()
    if not intent.path:
        return ""
    try:
        return Path(os.path.relpath(intent.path, cwd or os.getcwd())).as_posix()
    except ValueError:  # another drive on Windows
        return Path(intent.path).name


def _format_memory(query: str, results) -> str:
    import _messages

    hits = []
    for entry in results or []:
        text = entry.get("content") or entry.get("text") if isinstance(entry, dict) else ""
        text = " ".join(str(text or "").split())
        if text:
            hits.append("- " + text[:MEMORY_HIT_CHARS])
        if len(hits) == MEMORY_HITS:
            break
    if not hits:
        return ""
    return "\n".join([_messages.header("memory about " + _messages.shorten_quote(query)), *hits])


def _ask_memory(query: str, payload: dict, session_id: str):
    """``_server_wait``'s answer to a recall of ``query``, or None when memory is not asked."""
    # ``_plugin_common`` starts the hook again under the plugin's own Python when it is
    # loaded (local mode). This hook has read its input by now, and a second start
    # would find none. The recall needs only the standard library, so it stays here.
    os.environ["COGNEE_PLUGIN_IN_VENV"] = "1"
    import _server_wait
    from _plugin_common import (
        DEFINITIVE_FAILURE_STATES,
        load_resolved,
        read_connection_state,
        recall_via_http,
        resolve_session_key_from_payload,
        set_session_key,
    )

    tool = str(payload.get("tool_name") or "")
    if str(read_connection_state().get("state") or "") in DEFINITIVE_FAILURE_STATES:
        _log("passed", reason="server_down", tool=tool)
        return None
    session_key, _source = resolve_session_key_from_payload(payload)
    if session_key:
        set_session_key(session_key)
    resolved = load_resolved(session_key, identity=False)
    dataset = str(resolved.get("dataset") or "")
    if not dataset:
        _log("passed", reason="no_dataset", tool=tool)
        return None

    def request():
        return recall_via_http(
            query,
            session_id=str(resolved.get("session_id") or ""),
            top_k=MEMORY_HITS,
            scope=["graph"],
            search_type="HYBRID_COMPLETION",
            dataset=dataset,
            dataset_ids=list(resolved.get("dataset_ids") or []),
            timeout=_server_wait.wait_seconds(),
        )

    return _server_wait.read_within_limit(
        request,
        session_id=session_id,
        prompt_id=str(payload.get("prompt_id") or ""),
        agent_id=str(payload.get("agent_id") or ""),
        waited_for="Cognee memory",
        instead="this search went through unchanged",
    )


def _admit_memory_line(query: str, hits: int, payload: dict, session_id: str) -> str:
    """The user's line for memory added to a search, or ``""`` when the turn does not show it."""
    import _messages
    import _turn_lines

    notes = "1 note" if hits == 1 else "{} notes".format(hits)
    line = _messages.line(
        "added {} from memory about {}".format(notes, _messages.shorten_quote(query))
    )
    return _turn_lines.admit_chat_line(
        session_id,
        str(payload.get("prompt_id") or ""),
        "memory_added",
        line,
        agent_id=str(payload.get("agent_id") or ""),
    )


def _decide_memory(intent, payload: dict, session_id: str):
    """Rule 5: what memory holds about a search text or a file, the first time it is asked."""
    query = _memory_query(intent, str(payload.get("cwd") or ""))
    if len(query) < MIN_MEMORY_QUERY:
        return None
    import _context_record as record

    context = record.context_name(str(payload.get("agent_id") or ""))
    key = "memory:" + hashlib.sha256(query.encode("utf-8")).hexdigest()[:16]
    if record.was_target_handled(session_id, context, key):
        return None
    answer = _ask_memory(query, payload, session_id)
    if answer is None:
        return None
    tool = str(payload.get("tool_name") or "")
    if answer.late:
        _log("passed", reason="late", tool=tool)
        return Addition(line=answer.line) if answer.line else None
    record.record_handled_target(session_id, context, key)
    added = _format_memory(query, answer.value)
    hits = added.count("\n- ") if added else 0
    _log("passed", reason="memory", tool=tool, memory_hits=hits)
    if not added:
        return None
    return Addition(context=added, line=_admit_memory_line(query, hits, payload, session_id))


def decide_read(payload: dict):
    """What the hook does about this tool call (see the module docstring), or None."""
    try:
        session_id = str(payload.get("session_id") or "")
        intent = classify_read_intent(
            str(payload.get("tool_name") or ""),
            payload.get("tool_input"),
            str(payload.get("cwd") or ""),
        )
        if intent is None or not session_id:
            return None
        from config import coding_area_enabled

        if not coding_area_enabled("reads"):
            return None
        if isinstance(intent, FileRead):
            return _decide_file_read(intent, payload, session_id)
        if isinstance(intent, (Search, History)):
            return _decide_memory(intent, payload, session_id)
        return None
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
        return None


def build_hook_output(decision) -> dict:
    """The PreToolUse output for a ``Refusal`` or an ``Addition``."""
    if isinstance(decision, Refusal):
        specific = {
            "permissionDecision": "deny",
            "permissionDecisionReason": decision.reason,
        }
    else:
        specific = {"additionalContext": decision.context} if decision.context else {}
    output = {}
    if specific:
        output["hookSpecificOutput"] = {"hookEventName": "PreToolUse", **specific}
    if decision.line:
        # Claude Code shows only a top-level systemMessage.
        output["systemMessage"] = decision.line
    return output
