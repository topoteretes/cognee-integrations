"""What happens to one read before it runs (SDK-2025).

``choose_read_response`` takes the payload of a PreToolUse hook and returns what the hook does
about the call, or None when the call goes through untouched:

- a ``Denial`` for a read of content this context has already read and that has not
  changed since: a whole file of ``MIN_REPEAT_BYTES`` or more, or a range of
  ``MIN_REPEAT_LINES`` or more inside the lines already read;
- a ``Denial`` that carries the code index's answer in place of the call
  (``_read_answers``): where a name is defined and used, for a search of the whole
  checkout for it; the repository's overview, for a listing of every file; a file's
  map, for a first full read of ``LARGE_FILE_BYTES`` or more. The index must have an
  answer and be newer than the files it describes. Otherwise the call goes through.
- a ``ContextAddition`` for any other text search, ``git log`` or ``git blame``
  (``_read_memory``), when the ``graph`` lane of ``COGNEE_FILE_CONTEXT_SCOPES`` is on:
  the call goes through, and Claude also gets what memory holds about that text or
  file, with one line for the user.

A Bash chain (``_read_intent.classify_read_chain``, SDK-2134) gets these rules part by
part when every part is a read: one ``Denial`` gives the answer for each part refused
or answered and names the parts that did not run. The user gets one message with a
line for each command: what it is, and what happened to it. A read
piped into filters (``cat f | wc -l``) shows less than it reads, so it is neither
refused nor answered with a map or the overview. A search piped into filters that keep
whole lines (``| head -20``) gets the search's answer; one piped into a count or fields
(``| wc -l``, ``| cut -d: -f1``) runs with nothing added, as ``grep -c`` does alone. A
chain that runs anything else goes through; its searches, ``git log`` and ``git blame``
can still get memory.

All server requests for one call share the wait from ``_server_wait.wait_seconds()``.
A late answer adds no context. The gate answers each target once per context
(``_context_record.mark_target_answered``). Failures let the call through and are
recorded in hook.log.

For a refusal, the hook returns ``deny`` to Claude Code and logs ``read.refused``.
The user's line describes the outcome, such as a skipped repeat or an answer from the code index.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

# Even Bash commands that do not read load this module, _read_decision and _read_intent
# (which loads _capture_policy). The other plugin imports run inside functions as needed.
from _read_decision import (
    OVERVIEW_KEY,
    ContextAddition,
    Denial,
    ReadCall,
    admit_line,
    log_read_event,
    map_key,
    repeat_key,
    search_key,
)
from _read_intent import (
    ChainPart,
    FileRead,
    FullListing,
    GitHistory,
    ReadChain,
    TextSearch,
    classify_read_chain,
    classify_read_intent,
)

#: A repeated read of a whole file is refused from this size on.
MIN_REPEAT_BYTES = 4 * 1024
#: Minimum number of lines worth refusing on a repeated range read.
MIN_REPEAT_LINES = 50
#: A first full read of a file is answered with its map from this size on.
LARGE_FILE_BYTES = 32 * 1024


class IndexRule(NamedTuple):
    """One kind of answer from the code index: how it is recorded, logged and shown."""

    record_key: str  # in the context's record, once answered
    log_rule: str  # in the log: "search", "overview", "map"
    line_kind: str  # of its line, for the turn's limit
    target: str  # what the call was about, for the log
    unchanged_note: str  # what happened when enola was late, for the late line
    file: str = ""  # the one file the answer is about, when there is one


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
    key = repeat_key(intent.path, stamp, kind)
    if not record.mark_target_answered(call.session_id, call.context, key):
        log_read_event("passed", call, reason="handled_before", target=intent.path)
        return None
    log_read_event("refused", call, rule="repeat", target=intent.path, lines=repeated)
    line = _messages.line(
        "skipped a repeated read of " + os.path.basename(intent.path),
        reason="unchanged since you read it",
    )
    reason = (
        "You already read `{}` ({}) in this context and it has not changed since. "
        "If that text is no longer in your context, repeat this read and it goes through."
    ).format(intent.path, repeated)
    return Denial(reason, admit_line(call, "read_skipped", line))


# ---------------------------------------------------------------------------
# Answers from the code index, in place of the call
# ---------------------------------------------------------------------------


def _read_index_age_state(client, path: str) -> str:
    """Return current, stale, age_unknown, or no_receipt for the code index."""
    import _index_age

    receipt = client.ask("snapshot_receipt", {})
    if not receipt.available or receipt.is_error:
        return "no_receipt"
    try:
        # The receipt keeps its date when a new build finds the same content, so the
        # time when the server's latest build started can be later.
        indexed_at = max(_index_age.parse_snapshot_time(receipt.text), receipt.indexed_at)
        older = _index_age.is_index_older_than_files(
            indexed_at, client.checkout, path, client.deadline
        )
    except (OSError, ValueError):
        return "age_unknown"
    return "stale" if older else "current"


def _answer_from_index(call: ReadCall, checkout: str, rule: IndexRule, build, *args):
    """Refuse once with the answer the builder gets from the code index.

    Returns a refusal with the built reason and the line allowed by the turn, an
    addition with an available late line, or None to let the call through.
    """
    import _context_record as record
    import _enola
    import _server_wait

    client = _enola.EnolaCheckoutClient(
        checkout,
        session_id=call.session_id,
        prompt_id=call.prompt_id,
        agent_id=call.agent_id,
        instead=rule.unchanged_note,
        deadline=call.deadline,
    )
    state = _read_index_age_state(client, rule.file)
    if state == "stale":
        left = _server_wait.seconds_left(call.deadline)
        if left >= _server_wait.MIN_REQUEST_SECONDS:
            _enola.request_enola_refresh(client.checkout, seconds=left)
        log_read_event("passed", call, reason="stale_index", target=rule.target)
    elif state == "age_unknown":
        log_read_event("passed", call, reason="index_age_unknown", target=rule.target)
    built = build(client.ask, *args) if state == "current" else None
    if built is None:
        if state == "current" and client.all_answered:
            # enola answered, and has nothing to put in place of this call (a name it
            # does not know, or knows in several places): it is not asked again here.
            record.mark_target_answered(call.session_id, call.context, rule.record_key)
        return ContextAddition(line=client.late_line) if client.late_line else None
    if not record.mark_target_answered(call.session_id, call.context, rule.record_key):
        return None
    reason, summary = built
    log_read_event("refused", call, rule=rule.log_rule, target=rule.target)
    return Denial(reason, admit_line(call, rule.line_kind, summary))


def _answer_large_read_from_index(intent: FileRead, call: ReadCall):
    """The first full read of a large code file gets the file's map in its place.

    A read whose text this context already holds gets no map: once the repeat refusal
    is used, the read that the refusal promised goes through.
    """
    import _code_graph
    import _context_record as record
    import _enola
    import _read_answers

    stamp = record.read_file_stamp(intent.path) if intent.whole else None
    key = map_key(intent.path)
    if (
        stamp is None
        or stamp["size"] < LARGE_FILE_BYTES
        or record.was_target_answered(call.session_id, call.context, key)
        or record.was_target_answered(
            call.session_id, call.context, repeat_key(intent.path, stamp, "whole")
        )
    ):
        return None
    # enola lists the functions and classes of code; CODE_EXTENSIONS has bare extensions.
    if Path(intent.path).suffix.lower().lstrip(".") not in _code_graph.CODE_EXTENSIONS:
        return None
    if not _enola.can_ask_enola():
        return None
    checkout = _enola.find_checkout(call.cwd, call.deadline)
    if not checkout:
        return None
    rel_path = Path(os.path.relpath(intent.path, checkout)).as_posix()
    if rel_path.startswith(".."):
        return None  # outside the checkout: not in its index
    rule = IndexRule(
        record_key=key,
        log_rule="map",
        line_kind="map_sent",
        target=intent.path,
        unchanged_note="this read went through unchanged",
        file=intent.path,
    )
    size = stamp["size"]
    return _answer_from_index(call, checkout, rule, _read_answers.answer_file_map, rel_path, size)


def _answer_search_from_index(intent: TextSearch, call: ReadCall):
    """A search of the whole checkout for a name enola knows in one place gets its
    definition and uses."""
    import _enola
    import _read_answers

    if not _enola.can_ask_enola():
        return None
    checkout = _enola.find_checkout(call.cwd, call.deadline)
    if not checkout:
        return None
    if intent.path != checkout:
        return None
    name, program = intent.literal_name, intent.program
    rule = IndexRule(
        record_key=search_key(name),
        log_rule="search",
        line_kind="search_answered",
        target=name,
        unchanged_note="this search went through unchanged",
    )
    return _answer_from_index(
        call,
        checkout,
        rule,
        _read_answers.answer_name_search,
        name,
        program,
        checkout,
    )


def _answer_listing_from_index(intent: FullListing, call: ReadCall):
    """The first listing of the whole checkout in a context gets the repository's overview."""
    import _context_record as record
    import _enola
    import _read_answers

    if record.was_target_answered(call.session_id, call.context, OVERVIEW_KEY):
        return None
    if not _enola.can_ask_enola():
        return None
    checkout = _enola.find_checkout(call.cwd, call.deadline)
    if not checkout:
        return None
    if intent.path != checkout:
        return None
    program = intent.program
    rule = IndexRule(
        record_key=OVERVIEW_KEY,
        log_rule="overview",
        line_kind="map_sent",
        target=checkout,
        unchanged_note="this listing went through unchanged",
    )
    return _answer_from_index(
        call, checkout, rule, _read_answers.answer_overview, checkout, program
    )


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------


