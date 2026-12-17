"""What memory holds about a search text or a file (SDK-2025).

A text search, ``git log`` and ``git blame`` go through as they are. When the ``graph``
lane of ``COGNEE_FILE_CONTEXT_SCOPES`` is on (``config.file_context_lanes``), the first
time a context asks about a text or a file, ``build_memory_addition`` gives Claude up to
``MEMORY_HITS`` passages memory holds about it, and the user one line. Recall uses the
remaining ``_server_wait.wait_seconds()`` budget. A late answer adds no context and
pauses recall for 60 s. Calls during the pause do not wait. Nothing is added or shown
when memory holds nothing.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from _capture_policy import sanitize
from _read_decision import ContextAddition, ReadCall, admit_line, log_read_event, memory_key
from _read_intent import TextSearch

#: A shorter search text says too little to recall anything by.
MIN_MEMORY_QUERY = 3
#: How much memory one search or history lookup adds: passages, and characters of each.
MEMORY_HITS = 3
MEMORY_HIT_CHARS = 400


def choose_memory_query(intent, cwd: str) -> str:
    """What to ask memory about: the search text, or the file's path under ``cwd``."""
    if isinstance(intent, TextSearch):
        query = intent.pattern.strip()
        if re.search(r"[\\^$|()\[\]{}*+?]", query):
            return ""
    else:
        if not intent.path:
            return ""
        try:
            query = Path(os.path.relpath(intent.path, cwd or os.getcwd())).as_posix()
        except ValueError:  # another drive on Windows
            query = Path(intent.path).name
    try:
        return query if sanitize(query) == query else ""
    except Exception:
        return ""


def format_memory_notes(
    query: str, results, session: str = "", *, must_contain: str = ""
) -> list[str]:
    """One note line for each passage a recall found about ``query``.

    Since cognee 1.6.0 a recall item is the whole prompt the server's own LLM would
    get: the question template around the retrieved context. Only the passages of
    that context are memory about the query (``_coding_memory.recalled_passages``, as
    the lessons read them). A passage of this session's own transcript is left out:
    Claude has it in its context already.
    """
    from _coding_memory import recalled_passages
    from _recall_text import cap_passage, is_session_transcript, passage_origin, passage_session_id

    needle = (must_contain or query).lower()
    candidates = []
    for passage in recalled_passages(results, query):
        if session and passage_session_id(passage) == session:
            continue
        if needle in " ".join(passage.split()).lower():
            candidates.append(passage)
    candidates.sort(key=is_session_transcript)
    return [
        "- [{}] {}".format(
            passage_origin(passage), " ".join(cap_passage(passage, MEMORY_HIT_CHARS).split())
        )
        for passage in candidates[:MEMORY_HITS]
    ]


def _recall_memory_within_limit(query: str, call: ReadCall):
    """``(_server_wait's answer to a recall of query, this session's Cognee id)``, or None.

    None when memory is not asked: the server is known to be down, or no dataset.
    """
    import _plugin_loader
    import _server_wait

    common = _plugin_loader.load_plugin_common_without_reexec()
    if common.server_known_bad():
        log_read_event("passed", call, reason="server_down")
        return None
    if call.session_id:
        common.set_session_key(call.session_id)
    resolved = common.load_resolved(call.session_id, identity=False)
    if not str(resolved.get("dataset") or ""):
        log_read_event("passed", call, reason="no_dataset")
        return None

    def request():
        return common.recall_graph(
            query,
            resolved,
            top_k=MEMORY_HITS,
            timeout=max(_server_wait.seconds_left(call.deadline), _server_wait.MIN_REQUEST_SECONDS),
        )

    answer = _server_wait.read_within_limit(
        request,
        session_id=call.session_id,
        prompt_id=call.prompt_id,
        agent_id=call.agent_id,
        slow_key="memory",
        waited_for="Cognee memory",
        instead="this search went through unchanged",
        seconds=_server_wait.seconds_left(call.deadline),
    )
    return answer, str(resolved.get("session_id") or "")


def _admit_memory_line(query: str, hits: int, call: ReadCall) -> str:
    """The user's line for memory added to a search, or ``""`` when the turn does not show it."""
    import _messages
    from _read_answers import format_count_with_noun

    notes = format_count_with_noun(hits, "note")
    line = _messages.line(
        "added {} from memory about {}".format(notes, _messages.shorten_quote(query))
    )
    return admit_line(call, "memory_added", line)


def build_memory_addition(intent, call: ReadCall):
    """A ``ContextAddition`` with what memory holds about a search or a file, the first time
    this context asks; None when there is nothing to add or the ``graph`` lane is off."""
    import urllib.error

    import _context_record as record
    import _messages
    import _server_wait
    from config import file_context_lanes

    if "graph" not in file_context_lanes():
        return None
    query = choose_memory_query(intent, call.cwd)
    if len(query) < MIN_MEMORY_QUERY:
        return None
    key = memory_key(query)
    if record.was_target_answered(call.session_id, call.context, key):
        return None
    try:
        asked = _recall_memory_within_limit(query, call)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            _server_wait.touch_marker("memory")
            log_read_event("passed", call, reason="recall_failed", error=str(exc)[:200])
            return None
        asked = _server_wait.Answer(value=[]), ""
    except Exception as exc:
        log_read_event("passed", call, reason="recall_failed", error=str(exc)[:200])
        return None
    if asked is None:
        return None
    answer, cognee_session = asked
    if answer.late:
        log_read_event("passed", call, reason="late")
        return ContextAddition(line=answer.line) if answer.line else None
    if not record.mark_target_answered(call.session_id, call.context, key):
        return None  # another hook of this context got the same answer a moment ago
    must_contain = query if isinstance(intent, TextSearch) else Path(query).name
    notes = format_memory_notes(query, answer.value, cognee_session, must_contain=must_contain)
    hits = len(notes)
    log_read_event("passed", call, reason="memory", memory_hits=hits)
    if not notes:
        return None
    added = "\n".join([_messages.header("memory about " + _messages.shorten_quote(query)), *notes])
    import _credit

    added = _credit.add_instruction(
        added, call.session_id, call.prompt_id, call.agent_id, lessons=True
    )
    return ContextAddition(context=added, line=_admit_memory_line(query, hits, call))
