"""What memory holds about a search text or a file (SDK-2025).

A text search, ``git log`` and ``git blame`` go through as they are. The first time a
context asks about a text or a file, ``add_memory`` gives Claude up to ``MEMORY_HITS``
passages memory holds about it, and the user one line. The recall has what is left of
the hook's 2 s (``_server_wait``): a late answer adds nothing and is asked again next
time. Nothing is added, and nothing is shown, when memory holds nothing.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from _capture_policy import sanitize
from _read_decision import Addition, ReadCall, log_read_event
from _read_intent import Search

#: A shorter search text says too little to recall anything by.
MIN_MEMORY_QUERY = 3
#: How much memory one search or history lookup adds: passages, and characters of each.
MEMORY_HITS = 3
MEMORY_HIT_CHARS = 400


def choose_memory_query(intent, cwd: str) -> str:
    """What to ask memory about: the search text, or the file's path under ``cwd``."""
    if isinstance(intent, Search):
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


def format_memory(query: str, results, session: str = "", *, must_contain: str = "") -> str:
    """The passages a recall found about ``query``, under one header; ``""`` when none.

    Since cognee 1.6.0 a recall item is the whole prompt the server's own LLM would
    get: the question template around the retrieved context. Only the passages of
    that context are memory about the query (``_coding_memory.recalled_passages``, as
    the lessons read them). A passage of this session's own transcript is left out:
    Claude has it in its context already.
    """
    import _messages
    from _coding_memory import recalled_passages
    from _recall_text import cap_passage, is_session_transcript, passage_origin, passage_session_id

    needle = (must_contain or query).lower()
    candidates = []
    for passage in recalled_passages(results, query):
        if session and passage_session_id(passage) == session:
            continue
        if needle in " ".join(passage.split()).lower():
            candidates.append(passage)
    if not candidates:
        return ""
    candidates.sort(key=is_session_transcript)
    hits = [
        "- [{}] {}".format(
            passage_origin(passage), " ".join(cap_passage(passage, MEMORY_HIT_CHARS).split())
        )
        for passage in candidates[:MEMORY_HITS]
    ]
    return "\n".join([_messages.header("memory about " + _messages.shorten_quote(query)), *hits])


def _ask_memory(query: str, call: ReadCall):
    """``(_server_wait's answer to a recall of query, this session's Cognee id)``, or None.

    None when memory is not asked: the server is known to be down, or no dataset.
    """
    import _plugin_loader
    import _server_wait

    common = _plugin_loader.load_plugin_common_without_reexec()
    state = str(common.read_connection_state().get("state") or "")
    if state in common.DEFINITIVE_FAILURE_STATES:
        log_read_event("passed", reason="server_down", tool=call.tool)
        return None
    if call.session_id:
        common.set_session_key(call.session_id)
    resolved = common.load_resolved(call.session_id, identity=False)
    dataset = str(resolved.get("dataset") or "")
    if not dataset:
        log_read_event("passed", reason="no_dataset", tool=call.tool)
        return None

    def request():
        # The Cognee session id scopes recall to the session's project node set.
        # The reply may include earlier turns, which format_memory drops.
        return common.recall_via_http(
            query,
            session_id=str(resolved.get("session_id") or ""),
            top_k=MEMORY_HITS,
            scope=["graph"],
            search_type="HYBRID_COMPLETION",
            dataset=dataset,
            dataset_ids=list(resolved.get("dataset_ids") or []),
            timeout=max(_server_wait.seconds_left(call.deadline), 0.05),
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
    import _turn_lines

    notes = "1 note" if hits == 1 else "{} notes".format(hits)
    line = _messages.line(
        "added {} from memory about {}".format(notes, _messages.shorten_quote(query))
    )
    return _turn_lines.admit_chat_line(
        call.session_id, call.prompt_id, "memory_added", line, agent_id=call.agent_id
    )


def add_memory(intent, call: ReadCall):
    """An ``Addition`` with what memory holds about a search or a file, the first time
    this context asks; None when there is nothing to add."""
    import urllib.error

    import _context_record as record
    import _server_wait

    query = choose_memory_query(intent, call.cwd)
    if len(query) < MIN_MEMORY_QUERY:
        return None
    key = "memory:" + hashlib.sha256(query.encode("utf-8")).hexdigest()[:16]
    if record.was_target_handled(call.session_id, call.context, key):
        return None
    try:
        asked = _ask_memory(query, call)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            _server_wait.touch_marker("memory")
            log_read_event("passed", reason="recall_failed", tool=call.tool, error=str(exc)[:200])
            return None
        asked = _server_wait.Answer(value=[]), ""
    except Exception as exc:
        log_read_event("passed", reason="recall_failed", tool=call.tool, error=str(exc)[:200])
        return None
    if asked is None:
        return None
    answer, cognee_session = asked
    if answer.late:
        log_read_event("passed", reason="late", tool=call.tool)
        return Addition(line=answer.line) if answer.line else None
    if not record.record_handled_target(call.session_id, call.context, key):
        return None  # another hook of this context got the same answer a moment ago
    must_contain = query if isinstance(intent, Search) else Path(query).name
    added = format_memory(query, answer.value, cognee_session, must_contain=must_contain)
    hits = added.count("\n- ") if added else 0
    log_read_event("passed", reason="memory", tool=call.tool, memory_hits=hits)
    if not added:
        return None
    return Addition(context=added, line=_admit_memory_line(query, hits, call))