def _searched_before(intent: TextSearch, call: ReadCall) -> bool:
    """True when this context asked the code index about the name already."""
    import _context_record as record

    if not intent.literal_name or not intent.whole_tree:
        return False
    return record.was_target_answered(
        call.session_id, call.context, search_key(intent.literal_name)
    )


def _answer_search(intent: TextSearch, call: ReadCall):
    """The code index's answer to a search of the whole checkout for a name; else None."""
    if not intent.literal_name or not intent.whole_tree:
        return None
    return _answer_search_from_index(intent, call)


def _decide_search(intent: TextSearch, call: ReadCall):
    """The code index's answer for a name it knows; for every other search, memory."""
    import _read_memory

    if _searched_before(intent, call):
        return None  # the index was asked about this name before: the search goes through
    answered = _answer_search(intent, call)
    if answered is not None:
        return answered
    # The index has nothing in place of this search: it runs, with what memory holds.
    return _read_memory.build_memory_addition(intent, call)


def _decide_intent(intent, call: ReadCall):
    """What happens to a call that is one read."""
    if isinstance(intent, FileRead):
        return _refuse_repeated_read(intent, call) or _answer_large_read_from_index(intent, call)
    if isinstance(intent, TextSearch):
        return _decide_search(intent, call)
    if isinstance(intent, FullListing):
        return _answer_listing_from_index(intent, call)
    if isinstance(intent, GitHistory):
        import _read_memory

        return _read_memory.build_memory_addition(intent, call)
    return None


