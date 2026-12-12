"""What happens to one read before it runs (SDK-2025).

``decide_read`` takes the payload of a PreToolUse hook and returns what the hook does
about the call, or None when the call goes through untouched:

- a ``Refusal`` for a read of content this context has already read and that has not
  changed since: a whole file of ``MIN_REPEAT_BYTES`` or more, or a range of
  ``MIN_REPEAT_LINES`` or more inside the lines already read;
- a ``Refusal`` that carries the code index's answer in place of the call
  (``_read_answers``): where a name is defined and used, for a search of the whole
  checkout for it; the repository's overview, for a listing of every file; a file's
  map, for a first full read of ``LARGE_FILE_BYTES`` or more. Only with the answer in
  hand, and only from an index newer than the files it speaks of: when enola cannot
  say, or its index may describe older code, the call goes through;
- an ``Addition`` for any other text search, ``git log`` or ``git blame``
  (``_read_memory``): the call goes through, and Claude also gets what memory holds
  about that text or file, with one line for the user.

The server has ``_server_wait``'s 2 s for everything one call asks it; a late answer
adds nothing.

Each happens once per context: the same read sent again goes through, and so does
every later one while the file stays as it is (``_claim_refusal``); memory about a
text is added the first time it is searched. The record of what a context has read
and been given is ``_context_record``, kept apart for the main conversation and each
subagent. ``COGNEE_CODING_READS=false`` turns the area off. Any failure lets the call
through and only reaches hook.log.

This module runs before every Bash command, so it loads only ``_read_intent`` at its
top. Everything else is imported where it is needed, after the call is known to be
a read: that keeps a command that is not a read at one light module.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

from _read_intent import FileRead, GitHistory, Layout, Search, classify_read_intent

#: A repeated read of a whole file is refused from this size on.
MIN_REPEAT_BYTES = 4 * 1024
#: Minimum number of lines worth refusing on a repeated range read.
MIN_REPEAT_LINES = 50
#: A first full read of a file is answered with its map from this size on.
LARGE_FILE_BYTES = 32 * 1024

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


class IndexRule(NamedTuple):
    """One kind of answer from the code index: how it is recorded, logged and shown."""

    key: str  # in the context's record: asked once
    name: str  # in the log: "search", "overview", "map"
    kind: str  # of its line, for the turn's limit
    target: str  # what the call was about, for the log
    instead: str  # what happened when enola was late, for the late line
    file: str = ""  # the one file the answer is about, when there is one


def log_read_event(event: str, **detail) -> None:
    from _logfiles import append_event

    append_event(_HOOK_LOG, "_read_gate", event, **detail)


def _claim_refusal(call: ReadCall, key: str) -> bool:
    """True the first time ``key`` is refused in this context, and never again.

    This is the one place that says how often a refusal happens.
    """
    import _context_record as record

    return record.record_handled_target(call.session_id, call.context, key)


def _was_refusal_claimed(call: ReadCall, key: str) -> bool:
    import _context_record as record

    return record.was_target_handled(call.session_id, call.context, key)


def _admit_line(call: ReadCall, kind: str, line: str) -> str:
    """``line`` when the turn shows it now, else ``""`` (``_turn_lines``)."""
    import _turn_lines

    return _turn_lines.admit_chat_line(
        call.session_id, call.prompt_id, kind, line, agent_id=call.agent_id
    )


# ---------------------------------------------------------------------------
# A read of what the context already has
# ---------------------------------------------------------------------------


def _refuse_repeated_read(intent: FileRead, call: ReadCall):
    """Refuse once a read of unchanged content this context already read."""
    import _context_record as record
    import _messages

    repeated, stamp = record.describe_repeated_lines(
        call.session_id,
        call.context,
        intent.path,
        whole=intent.whole,
        first=intent.first,
        last=intent.last,
        min_whole_bytes=MIN_REPEAT_BYTES,
        min_range_lines=MIN_REPEAT_LINES,
    )
    if not repeated:
        return None
    kind = "whole" if intent.whole else "lines"
    key = "repeat:{}:{}:{}:{}".format(intent.path, stamp["size"], stamp["mtime_ns"], kind)
    if not _claim_refusal(call, key):
        log_read_event("passed", reason="handled_before", tool=call.tool, target=intent.path)
        return None
    log_read_event("refused", rule="repeat", tool=call.tool, target=intent.path, lines=repeated)
    line = _messages.line(
        "skipped a repeated read of " + os.path.basename(intent.path),
        reason="unchanged since you read it",
    )
    reason = (
        "You already read `{}` ({}) in this context and it has not changed since. "
        "If that text is no longer in your context, repeat this read and it goes through."
    ).format(intent.path, repeated)
    return Refusal(reason, _admit_line(call, "read_skipped", line))


# ---------------------------------------------------------------------------
# Answers from the code index, in place of the call
# ---------------------------------------------------------------------------


def _is_index_current(questions, rule: IndexRule, call: ReadCall):
    """Whether enola's index is newer than the code this rule answers about.

    None when enola did not say how old its index is. enola answers from its earlier
    index while it builds a new one, and that index can date from an earlier session.
    An index that may describe older code answers nothing; a new one is asked for, so
    that a later call can be answered.
    """
    import _enola
    import _index_age
    import _server_wait

    receipt = questions.ask("snapshot_receipt", {})
    if not receipt.available or receipt.is_error:
        return None
    try:
        indexed_at = _index_age.parse_snapshot_time(receipt.text)
        stale = _index_age.is_index_older_than_files(
            indexed_at, questions.checkout, rule.file, call.deadline
        )
    except (OSError, ValueError):
        log_read_event("passed", reason="index_age_unknown", tool=call.tool, target=rule.target)
        return None
    if stale:
        left = _server_wait.seconds_left(call.deadline)
        if left > 0:
            _enola.request_enola_refresh(questions.checkout, seconds=left)
        log_read_event("passed", reason="stale_index", tool=call.tool, target=rule.target)
        return False
    return True


def _answer_from_index(call: ReadCall, checkout: str, rule: IndexRule, build):
    """Refuse once with what ``build(ask)`` gets from the code index, or let the call through.

    Returns the ``Refusal`` of ``build``, with its line as the turn shows it; an
    ``Addition`` with the late line when enola did not answer in time; None when the
    index has nothing to put in place of the call.
    """
    import _context_record as record
    import _enola

    questions = _enola.EnolaQuestions(
        checkout,
        session_id=call.session_id,
        prompt_id=call.prompt_id,
        agent_id=call.agent_id,
        instead=rule.instead,
        deadline=call.deadline,
    )
    current = _is_index_current(questions, rule, call)
    refusal = build(questions.ask) if current else None
    if refusal is None:
        if current and questions.all_answered:
            # enola answered, and has nothing to put in place of this call (a name it
            # does not know, or knows in several places): it is not asked again here.
            record.record_handled_target(call.session_id, call.context, rule.key)
        return Addition(line=questions.late_line) if questions.late_line else None
    if not _claim_refusal(call, rule.key):
        return None
    log_read_event("refused", rule=rule.name, tool=call.tool, target=rule.target)
    return refusal._replace(line=_admit_line(call, rule.kind, refusal.line))


def _find_checkout(call: ReadCall) -> str:
    import _enola

    return _enola.find_checkout(call.cwd, call.deadline)


def _answer_large_file(intent: FileRead, call: ReadCall):
    """The first full read of a large file gets the file's map in its place."""
    import _context_record as record
    import _enola
    import _read_answers

    stamp = record.read_file_stamp(intent.path) if intent.whole else None
    key = "map:" + intent.path
    if stamp is None or stamp["size"] < LARGE_FILE_BYTES or _was_refusal_claimed(call, key):
        return None
    if not _enola.can_ask_enola():
        return None
    checkout = _find_checkout(call)
    if not checkout:
        return None
    rel_path = Path(os.path.relpath(intent.path, checkout)).as_posix()
    if rel_path.startswith(".."):
        return None  # outside the checkout: not in its index
    rule = IndexRule(
        key, "map", "map_sent", intent.path, "this read went through unchanged", intent.path
    )
    size = stamp["size"]
    return _answer_from_index(
        call, checkout, rule, lambda ask: _read_answers.answer_file_map(ask, rel_path, size)
    )