# ---------------------------------------------------------------------------
# A chain of commands (SDK-2134)
# ---------------------------------------------------------------------------


#: What each kind of read is called in the user's lines about a refused chain.
_PART_KINDS = (
    (FileRead, "read"),
    (TextSearch, "search"),
    (FullListing, "listing"),
    (GitHistory, "history"),
)
#: The longest command kept in such a line, in characters.
_COMMAND_WIDTH = 60


def _joined(*lines: str) -> str:
    return "\n".join(line for line in lines if line)


def _describe_chain_for_user(chain: ReadChain, answered: list) -> str:
    """One line per command of a refused chain: the command, its kind, and what happened.

    ``Cognee · cat queue.py · read: skipped a repeated read of queue.py (…)`` for a
    part refused or answered, ``Cognee · grep -n x notes.py · search: not run`` for
    the others.
    """
    import _messages

    outcomes = {position: denial.line for position, denial, _ in answered}
    prefix = _messages.PREFIX + _messages.SEPARATOR
    lines = []
    for position, part in enumerate(chain.parts):
        outcome = outcomes.get(position)
        if outcome is None:
            outcome = "not run"
        elif outcome.startswith(prefix):
            outcome = outcome[len(prefix) :]
        outcome = outcome or "answered"
        kind = next((name for cls, name in _PART_KINDS if isinstance(part.intent, cls)), "other")
        command = part.text
        if len(command) > _COMMAND_WIDTH:
            command = command[: _COMMAND_WIDTH - 1].rstrip() + "…"
        lines.append(_messages.line(command, "{}: {}".format(kind, outcome)))
    return "\n".join(lines)


def _answer_chain_part(part: ChainPart, call: ReadCall):
    """``(decision, its line type)`` for one part of a read-only chain.

    The decision is what the part alone would get, without memory: a refusal, the
    code index's answer, a late line, or None.
    """
    intent = part.intent
    if part.changes_lines:
        # ``rg send_batch | wc -l`` asks for a count, as ``grep -c`` does alone: it runs.
        return None, ""
    if isinstance(intent, TextSearch):
        return _answer_search(intent, call), "search_answered"
    if part.filtered:
        # ``cat f | wc -l`` shows less than it reads: what the context holds, or the
        # file's map, does not replace what the filter prints.
        return None, ""
    if isinstance(intent, FileRead):
        refused = _refuse_repeated_read(intent, call)
        if refused is not None:
            return refused, "read_skipped"
        return _answer_large_read_from_index(intent, call), "map_sent"
    if isinstance(intent, FullListing):
        return _answer_listing_from_index(intent, call), "map_sent"
    return None, ""