def _answer_name_search(intent: Search, call: ReadCall):
    """A search of the whole checkout for a name enola knows in one place gets its
    definition and uses."""
    import _enola
    import _read_answers

    if not _enola.can_ask_enola():
        return None
    checkout = _find_checkout(call)
    if not checkout:
        return None
    if intent.path != checkout:
        return None
    name, program = intent.literal_name, intent.program or "grep"
    rule = IndexRule(
        "search:" + name, "search", "search_answered", name, "this search went through unchanged"
    )
    return _answer_from_index(
        call,
        checkout,
        rule,
        lambda ask: _read_answers.answer_name_search(ask, name, program, checkout),
    )


def _answer_listing(intent: Layout, call: ReadCall):
    """The first listing of the whole checkout in a context gets the repository's overview."""
    import _enola
    import _read_answers

    if _was_refusal_claimed(call, "overview"):
        return None
    if not _enola.can_ask_enola():
        return None
    checkout = _find_checkout(call)
    if not checkout:
        return None
    if intent.path != checkout:
        return None
    program = intent.program or "the full listing"
    rule = IndexRule(
        "overview", "overview", "map_sent", checkout, "this listing went through unchanged"
    )
    return _answer_from_index(
        call, checkout, rule, lambda ask: _read_answers.answer_overview(ask, checkout, program)
    )


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------