def _refuse_chain(chain: ReadChain, answered: list, late: str, call: ReadCall) -> Denial:
    """One refusal for the chain: the answer for each part in ``answered``, and the rest.

    ``answered`` holds ``(position, Denial, line type)`` for each part refused or answered.
    The user gets one line per command (``_describe_chain_for_user``) in one message,
    which the turn counts as one line of the first answered part's type. A chain of one
    part (``grep … | head``) shows that part's own line, as the command alone would.
    """
    _, first, kind = answered[0]
    if len(chain.parts) == 1:
        shown = admit_line(call, kind, first.line) if first.line else ""
        return Denial(first.reason, _joined(late, shown))
    line = _joined(late, admit_line(call, kind, _describe_chain_for_user(chain, answered)))
    sections = [
        "This command did not run: Cognee answered {} of its {} parts in its place.".format(
            len(answered), len(chain.parts)
        )
    ]
    for position, denial, _ in answered:
        sections.append("For `{}`:\n{}".format(chain.parts[position].text, denial.reason))
    done = {position for position, _, _ in answered}
    not_run = ["`{}`".format(part.text) for i, part in enumerate(chain.parts) if i not in done]
    if len(not_run) == 1:
        sections.append(
            "{} did not run either. Run it on its own, or repeat the whole command and "
            "every part runs.".format(not_run[0])
        )
    elif not_run:
        sections.append(
            "These parts did not run either: {}. Run them on their own, or repeat the whole "
            "command and every part runs.".format(", ".join(not_run))
        )
    else:
        sections.append("Repeat the whole command and every part runs.")
    return Denial("\n\n".join(sections), line)


def _add_memory_to_chain(parts: list, call: ReadCall, quiet: ReadCall):
    """What memory holds about the searches and file histories of a chain that runs."""
    import _read_memory

    contexts, late, line = [], "", ""
    for part in parts:
        added = _read_memory.build_memory_addition(part.intent, quiet)
        if added is None:
            continue
        if added.context:
            contexts.append(added.context)
            line = line or added.line
        else:
            late = late or added.line  # a late recall: the line _server_wait gave
    if line:
        line = admit_line(call, "memory_added", line)
    return contexts, _joined(late, line)


def _decide_chain(chain: ReadChain, call: ReadCall):
    """A read-only chain is refused once when a part of it would be; a chain that runs
    gets what memory holds about its searches, ``git log`` and ``git blame``.

    Each part gets the rules it would get alone, once per target in this context. The
    parts' lines are held back (``defer_lines``), so that the call shows one message.
    """
    # Each part logs its own events: ``chain`` ties them to one call. A chain of one part
    # (``grep … | head``) logs as the command alone does.
    parts = len(chain.parts) if len(chain.parts) > 1 else 0
    quiet = call._replace(defer_lines=True, chain_parts=parts)
    answered, late, recall = [], "", []
    for position, part in enumerate(chain.parts):
        if isinstance(part.intent, TextSearch) and _searched_before(part.intent, call):
            continue  # the index was asked about this name before: the search runs as it is
        decision, kind = None, ""
        if chain.read_only and part.intent is not None:
            decision, kind = _answer_chain_part(part, quiet)
        if isinstance(decision, Denial):
            answered.append((position, decision, kind))
        elif decision is not None:
            late = late or decision.line  # the index was late: the part runs as it is
        elif isinstance(part.intent, (TextSearch, GitHistory)) and not part.changes_lines:
            recall.append(part)  # a count or fields (``| wc -l``) gets nothing, as ``grep -c``
    if answered:
        return _refuse_chain(chain, answered, late, call)
    contexts, line = _add_memory_to_chain(recall, call, quiet)
    line = _joined(late, line)
    if not contexts and not line:
        return None
    return ContextAddition("\n\n".join(contexts), line)


def _build_read_call(payload: dict, deadline: float | None = None):
    """The call of this payload as the decision needs it, with its time limit started.

    ``deadline`` is the hook's limit when the hook asks the server more after the
    decision (the lessons of a file, in ``file-context.py``); else it starts here.
    """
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
        deadline=_server_wait.start_deadline() if deadline is None else deadline,
    )


def choose_read_response(payload: dict, deadline: float | None = None):
    """What the hook does about this tool call (see the module docstring), or None.

    ``deadline`` ends the hook's limit for the server (``_build_read_call``).
    """
    try:
        tool, tool_input = str(payload.get("tool_name") or ""), payload.get("tool_input")
        cwd = str(payload.get("cwd") or "")
        intent = classify_read_intent(tool, tool_input, cwd)
        chain = classify_read_chain(tool, tool_input, cwd) if intent is None else None
        if (intent is None and chain is None) or not payload.get("session_id"):
            return None
        from config import coding_area_enabled

        if not coding_area_enabled("reads"):
            return None
        call = _build_read_call(payload, deadline)
        if chain is not None:
            return _decide_chain(chain, call)
        return _decide_intent(intent, call)
    except Exception as exc:
        log_read_event("failed", error=str(exc)[:200])
        return None


def build_hook_output(decision) -> dict:
    """The PreToolUse output for a ``Denial`` or a ``ContextAddition``."""
    if isinstance(decision, Denial):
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