def _decide_search(intent: Search, call: ReadCall):
    """The code index's answer for a name it knows; for every other search, memory."""
    import _read_memory

    if intent.literal_name and intent.whole_tree:
        if _was_refusal_claimed(call, "search:" + intent.literal_name):
            return None  # the index was asked about this name before: the search goes through
        answered = _answer_name_search(intent, call)
        if answered is not None:
            return answered
    # The index has nothing in place of this search: it runs, with what memory holds.
    return _read_memory.add_memory(intent, call)


def _build_read_call(payload: dict):
    """The call of this payload as the decision needs it, with its time limit started."""
    import _context_record as record
    import _server_wait

    agent_id = str(payload.get("agent_id") or "")
    return ReadCall(
        session_id=str(payload.get("session_id") or ""),
        context=record.context_name(agent_id),
        agent_id=agent_id,
        prompt_id=str(payload.get("prompt_id") or ""),
        tool=str(payload.get("tool_name") or ""),
        cwd=str(payload.get("cwd") or ""),
        deadline=_server_wait.start_deadline(),
    )


def decide_read(payload: dict):
    """What the hook does about this tool call (see the module docstring), or None."""
    try:
        intent = classify_read_intent(
            str(payload.get("tool_name") or ""),
            payload.get("tool_input"),
            str(payload.get("cwd") or ""),
        )
        if intent is None or not payload.get("session_id"):
            return None
        from config import coding_area_enabled

        if not coding_area_enabled("reads"):
            return None
        call = _build_read_call(payload)
        if isinstance(intent, FileRead):
            return _refuse_repeated_read(intent, call) or _answer_large_file(intent, call)
        if isinstance(intent, Search):
            return _decide_search(intent, call)
        if isinstance(intent, Layout):
            return _answer_listing(intent, call)
        if isinstance(intent, GitHistory):
            import _read_memory

            return _read_memory.add_memory(intent, call)
        return None
    except Exception as exc:
        log_read_event("failed", error=str(exc)[:200])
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
