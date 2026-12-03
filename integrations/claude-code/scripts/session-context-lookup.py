#!/usr/bin/env python3
"""Search session + trace + agent guidance + graph for context relevant to the user's prompt.

Runs on the UserPromptSubmit hook. Two requests to ``/api/v1/recall`` in flight
together: ``scope=["graph"]`` with ``HYBRID_COMPLETION`` and ``only_context=True``
but WITHOUT the session id, and ``scope=["session_context"]`` with it. On cognee
>= 1.6.0 the graph item's ``text`` is the full LLM input the completion would
have received; sent without a session id it carries no conversation history,
and ``_recall_text`` cuts the question template away and shrinks the retrieved
context (own-session passages dropped, passages capped, empty entity bullets
pruned) before it is injected — the agent already holds the conversation, so
re-sending it only cost tokens (SDK-904). The session_context item is the
server-rendered guidance block, capped server-side. A deterministic code-graph
lane is added only on identifier-shaped prompts, and injected only when it
found something.

Configuration:
    Resolves session state via Cognee HTTP endpoints.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import sys
import threading
import time

# Add scripts dir to path for helper imports
sys.path.insert(0, os.path.dirname(__file__))
import _plugin_common
from _cloud_worker import enabled as cloud_enabled
from _evidence import append_receipt, evidence_items, render_item
from _injection_budget import fit_sections, injection_limit
from _plugin_common import (
    DEFINITIVE_FAILURE_STATES,
    _float_env,
    authed_liveness,
    auto_recall_active,
    buffered_saves_segments,
    clear_payment_required,
    clear_slow_streak,
    elapsed_ms,
    get_session_key,
    hook_log,
    is_observer_child,
    load_resolved,
    mark_recall_slow,
    mark_server_ready,
    notify,
    outage_header,
    phase_begin,
    phase_end,
    probe_health,
    quiet_hook_output,
    read_and_reset_save_counter,
    read_connection_state,
    recall_slow_until,
    recall_via_http,
    record_payment_required,
    record_slow_probe,
    resolve_active_dataset_ids,
    resolve_runtime_mode,
    resolve_session_key_from_payload,
    same_connection_target,
    saves_segment,
    server_ready_hint,
    set_session_key,
    slow_streak_threshold,
    warmup_backlog,
    with_base_url_notice,
    write_connection_state,
)
from _recall_http import DOWN, SLOW, classify_transport_exception
from _recall_text import (
    PASSAGE_SEPARATOR,
    begin_turn,
    code_facts,
    credit_enabled,
    credit_instruction,
    format_code_facts,
    has_credited,
    is_session_transcript,
    item_mark,
    mark_injected,
    passage_origin,
    split_passages,
    split_sections,
    trim_recall_text,
)
from config import coding_memory_enabled, get_dataset, get_session_id, load_config

#: Per-field caps for recall-audit.log lines (characters).
_AUDIT_PROMPT_CHARS = 2000
_AUDIT_CONTEXT_CHARS = 4000


def _audit_clip(value, limit: int) -> str:
    """Head of ``value`` for the audit log, marked when clipped."""
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[:limit] + f"…[+{len(text) - limit} chars]"


TOP_K = 5
TRUNCATE_ANSWER = 500
TRUNCATE_RETURN = 400
# Smallest deadline worth dispatching; with less budget than this, nothing is
# fired rather than sending every scope a doomed request.
MIN_SCOPE_TIMEOUT = 0.2


def _load_session_id() -> str:
    resolved = load_resolved(identity=False)
    session_id = resolved.get("session_id", "")
    if not session_id:
        config = load_config()
        session_id = get_session_id(config)
    return session_id


def _format_entry(entry: dict) -> str:
    """Format a single recall result according to its _source tag."""
    source = entry.get("source", "")

    if source == "graph_context":
        # One item per dataset. On cognee >= 1.6.0 its ``text`` is the full LLM
        # input the completion would have received; ``_run`` has already cut
        # it down to the retrieved context (``trim_recall_text``), so what is
        # left is injected as-is. Older servers put the bare retrieval context
        # there, which the trimmer passes through untouched.
        content = str(entry.get("text", "") or entry.get("content", ""))
        return f"[cognee-memory]\n{content}"

    if source == "session_context":
        content = str(entry.get("content", "") or entry.get("text", ""))
        return f"[agent-guidance]\n{content}"

    if source == "code":
        # Deterministic code-graph facts (ResponseCodeEntry): ``text`` is the
        # server's JSON ``query_facts`` payload, rendered one line per symbol;
        # any other shape is injected as-is.
        content = str(entry.get("text", "") or entry.get("content", ""))
        facts = code_facts(content)
        if facts:
            content = format_code_facts(facts)
        return f"[code-graph]\n{content}"

    if source == "trace":
        origin = entry.get("origin_function", "?")
        status = entry.get("status", "")
        feedback = entry.get("session_feedback", "")
        mrv = entry.get("method_return_value", "")
        if isinstance(mrv, (dict, list)):
            mrv = json.dumps(mrv, default=str)
        mrv = str(mrv)[:TRUNCATE_RETURN]
        parts = [f"[trace] {origin} — {status}"]
        if feedback and not re.fullmatch(r"\s*\w+ succeeded\.?\s*", str(feedback)):
            parts.append(f"  feedback: {feedback}")
        if mrv:
            parts.append(f"  output: {mrv}")
        return "\n".join(parts)

    # session (QA) or generic
    q = entry.get("question", "")
    a = entry.get("answer", "")
    t = entry.get("time", "")
    lines = []
    if q:
        lines.append(f"[{t}] Q: {q}")
    if a:
        a_short = a[:TRUNCATE_ANSWER] + "..." if len(a) > TRUNCATE_ANSWER else a
        lines.append(f"A: {a_short}")
    return "\n".join(lines)


def _line_entries(text: str) -> list[str]:
    """Split fact/prose lines while keeping fenced code and entity records whole."""
    if len(json.dumps(text)) <= 1024:
        return [text.strip()] if text.strip() else []
    entries, pending = [], []
    fence = ""
    for line in text.strip().splitlines():
        stripped = line.strip()
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence:
            pending.append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                entries.append("\n".join(pending))
                pending, fence = [], ""
        elif marker:
            pending.append(line)
            fence = marker[1]
        elif stripped.startswith("### "):
            if pending:
                entries.append("\n".join(pending))
            pending = [line]
        elif pending and pending[0].lstrip().startswith("### ") and stripped:
            pending.append(line)
        elif stripped:
            entries.append("\n".join(pending + [line]))
            pending = []
    if pending:
        entries.append("\n".join(pending))
    return entries


def _answer_entries(text: str) -> list[str]:
    """A server answer as its lines, to be joined back with a single newline.

    An answer is one text, not a list of records: ``_line_entries`` would make
    every line its own entry and the section would join them with a blank line,
    which breaks a table or a list. Here a line that follows a blank line
    carries that blank line with it, so the entries joined with ``"\n"`` read
    as the answer the server wrote, and the budget still drops whole lines
    from the end. Fenced code stays one entry.
    """
    entries, pending = [], []
    fence = ""
    gap = False

    def push(entry):
        entries.append("\n" + entry if gap and entries else entry)

    for line in text.strip().splitlines():
        stripped = line.strip()
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence:
            pending.append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                push("\n".join(pending))
                pending, fence, gap = [], "", False
        elif marker:
            pending.append(line)
            fence = marker[1]
        elif stripped:
            push(line)
            gap = False
        else:
            gap = True
    if pending:
        push("\n".join(pending))
    return entries


def _entry_origin(source: str, entry: dict) -> str:
    """Where a non-graph recall item came from, in a few words for its tag."""
    if source == "code":
        return "code graph"
    if source == "session_context":
        return "agent guidance"
    if source == "graph_context":
        return "Cognee memory"
    if source == "trace":
        return f"agent trace, {entry.get('origin_function', '?')}"
    day = str(entry.get("time", "") or "")[:10]
    return f"earlier session turn, {day}" if day else "earlier session turn"


def _injection_sections(
    by_source: dict,
    marks: bool = False,
    keys: list | None = None,
    answer: bool = False,
) -> list[dict]:
    """Expose bare records; shared labels belong to one section heading.

    With ``answer`` (COGNEE_RECALL_ANSWER) a graph result that is not a
    retrieved context is the server's answer: it is one text, not a list of
    records, so it keeps its line breaks and is never deduplicated against
    what earlier prompts injected.

    With ``marks``, every item carries a mark saying where it came from
    (SDK-1071): an evidence item, passage, session turn or trace on its own
    first line, a block of entities, facts or other lines on its heading. A
    graph item names the dataset the server says it came from, ``[dataset
    <name>]`` (SDK-1393); any other item, or a graph item from a server that
    names no dataset, its origin, ``[agent trace, …]``. ``keys`` collects the
    exact text each marked item opens with, so the caller can count the ones
    that survive the budget and dedupe.
    """
    grouped = {}
    # The dataset the server says the current graph result came from.
    result_dataset = [""]

    def label(origin):
        if not marks:
            return ""
        return item_mark(origin, result_dataset[0])

    def remember(key):
        if keys is not None and key not in keys:
            keys.append(key)

    def tagged(text, origin):
        mark = label(origin)
        if not mark:
            return text
        marked = f"{mark}\n{text}"
        remember(marked)
        return marked

    def add_block(source, kind, title, priority, entries, result_id, mark, **section):
        """One mark for a block of entries: on the heading, or on the block's first
        entry when an earlier result already gave the section its heading."""
        if mark and entries:
            if (source, kind) in grouped:
                entries = [f"{mark}\n{entries[0]}"] + entries[1:]
                remember(entries[0])
            else:
                title = f"{title} {mark}"
                # ``fit_sections`` renders a section as its title, a newline and
                # its entries: the block opens the section.
                remember(f"{title}\n{entries[0]}")
        add(source, kind, title, priority, entries, result_id, **section)

    def add(source, kind, title, priority, entries, result_id, separator="\n\n", dedupe=True):
        section = grouped.setdefault(
            (source, kind),
            {
                "title": title,
                "entries": [],
                "priority": priority,
                "source": source,
                # Named per entry in the receipt (SDK-1098).
                "kind": kind,
                "entry_ids": {},
                "separator": separator,
                # False for an answer: the injection ledger drops an entry an
                # earlier prompt already injected, which would take the lines
                # two answers share (a conclusion, "Evidence:", a source) out
                # of the later one.
                "dedupe": dedupe,
            },
        )
        for entry in entries:
            if entry.strip():
                section["entries"].append(entry)
                section["entry_ids"][entry] = result_id

    for source, title, priority in (
        ("code", "=== Code graph facts ===", 50),
        ("graph_context", "=== Cognee memory ===", 40),
        ("session_context", "=== Active agent guidance ===", 30),
        ("session", "=== Prior session turns ===", 20),
        ("trace", "=== Prior agent trace ===", 10),
    ):
        for result_id, entry in enumerate(by_source.get(source, [])):
            dataset_name = str(entry.get("dataset_name") or "").strip()
            result_dataset[0] = dataset_name if source == "graph_context" else ""
            items = evidence_items(entry)
            available = [(render_item(item), item) for item in items or []]
            available = [(text, item) for text, item in available if text]
            # Evidence replaces the legacy text only when something can be shown;
            # a result whose items are all unavailable keeps its plain text.
            if source == "graph_context" and available:
                for text, item in available:
                    derived = (item.get("source") or {}).get("derived")
                    origin = "derived graph evidence" if derived else "source evidence"
                    text = tagged(text, origin)
                    add(source, "evidence", title, priority, [text], result_id)
                    grouped[(source, "evidence")].setdefault("evidence", {})[text] = item
                continue
            if source == "graph_context":
                text = str(entry.get("text") or entry.get("content") or "")
                parts = split_sections(text)
                if any(parts.get(k) is not None for k in ("passages", "entities", "facts")):
                    for kind, heading, rank in (
                        ("preamble", "", 40),
                        ("entities", "## Relevant entities", 41),
                        ("facts", "## Related facts", 41),
                        ("passages", "## Relevant passages", 40),
                    ):
                        if parts.get(kind):
                            label_ = f"=== Cognee memory: {kind} ===\n[cognee-memory]"
                            if heading:
                                label_ += "\n" + heading
                            if kind != "passages":
                                entries = _line_entries(parts[kind])
                                origin = {
                                    "preamble": "Cognee memory",
                                    "entities": "knowledge graph entities",
                                    "facts": "knowledge graph facts",
                                }[kind]
                                mark = label(origin)
                                add_block(source, kind, label_, rank, entries, result_id, mark)
                                continue
                            passages = [
                                (tagged(p, passage_origin(p)), is_session_transcript(p))
                                for p in split_passages(parts[kind])
                            ]
                            # Raw turns bridged from other sessions are the bulk and
                            # the least distilled: across every dataset they go before
                            # session learnings and remembered documents.
                            add(
                                source,
                                kind,
                                label_,
                                rank,
                                [p for p, transcript in passages if not transcript],
                                result_id,
                                PASSAGE_SEPARATOR,
                            )
                            add(
                                source,
                                "transcripts",
                                "=== Cognee memory: transcripts ===\n[cognee-memory]\n"
                                "## Passages from other sessions",
                                rank - 1,
                                [p for p, transcript in passages if transcript],
                                result_id,
                                PASSAGE_SEPARATOR,
                            )
                    continue
                if answer:
                    add_block(
                        source,
                        "answer",
                        title + "\n[cognee-memory]",
                        priority,
                        _answer_entries(text),
                        result_id,
                        label(_entry_origin(source, entry)),
                        separator="\n",
                        dedupe=False,
                    )
                    continue
            formatted = _format_entry(entry)
            origin = _entry_origin(source, entry)
            if source in {"graph_context", "code", "session_context"}:
                prefix, _, body = formatted.partition("\n")
                mark = label(origin)
                block = _line_entries(body)
                add_block(source, "body", title + "\n" + prefix, priority, block, result_id, mark)
            else:
                add(source, "body", title, priority, [tagged(formatted, origin)], result_id)
    return list(grouped.values())


def _recall_output(context: str, notice: str = "") -> dict:
    """The exact printed envelope, including both user- and model-visible notices."""
    header = context.split("\n", 1)[0]
    return with_base_url_notice(
        {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": context,
                "systemMessage": header,
            }
        },
        "UserPromptSubmit",
        notice=notice,
    )


def _report_hint(prompt: str) -> str:
    if os.environ.get("COGNEE_REPORT_HINT", "true").strip().lower() in {"0", "false", "no", "off"}:
        return ""
    import re

    evaluation = re.search(
        r"\b(?:evaluate|grade|assess|audit|check on)\s+cognee\b|"
        r"\bhow\s+is\s+cognee\s+(?:doing|performing)\b|"
        r"\bis\s+cognee\s+worth\s+it\b|\bdid\s+the\s+update\s+help\b|"
        r"\bcognee\s+stats\b|\bmemory\s+quality\b",
        prompt,
        re.IGNORECASE,
    )
    return "Use /cognee-report for an evaluation" if evaluation else ""


def _bounded_notice(header: str, notice: str) -> str:
    """Keep a visible diagnostic even when a long URL/pattern exhausts the budget."""
    if len(json.dumps(_recall_output(header, notice))) + 1 <= injection_limit():
        return notice
    hook_log("hook_notice_failed", {"source": "injection_budget", "error": notice})
    return "Cognee: configuration notice omitted to fit context; inspect hook.log for details."


def _outage_output(state: str, notice: str = "") -> dict:
    """Envelope for a prompt whose recall was skipped: see ``outage_header``."""
    session_id = _load_session_id()
    saves = read_and_reset_save_counter(session_id) if session_id else {}
    header = outage_header(state, saves, warmup_backlog(), "; ")
    return _recall_output(header, _bounded_notice(header, notice))


def _has_entry_content(entry: dict) -> bool:
    """Return True when a recall entry has useful content to inject."""
    source = entry.get("source", "")
    if source == "graph_context":
        if evidence_items(entry):
            return True
        return bool(str(entry.get("content", "") or entry.get("text", "")).strip())
    if source == "session_context":
        return bool(str(entry.get("content", "") or entry.get("text", "")).strip())
    if source == "code":
        # A ``query_facts`` payload with no facts is a miss, not a hit: the
        # server answers the lane with an empty list when the seed resolves
        # to nothing, and injecting that JSON told the model nothing (SDK-904).
        content = str(entry.get("text", "") or entry.get("content", ""))
        facts = code_facts(content)
        if facts is not None:
            return bool(facts)
        return bool(content.strip())
    if source == "trace":
        fields = ("origin_function", "status", "session_feedback", "method_return_value")
    else:
        fields = ("question", "answer")
    return any(str(entry.get(field, "") or "").strip() for field in fields)


def _recorded_connection(service_url: str) -> tuple:
    """``(state, same_target, known_bad)`` from the connection state recorded for this server.

    ``known_bad`` is a recorded failure of this server: the recall then probes
    before it asks, and the diagram lookup asks nothing (SDK-1885).
    """
    prior = read_connection_state()
    # Permissive on purpose: "same target" unless the two URLs provably differ,
    # so a recorded state still applies when a URL is unknown. Mirrors the
    # renderer's _url_mismatch (equivalence pinned by
    # tests/test_connection_target_match.py).
    prior_same_target = same_connection_target(service_url, str(prior.get("base_url") or ""))
    prior_state = str(prior.get("state") or ("ready" if prior.get("ready_at") else ""))
    # Ignore legacy not_responding markers: a slow recall is not an outage.
    known_bad = prior_same_target and prior_state in (
        "auth_failed",
        "unreachable",
        "server_error",
    )
    return prior_state, prior_same_target, known_bad


#: Characters of the injection budget kept free on this prompt for something
#: added after the recall is fitted (a code-graph diagram note, SDK-1885).
_context_reserve = 0


def _context_limit() -> int:
    """The recall's share of the injection budget on this prompt."""
    return max(1024, injection_limit() - _context_reserve)


async def _run(prompt: str, cwd: str = "", notice: str = "") -> dict | None:
    """The recall, with its ``recalling`` phase ended on every exit.

    ``_recall`` returns early on a cached outage, a failed probe or a missing
    session id, and can raise; without this wrapper those paths left the
    phase active and the status row spinning on ``recalling…`` until the
    marker went stale (90 s). An exit with no count is a failed recall.
    """
    phase_begin("recalling")
    total: int | None = None
    try:
        output, total = await _recall(prompt, cwd, notice=notice)
        return output
    finally:
        phase_end("recalling", count=total or 0, ok=total is not None)


#: Scopes every prompt dispatches; a skipped recall reports them (SDK-1098).
_BASE_SCOPES = ("graph", "session_context")


def _skipped_receipt(prompt: str, service_url: str, skipped: str) -> None:
    """Receipt for a prompt whose recall never reached the server, so the
    history shows the gap instead of missing the prompt (SDK-1098)."""
    key = get_session_key()
    if not key:
        return
    try:
        append_receipt(
            key,
            cognee_session_id=_load_session_id() or "",
            prompt=prompt,
            server_url=service_url,
            per_scope={s: {"hits": 0, "elapsed_ms": 0, "skipped": True} for s in _BASE_SCOPES},
            skipped=skipped,
        )
    except (OSError, ValueError) as exc:
        hook_log("injection_receipt_failed", {"error": str(exc)[:200]})


async def _recall(prompt: str, cwd: str = "", notice: str = "") -> tuple[dict | None, int | None]:
    if credit_enabled(_plugin_common.CITE_MEMORY_DEFAULT):
        # First, so a recall that returns early is not an injected turn and
        # the Stop hook cannot credit the previous turn's memory to it (SDK-1071).
        try:
            begin_turn(_plugin_common._PLUGIN_DIR, get_session_key())
        except Exception as exc:
            hook_log("memory_credit_write_failed", {"error": str(exc)[:200]})
    config = load_config()
    runtime = resolve_runtime_mode()
    hook_log(
        "mode_decision",
        {
            "hook": "session-context-lookup",
            "mode": runtime["mode"],
            "base_url": runtime.get("base_url", ""),
            "url_source": runtime.get("url_source", ""),
            "key_source": runtime.get("key_source", ""),
            "api_key_present": runtime.get("api_key_present", False),
        },
    )
    # Readiness gate, redesigned (SDK-356): the recall attempt itself is the
    # probe. A fresh "ready" marker or a merely-stale/unknown state goes
    # STRAIGHT to recall — a successful scope call is an authenticated,
    # real-workload confirmation that beats any synthetic /health check, and
    # the recall budget already bounds the worst case. Probing survives only
    # as a cheap re-entry gate while the marker holds a KNOWN failure state,
    # so a confirmed-bad backend costs one bounded probe per prompt instead of
    # the full budget.
    service_url = runtime.get("base_url", "")
    probe_timeout = _float_env("COGNEE_READY_PROBE_TIMEOUT", 3.0)
    prior_state, prior_same_target, known_bad = _recorded_connection(service_url)
    if known_bad and cloud_enabled(runtime):
        hook_log("recall_skipped_not_ready", {"state": prior_state, "cached": True})
        _skipped_receipt(prompt, service_url, "skipped_outage")
        # The notice is one-shot (already consumed by main); never drop it here.
        return _outage_output(prior_state, notice), None
    if known_bad:
        # Prefer an AUTHENTICATED probe so a bad/expired key is classified as
        # auth_failed instead of being masked as "ready" by an unauthenticated
        # /health 200. Fall back to /health only when the authed probe can't
        # classify (no key, or the endpoint is absent on an older server).
        state = authed_liveness(service_url, timeout=probe_timeout)
        if state == "unknown":
            health = probe_health(service_url, timeout=probe_timeout)
            state = {"ready": "ready", "down": "unreachable"}.get(health, health)
        if state == "ready":
            mark_server_ready(service_url)
            clear_slow_streak(service_url)
            # fall through to recall below
        else:
            if state in DEFINITIVE_FAILURE_STATES:
                # A definitive verdict: refresh/replace the recorded failure.
                write_connection_state(state, service_url, detail="authed liveness probe")
                clear_slow_streak(service_url)
            # "slow"/"unknown" from the probe is NO verdict — keep the recorded
            # state untouched rather than promote a timeout to a failure.
            hook_log("recall_skipped_not_ready", {"base_url": service_url, "state": state})
            _skipped_receipt(prompt, service_url, "skipped_outage")
            # Report the outage instead of going quiet: the recorded failure
            # names it when the probe itself was inconclusive.
            return (
                _outage_output(
                    state if state in DEFINITIVE_FAILURE_STATES else prior_state, notice
                ),
                None,
            )

    session_id = _load_session_id()
    if not session_id:
        hook_log("no_session_id", {"event": "context_lookup"})
        return None, None

    # NOTE: the warmup-buffer drain deliberately does NOT run here. This hook
    # is synchronous on the keystroke->answer path, and replaying N buffered
    # entries (~1s of server work each) stalled the prompt for 10-30s after any
    # long turn (#298). The async sibling hook on this same event
    # (store-user-prompt.py) drains instead; improve/SessionEnd re-drain too.
    saves_last_turn = read_and_reset_save_counter(session_id)

    # Two requests for memory (SDK-904). The graph recall is sent WITHOUT the
    # session id: with it, a cognee >= 1.6.0 ``only_context`` completion
    # prepends the session's last ten Q&A pairs in full — the agent's own
    # previous turns, already in its context window — which was ~60% of a
    # mid-session payload. Without it the item is the question template around
    # the retrieved context, and ``trim_recall_text`` keeps only the context.
    # The guidance block (the ``session_context`` layer distilled from the
    # trace layer) is small and useful, so it is fetched on its own, with the
    # session id, as the server-rendered block. Scope, type and only_context
    # stay explicit: the server's ``auto`` scope would add raw session entries
    # next to the prompt (or short-circuit the graph on a session hit), and an
    # unpinned type lets the router pick CHUNKS, which never builds a prompt.
    # HYBRID_COMPLETION combines BM25 + vector + graph retrieval; the LLM
    # completion itself is skipped server-side. The code lane below is the
    # only other request, and only on prompts that arm it. The list order is
    # the canonical reporting order (per_scope, logs).
    results: list = []
    scope_specs = [
        (["graph"], "HYBRID_COMPLETION", None),
        (["session_context"], None, "qa"),
    ]
    # Additive code-graph lane (cognee >= 1.5.3). Fires only when the prompt
    # carries an identifier-shaped token AND the cwd sits inside a repo the
    # user indexed via cognee-index-repo.sh — never on conversational prompts,
    # never as a replacement for the semantic scopes. The server keeps this
    # scope explicit-only (scope=auto never implies it), so the gate lives
    # here.
    code_lane = {}
    try:
        from _code_graph import auto_code_lane

        # A graph lives on the server that built it, so the lane fires only for
        # one built on the server this recall goes to.
        code_lane = auto_code_lane(prompt, cwd, service_url=service_url) or {}
    except Exception as exc:
        hook_log("code_lane_gate_error", {"error": str(exc)[:200]})
    if code_lane:
        scope_specs.append((["code"], None, None))
        hook_log(
            "code_lane_armed",
            {
                "identifier": code_lane.get("identifier", ""),
                "dataset": code_lane.get("dataset", ""),
            },
        )

    # Per-scope instrumentation (WS7 observability): capture {hits, elapsed_ms}
    # for every scope, keyed by its stable label. Pre-seed all scopes as
    # skipped, in canonical order and before the breaker-open branch below can
    # blank scope_specs, so the event always carries the full set; each scope
    # that actually runs overwrites its own record. Purely additive: it must
    # not touch recall results, ordering, or control flow, and must never raise
    # into the keystroke->answer path.
    per_scope: dict[str, dict] = {
        scope_list[0]: {"hits": 0, "elapsed_ms": 0, "skipped": True}
        for scope_list, _qtype, _profile in scope_specs
    }

    # Hard time-box: this hook is on the keystroke->answer path, so recall must
    # never be the long pole. Every scope is dispatched at once with the same
    # deadline, the whole budget, so the recall can never outlast it and no
    # scope waits behind another. A scope that overruns is recorded as zero
    # hits; partial results are fine. One knob on purpose: with the scopes
    # concurrent, a per-scope timeout and a whole-recall budget would bound the
    # very same interval. COGNEE_RECALL_TIMEOUT is NOT read here — it still
    # bounds the explicit cognee-search path (_cognee_client.py).
    #
    # Defaults are 45s for cloud and 20s for local graph recall.
    # Graph search time grows with the dataset and with the round trip to a
    # remote (cloud) server, so a cap tuned for a small local graph silently
    # drops graph memory once either grows.
    recall_budget = _recall_budget(runtime)
    # After slow_streak_threshold() timeout-only prompts the server is treated as
    # slow: recall gets a few seconds until a recall answers or the window ends,
    # so a hung server cannot cost the full budget on every prompt.
    slow_until = recall_slow_until(service_url)
    recall_slow = time.time() < slow_until
    if recall_slow:
        recall_budget = min(recall_budget, _float_env("COGNEE_RECALL_SLOW_BUDGET", 5.0))
        hook_log("recall_budget_reduced", {"budget_s": recall_budget})
    recall_start = time.monotonic()
    budget_deadline = recall_start + recall_budget
    # Respect the shared circuit breaker: when the server has been failing (tripped
    # by the explicit recall path), skip this per-prompt recall rather than hammering
    # a down backend on every keystroke.
    try:
        from _cognee_client import breaker_open

        _bopen, _bretry = breaker_open(service_url)
    except Exception:
        _bopen, _bretry = False, 0
    # What became of each scope, for the receipt (SDK-1098): ok, timeout or
    # error per dispatched scope; why none ran when recall was skipped.
    scope_status: dict[str, str] = {}
    skip_reason = ""
    if _bopen:
        hook_log("recall_breaker_open", {"retry_in": _bretry})
        scope_specs = []
        skip_reason = "skipped_breaker"
    # Health accounting for this prompt's recall attempts (the attempt IS the
    # probe): a scope that returns is proof of life; a refused connection is
    # proof of death; timeouts alone are no verdict and only feed the streak.
    scopes_ok = 0  # calls that returned (even empty — the server answered)
    scopes_answered_err = 0  # HTTP-level errors: reachable, but not healthy
    scope_timeouts = 0
    server_down = False
    auth_rejected = False  # 401/403: the server answered and rejected OUR key
    payment_refused = False  # 402: the tenant cannot pay for this recall
    server_errors = 0  # 5xx answers: reachable but failing

    # Below the floor a call cannot return anything useful, so nothing is
    # dispatched rather than firing requests with a doomed deadline.
    remaining = budget_deadline - time.monotonic()
    if scope_specs and remaining < MIN_SCOPE_TIMEOUT:
        hook_log("recall_budget_exceeded", {"collected": 0})
        scope_specs = []
        skip_reason = "skipped_budget"
    # Clamped into [0, budget]: on a coarse clock (Windows) ``remaining`` can
    # read a few ULPs above the budget when no tick has passed since the start.
    scope_timeout = min(recall_budget, max(remaining, 0.0))

    # Everything the requests need is resolved once, up front, on the event
    # loop thread: the dataset routing reads plugin state files, and the answer
    # is the same for every scope. The code lane searches the indexed repo's own
    # (narrow) dataset with a structured query; every other scope keeps the
    # session dataset. Shared memory addresses the session dataset by UUID:
    # graph-only recall spans the canonical parent-owned copy plus any readable
    # same-named ones, while a scope that includes session history stays bound
    # to the ONE dataset the session writes to. The code dataset stays
    # name-addressed — it is this repo's own dataset.
    session_dataset = get_dataset(config)
    write_id, read_ids = resolve_active_dataset_ids() if scope_specs else ("", [])
    # Auto recall (SDK-1393): unless recall is pinned (a picked dataset,
    # COGNEE_PLUGIN_RECALL_MODE=pinned, an explicit read set), the graph scope names
    # no dataset and the server routes it (cognee 1.6.6; an older server reads
    # every readable dataset). Local state only: it costs no request.
    auto_route = False
    if scope_specs:
        try:
            auto_route = auto_recall_active()
        except Exception as exc:
            hook_log("recall_auto_route_error", {"error": str(exc)[:200]})
    answer_mode = _recall_answer_enabled()

    async def _dispatch(scope_list: list, qtype, context_profile):
        """One scope's request, run off the event loop.

        Returns ``(dataset, part, exc, elapsed_ms)``; never raises, so one
        failing scope cannot take the others down with it. ``elapsed_ms`` is
        measured around the call and recorded even when it errored.
        """
        is_code_scope = bool(code_lane) and scope_list == ["code"]
        scope_dataset = code_lane["dataset"] if is_code_scope else session_dataset
        scope_code_query = code_lane["code_query"] if is_code_scope else None
        if is_code_scope:
            scope_dataset_ids = []
        else:
            scope_dataset_ids = (
                read_ids if scope_list == ["graph"] else [write_id] if write_id else []
            )
        # The graph recall carries no session id (see scope_specs): the
        # history it would add is the agent's own conversation. Only the
        # guidance request needs the session.
        scope_session_id = "" if scope_list == ["graph"] else session_id
        # Answer mode (COGNEE_RECALL_ANSWER): the graph request asks the server
        # for its completion with sources instead of the retrieved context.
        scope_answer = answer_mode and scope_list == ["graph"]
        part, exc = None, None
        t0 = time.monotonic()
        try:
            # recall_via_http blocks on urllib (and bounds itself with a
            # daemon thread), so it runs in a worker; the name is resolved at
            # call time so the module attribute stays the seam.
            part = await asyncio.to_thread(
                recall_via_http,
                prompt,
                session_id=scope_session_id,
                top_k=TOP_K,
                scope=scope_list,
                only_context=not scope_answer,
                search_type=qtype,
                context_profile=context_profile,
                dataset=scope_dataset,
                dataset_ids=scope_dataset_ids,
                code_query=scope_code_query,
                timeout=scope_timeout,
                # Only this hook renders evidence items; other graph callers skip the cost.
                # An answer carries its own sources, and evidence items would replace it.
                evidence_mode="context" if "graph" in scope_list and not scope_answer else None,
                auto_route=auto_route and scope_list == ["graph"],
                include_references=scope_answer,
            )
        except Exception as caught:
            exc = caught
        return scope_dataset, part, exc, round((time.monotonic() - t0) * 1000, 1)

    outcomes = await asyncio.gather(
        *(_dispatch(scope_list, qtype, profile) for scope_list, qtype, profile in scope_specs)
    )

    # Fold every scope's outcome in, in canonical order, so the injected
    # context and the logs read the same whichever request answered first.
    for (scope_list, _qtype, _profile), (scope_dataset, part, exc, elapsed) in zip(
        scope_specs, outcomes
    ):
        # hits = raw count from this scope's call (pre-bucketing/filtering).
        per_scope[scope_list[0]] = {"hits": len(part or []), "elapsed_ms": elapsed}
        # An answered 404 (no guidance, no graph yet) stays ok below.
        scope_status[scope_list[0]] = "ok"
        if exc is None:
            if part:
                results.extend(part)
            scopes_ok += 1
            continue
        import urllib.error as _urlerr

        verdict = classify_transport_exception(exc)
        is_404 = isinstance(exc, _urlerr.HTTPError) and exc.code == 404
        if is_404 and scope_list == ["session_context"]:
            # The server answered: no session guidance exists for this session
            # or dataset yet (a fresh install, a dataset without a graph).
            # Authoritative empty, same as ``_recall_http`` reads a 404 — not a
            # failure, and the server was reached, so the request counts as ok.
            hook_log("recall_guidance_absent", {"scope": scope_list, "dataset": scope_dataset})
            scopes_ok += 1
            continue
        if is_404 and scope_list == ["graph"]:
            # A dataset nobody has written to yet has no graph, and the
            # server answers the graph scope with 404 (DatasetNotFound)
            # until the first cognify lands. On a fresh install that is
            # every prompt of the first session — expected, not an error:
            # keep it out of recall_error and the health accounting
            # (scopes_answered_err) so real failures stay visible (SDK-469).
            # It IS an answer, though: the server was reached and said so. Since
            # memory became one request (SDK-741) nothing else answers on such a
            # prompt, so this must count as ok or the ready marker and the
            # breaker would both read a fresh dataset as an outage.
            hook_log("recall_graph_not_built", {"scope": scope_list, "dataset": scope_dataset})
            scopes_ok += 1
            continue
        scope_status[scope_list[0]] = "timeout" if verdict == SLOW else "error"
        if isinstance(exc, _urlerr.HTTPError):
            scope_status[scope_list[0]] = "error"
            scopes_answered_err += 1
            if exc.code in (401, 403):
                auth_rejected = True
            elif exc.code == 402:
                payment_refused = True
            elif exc.code >= 500:
                server_errors += 1
        elif verdict == SLOW:
            scope_timeouts += 1
        elif verdict == DOWN:
            server_down = True
        hook_log(
            "recall_error",
            {"scope": scope_list, "error": str(exc)[:200], "verdict": verdict},
        )
    # Status-line credits: a 402 is the server refusing to pay for THIS recall,
    # the one positive exhaustion signal the plugin sees. Note it on the
    # tenant's marker entry; a recall that got through clears the note. Both
    # are best-effort and never raise.
    if payment_refused:
        record_payment_required("recall")
    elif scopes_ok:
        clear_payment_required()

    # The scopes were all in flight together, so there is nothing left to cut
    # short; these mark the prompt-level verdict for the health accounting.
    if server_down:
        # Positively absent (refused/DNS): every request failed in milliseconds.
        hook_log("recall_server_down", {"base_url": service_url})
    if auth_rejected:
        # Every scope shares the same API key, so every request drew the same
        # 401/403.
        hook_log("recall_auth_rejected", {"base_url": service_url})

    # Fold this prompt's recall outcomes back into the shared health state.
    # Best-effort: accounting must never break the keystroke->answer path.
    try:
        if server_down:
            # Suppress the write during a genuine cold-start warm-up: a refused
            # connection with no prior ready marker for this URL is likely the
            # server still launching/migrating — stay quiet rather than flash a
            # false red (and don't feed the breaker with warm-up refusals).
            warming = not (prior_state == "ready" and prior_same_target)
            if not warming:
                write_connection_state(
                    "unreachable", service_url, detail="connection refused during recall"
                )
                clear_slow_streak(service_url)
                try:
                    from _cognee_client import record_failure as _breaker_failure

                    _breaker_failure(
                        "connection refused",
                        service_url=service_url,
                        reason="unreachable",
                    )
                except Exception:
                    pass
        elif auth_rejected and not scopes_ok:
            # The server answered and rejected the key — definitive, and the
            # same signal the pre-recall authed probe used to provide, now from
            # a real request. The re-entry gate's authed probe lifts the state
            # once the key is fixed.
            write_connection_state("auth_failed", service_url, detail="401/403 during recall")
            clear_slow_streak(service_url)
        elif scopes_ok:
            # The server answered — an authenticated, real-workload proof of
            # life. Refresh the marker only when it isn't already fresh-ready,
            # so steady-state prompts don't rewrite the file every keystroke.
            clear_slow_streak(service_url)
            if not server_ready_hint(service_url):
                mark_server_ready(service_url)
            try:
                from _cognee_client import record_success as _breaker_success

                _breaker_success(service_url)
            except Exception:
                pass
        elif server_errors:
            # Reachable but failing (5xx on every answered scope, none ok):
            # record the state and, mirroring the explicit-search path, one
            # breaker failure for the prompt.
            write_connection_state("server_error", service_url, detail="5xx during recall")
            clear_slow_streak(service_url)
            try:
                from _cognee_client import record_failure as _breaker_failure

                _breaker_failure("http 5xx", service_url=service_url, reason="server_error")
            except Exception:
                pass
        elif scope_timeouts and not scopes_answered_err and not recall_slow:
            # Timeouts describe latency, not an outage: recall is never skipped,
            # only shortened (see recall_slow_until above). A timeout under the
            # short budget proves nothing new and does not extend it.
            streak = record_slow_probe(service_url)
            if streak >= slow_streak_threshold() or slow_until:
                mark_recall_slow(service_url)
                hook_log("slow_streak_escalated", {"base_url": service_url, "streak": streak})
    except Exception as exc:
        hook_log("recall_health_accounting_failed", {"error": str(exc)[:200]})

    # Bucket results by source for human-readable output. The server returns
    # plain dicts; anything else is skipped.
    by_source: dict[str, list] = {
        "session": [],
        "trace": [],
        "graph_context": [],
        "session_context": [],
        "code": [],
    }
    item_guidance = ""
    for r in results or []:
        if not isinstance(r, dict):
            continue
        # Work on a copy: the source is re-tagged and the text trimmed below,
        # and the caller's items are not ours to rewrite.
        r = copy.deepcopy(r)
        src = r.get("source", "session")
        # The graph scope tags results source=graph; keep the historical
        # graph_context bucket name so the status line, last_recall.json
        # consumers and the `g` counter stay stable.
        if src == "graph":
            r["source"] = "graph_context"
            src = "graph_context"
            # Preserve the own-session exclusion for structured source passages too.
            for item in evidence_items(r) or []:
                if (
                    session_id
                    and f"Session ID: {session_id}\n" in str(item.get("text") or "") + "\n"
                ):
                    item["status"] = "own_session"
            # Keep the retrieved context only (SDK-904): the question template
            # goes, own-session passages go, the rest is capped and pruned.
            # Unparsed text (a pre-1.6.0 bare context, an unknown template)
            # is injected whole — fail-open, logged. In answer mode the text is
            # the server's answer, not a context: the trimmer does not run.
            if (
                not answer_mode
                and r.get("text")
                and not any(render_item(i) for i in evidence_items(r) or [])
            ):
                trimmed, guidance, stats = trim_recall_text(
                    str(r.get("text") or ""), prompt, session_id
                )
                r["text"] = trimmed
                if guidance and not item_guidance:
                    item_guidance = guidance
                hook_log(
                    "recall_context_trimmed" if stats["parsed"] else "recall_context_unparsed",
                    stats,
                )
        if not _has_entry_content(r):
            continue
        by_source.setdefault(src, []).append(r)
    # A durable-preferences block can trail the graph item even without a
    # session id. The session_context request renders the same lines inside
    # its block, so it is only used when that request brought nothing.
    if item_guidance and not by_source.get("session_context"):
        by_source["session_context"].append({"source": "session_context", "content": item_guidance})

    counts = {k: len(v) for k, v in by_source.items()}
    total = sum(counts.values())

    # Session-cumulative counter, carried forward from this session's own
    # per-session marker: how many prompts this session has seen and on how
    # many of them memory actually injected something. This is the "memory
    # fired on 12 of 40 turns" activation number the status line shows next to
    # the per-turn count — no extra calls, just the turn that was already
    # counted. Keyed by host session, so /clear starts over and --resume
    # continues.
    from pathlib import Path as _Path

    _state = _Path.home() / ".cognee-plugin" / "claude-code" / "last_recall.json"
    _key = get_session_key()
    _key_safe = bool(_key) and all(c.isalnum() or c in "._-" for c in _key)
    _per = _state.parent / "recall" / f"{_key}.json" if _key_safe else None
    _totals = {"turns": 0, "turns_with_hits": 0}
    if _per is not None and _per.exists():
        try:
            _prev = json.loads(_per.read_text(encoding="utf-8")).get("session_totals")
            if isinstance(_prev, dict):
                _totals["turns"] = max(0, int(_prev.get("turns", 0) or 0))
                _totals["turns_with_hits"] = max(0, int(_prev.get("turns_with_hits", 0) or 0))
        except Exception:
            pass
    _totals["turns"] += 1

    # Build a one-line visibility header so the user (via the assistant's
    # context) can tell that memory fired on this turn — both what it
    # recalled right now and what the previous turn persisted.
    header = (
        "Cognee memory: recall "
        f"{counts['graph_context']} memory"
        + (f" / {counts['code']} code" if code_lane else "")
        + "; "
        + saves_segment(saves_last_turn)
    )
    # Writes the server never received are not saves: a buffering outage gets
    # its own segment, plus whatever still waits for replay (SDK-467).
    for segment in buffered_saves_segments(saves_last_turn, warmup_backlog()):
        header += f"; {segment}"

    if scope_timeouts:
        header += "; memory recall timed out"
    # Mark each recalled item so the answer can credit it (SDK-1071); ``marked``
    # holds the text each one opens with, to count the ones that are injected.
    cite = credit_enabled(_plugin_common.CITE_MEMORY_DEFAULT)
    marked: list = []
    memory_sections = _injection_sections(by_source, cite, marked, answer=answer_mode)
    # Reserve the largest possible drop notice before fitting. Replacing it
    # with the actual smaller count (or removing it) can only shrink output.
    entry_count = sum(len(section["entries"]) for section in memory_sections)
    reserved_drop = f"; {entry_count} dropped to fit" if entry_count else ""
    header += reserved_drop
    hint = _report_hint(prompt)
    hint_sections = [{"entries": [hint], "required": True, "counted": False}] if hint else []
    # The credit instruction goes right under the header, not after the memory:
    # Claude Code replaces hook context over 10,000 characters with a file and a
    # 2 KB preview, so anything at the end could be cut off. Reserved with the
    # largest count and corrected after fitting, which can only shrink it; never
    # deduplicated, since the count changes the meaning. It outranks every memory
    # entry but is not required: at the smallest budget it gives way rather than
    # fail the whole recall (SDK-1071).
    first_credit = bool(marked) and not has_credited(_plugin_common._PLUGIN_DIR, _key)
    reserved_instruction = credit_instruction(first_credit, len(marked)) if marked else ""
    instruction_sections = (
        [{"entries": [reserved_instruction], "priority": 100, "counted": False, "dedupe": False}]
        if reserved_instruction
        else []
    )
    sections = (
        [{"entries": [header], "required": True}]
        + instruction_sections
        + hint_sections
        + memory_sections
    )
    if not total and not scope_timeouts:
        sections.append(
            {"entries": ["(no memory matches for this prompt)"], "priority": 1, "counted": False}
        )
    notice = _bounded_notice(header, notice)

    def measure(text):
        return len(json.dumps(_recall_output(text, notice))) + 1

    if cloud_enabled(runtime) and _key_safe and total:
        from _injection_ledger import render as render_deduped

        try:
            full_context, injection_stats, header = render_deduped(
                _key,
                header,
                sections[1:],
                _context_limit(),
                measure=measure,
            )
        except (OSError, ValueError) as exc:
            hook_log("injection_ledger_failed", {"error": str(exc)[:200]})
            full_context, injection_stats = fit_sections(
                sections, _context_limit(), measure=measure
            )
    else:
        full_context, injection_stats = fit_sections(sections, _context_limit(), measure=measure)
    receipt_id = ""
    unavailable = [
        item
        for entries in by_source.values()
        for entry in entries
        for item in evidence_items(entry) or []
        if item.get("status") != "available"
    ]
    if _key_safe:
        try:
            receipt_id = append_receipt(
                _key,
                cognee_session_id=session_id,
                prompt=prompt,
                server_url=service_url,
                per_scope={
                    scope: {**record, "status": scope_status.get(scope, "ok")}
                    for scope, record in per_scope.items()
                },
                sections=memory_sections,
                stats=injection_stats,
                unavailable=unavailable,
                skipped=skip_reason,
            )
        except (OSError, ValueError) as exc:
            hook_log("injection_receipt_failed", {"error": str(exc)[:200]})
    retrieved_counts = counts
    retrieved_total = total
    counts = {source: injection_stats["source_hits"].get(source, 0) for source in counts}
    total = sum(counts.values())
    dropped = injection_stats["entries_dropped"]
    actual_header = full_context.split("\n", 1)[0]
    actual_header = actual_header.replace(
        f"recall {retrieved_counts['graph_context']} memory",
        f"recall {counts['graph_context']} memory",
        1,
    )
    if code_lane:
        actual_header = actual_header.replace(
            f" / {retrieved_counts['code']} code", f" / {counts['code']} code", 1
        )
    if reserved_drop:
        actual_header = actual_header.replace(
            reserved_drop, f"; {dropped} dropped to fit" if dropped else "", 1
        )
    full_context = actual_header + full_context[len(full_context.split("\n", 1)[0]) :]
    if reserved_instruction and reserved_instruction in full_context:
        # Only what survived the budget and the dedupe was injected on this turn.
        found = sum(1 for opening in marked if opening in full_context)
        if found:
            instruction = credit_instruction(first_credit, found)
            full_context = full_context.replace(reserved_instruction, instruction, 1)
            try:
                mark_injected(_plugin_common._PLUGIN_DIR, _key)
            except Exception as exc:
                hook_log("memory_credit_write_failed", {"error": str(exc)[:200]})
        else:
            full_context = full_context.replace("\n\n" + reserved_instruction, "", 1)
    injection_stats["context_chars"] = len(full_context)
    if total:
        _totals["turns_with_hits"] += 1

    # Write last-turn counts so the status line script can render them.
    # Best-effort; failure here must not break the hook output.
    try:
        _state.parent.mkdir(parents=True, exist_ok=True)
        _payload = json.dumps(
            {
                "session_id": session_id,
                # Host session key too: the marker is per-integration, so the
                # status line needs this to tell "my counts" from another live
                # session's before rendering them.
                "session_key": _key,
                "ts": __import__("datetime")
                .datetime.now(__import__("datetime").timezone.utc)
                .isoformat(timespec="seconds"),
                "hits": counts,
                "retrieved_hits": retrieved_counts,
                "entries_dropped": dropped,
                "per_scope": per_scope,
                "saves_last_turn": saves_last_turn,
                "session_totals": _totals,
            }
        )
        # Machine-wide copy: kept because cognee_plugin.py resolves the active
        # session id from it.
        _state.write_text(_payload, encoding="utf-8")
        # Per-session copy, which is what the status line reads: with several
        # terminals open the single shared file only ever holds the counts of
        # whoever prompted last, so every other bar would show nothing (or, worse,
        # a neighbour's numbers).
        if _per is not None:
            _per.parent.mkdir(parents=True, exist_ok=True)
            _per.write_text(_payload, encoding="utf-8")
    except Exception as exc:
        hook_log("last_recall_write_failed", {"error": str(exc)[:200]})

    hook_log(
        "context_lookup_hit" if total else "context_lookup_empty",
        {
            "counts": counts,
            "retrieved_hits": retrieved_total,
            "per_scope": per_scope,
            "saves_last_turn": saves_last_turn,
            "elapsed_ms": elapsed_ms(recall_start),
            "receipt_id": receipt_id,
            # The entry lists hold recalled text: counts only in the log.
            **{
                k: v
                for k, v in injection_stats.items()
                if k not in {"entries", "source_hits", "deduped_entries", "dropped_entries"}
            },
        },
    )
    message = (
        f"injected context ({counts})"
        if total
        else "no recall matches"
        if not retrieved_total
        else "no new memory injected"
    )
    if dropped:
        message += f"; {dropped} dropped to fit"
    notify(f"{message}; saves last turn {saves_last_turn}")

    from _session_stats import update as update_stats

    update_stats(
        _key,
        recalls=1,
        hits=int(total > 0),
        entries_injected=injection_stats["entries_kept"],
        entries_deduped=injection_stats.get("entries_deduped", 0),
        entries_over_budget=dropped,
        entries_unavailable=len(unavailable),
        chars_injected=len(full_context),
        dedup_chars_saved=injection_stats.get("dedup_chars_saved", 0),
        dedup_measurements=int("dedup_chars_saved" in injection_stats),
        recall_ms=elapsed_ms(recall_start),
        metadata={"dataset": session_dataset, "session_id": session_id, "server_url": service_url},
    )

    # Audit log: persist full recall details per turn. The hook output stays a
    # short summary because Codex renders additionalContext in the terminal.
    try:
        from datetime import datetime as _dt
        from datetime import timezone as _tz
        from pathlib import Path as _Path

        from _capture_policy import sanitize as _sanitize
        from _logfiles import append_line as _append_log_line

        _audit = _Path.home() / ".cognee-plugin" / "claude-code" / "recall-audit.log"
        # Full prompt + full injected context per line averaged ~9 KB a turn and
        # made this the fastest-growing file in the state dir. The audit is for
        # seeing *what* was recalled, which the head of each field shows; the
        # complete context still reaches the model via additionalContext.
        _append_log_line(
            _audit,
            json.dumps(
                {
                    "ts": _dt.now(_tz.utc).isoformat(timespec="seconds"),
                    "session_id": session_id,
                    # Joins this line to its receipt (SDK-1098).
                    "receipt_id": receipt_id,
                    "prompt": _audit_clip(prompt, _AUDIT_PROMPT_CHARS),
                    "hits": counts,
                    "retrieved_hits": retrieved_counts,
                    "per_scope": per_scope,
                    # The header the user sees: an empty recall no longer
                    # puts it in the injected context (SDK-1071).
                    "header": header,
                    "context": _audit_clip(_sanitize(full_context), _AUDIT_CONTEXT_CHARS),
                    # deduped_entries and dropped_entries hold whole recalled
                    # entries; the hook.log line leaves them out too.
                    **{
                        k: v
                        for k, v in injection_stats.items()
                        if k not in {"entries", "deduped_entries", "dropped_entries"}
                    },
                }
            ),
        )
    except Exception as exc:
        hook_log("recall_audit_write_failed", {"error": str(exc)[:200]})

    return _recall_output(full_context, notice), total


def _coding_prompt(payload: dict) -> dict | None:
    """Coding memory (SDK-1336): record the request's start, then give the lessons
    block once per session instead of a recall per prompt. Fails open."""
    import _coding_memory

    prompt = payload.get("prompt", "")
    prompt = prompt if isinstance(prompt, str) else ""
    cwd = str(payload.get("cwd") or "") or os.getcwd()
    key = get_session_key()
    block = ""
    try:
        with quiet_hook_output("session-context-lookup"):
            _coding_memory.begin_turn(key, prompt, cwd)
            from _capture_policy import sanitize

            block = _coding_memory.deliver(key, str(sanitize(prompt)), cwd)
    except Exception as exc:
        hook_log("coding_delivery_failed", {"error": str(exc)[:200]})
        return None
    if not block:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": block,
        }
    }


def _recall_answer_enabled() -> bool:
    """Whether the per-prompt graph recall asks the server for its answer.

    Off by default: the hook asks for the retrieved context and the agent writes
    the answer. COGNEE_RECALL_ANSWER=true asks the server for its completion
    with sources instead, for a deployment whose retrieved context is far larger
    than the injection limit. Every prompt that reaches recall then costs one
    server-side completion.
    """
    return os.environ.get("COGNEE_RECALL_ANSWER", "").strip().lower() in {"1", "true", "yes", "on"}


def _recall_min_prompt_chars() -> int:
    """Prompts shorter than this skip recall (capture keeps its own 5-char floor).

    COGNEE_RECALL_MIN_PROMPT_CHARS lets a host raise the floor so acknowledgements
    and one-word nudges do not cost a lookup and an injected context block. The
    default matches the stock gate, so an unset variable changes nothing.
    """
    raw = os.environ.get("COGNEE_RECALL_MIN_PROMPT_CHARS", "").strip()
    try:
        return max(5, int(raw)) if raw else 5
    except ValueError:
        return 5


def _recall_budget(runtime: dict) -> float:
    """Seconds the per-prompt recall may take on a server that is not marked slow."""
    return _float_env("COGNEE_RECALL_BUDGET", 45.0 if cloud_enabled(runtime) else 20.0)


#: Seconds the code-graph diagram lookup is always given. It runs beside the
#: recall and is waited for until this much time has passed or the recall has
#: returned, whichever is later, so it adds to a prompt at most what is left of
#: this when the recall comes back early.
_DIAGRAM_TIMEOUT = 6.0

#: Seconds more the session's first prompt waits for a diagram still being
#: looked up when the recall returns. The server loads a dataset's code graph
#: on the first code request and keeps it for a minute (cognee's
#: CODE_GRAPH_CACHE_TTL_SECONDS), so that request can take 5-12 s on Cognee
#: Cloud, and the diagram's requests, which wait on one another, end after a
#: recall that ran beside them. By the time the recall is back the graph is
#: loaded, and what the diagram still asks takes about a second.
_FIRST_PROMPT_DIAGRAM_GRACE = 6.0

#: Seconds more a later prompt waits for its diagram, only when it may carry one
#: (``_code_diagram.note_expected``: it names a symbol not yet offered in an
#: indexed repository). The server drops a code graph after a minute without a
#: code request, so a prompt after a pause meets the same load as the first one,
#: and its lookup had answered one request when the recall came back. Any other
#: prompt gets no extra wait, so that a diagram never delays its reply.
_CODE_PROMPT_DIAGRAM_GRACE = 6.0


def _diagram_grace(first_prompt: bool, note_expected: bool) -> float:
    """Seconds more to wait for a diagram still being looked up when the recall returns."""
    if first_prompt:
        return _FIRST_PROMPT_DIAGRAM_GRACE
    return _CODE_PROMPT_DIAGRAM_GRACE if note_expected else 0.0


def _first_prompt_of_session() -> bool:
    """Whether no recall has run yet in this session (its stats count none)."""
    try:
        from _session_stats import read as read_stats

        return int(read_stats(get_session_key()).get("recalls") or 0) == 0
    except Exception:
        return False


def _diagram_log(kind: str, detail: dict) -> None:
    """What ``_code_diagram`` reports: a failed step, what became of a first look,
    or why a name the prompt gave drew nothing (``skipped``)."""
    if kind == "first_look":
        hook_log("code_diagram_first_look", detail)
    elif kind == "skipped":
        hook_log("code_diagram_skipped", detail)
    else:
        hook_log("code_diagram_error", detail)


def _diagram_trouble(service_url: str) -> str:
    """Why no diagram request should go to this server now, or "".

    The guards the recall has for a server in trouble: its recorded failure
    state and the shared circuit breaker.
    """
    try:
        from _cognee_client import breaker_open

        if breaker_open(service_url)[0]:
            return "breaker_open"
    except Exception:
        pass
    state, _same, known_bad = _recorded_connection(service_url)
    return state if known_bad else ""


def _offered_diagrams() -> tuple:
    """The neighbourhoods this session was already offered (none when it cannot be read)."""
    try:
        from _injection_ledger import diagram_keys

        return tuple(diagram_keys(get_session_key()))
    except Exception:
        return ()


def _start_diagram_lookup(prompt: str, cwd: str, grace: float = 0.0):
    """Start looking for a code-graph diagram to show with this prompt (SDK-1885).

    Runs in a thread beside the recall and returns a function that waits for
    its offer ({} for none): the architecture diagram a repository is shown
    once, or the neighbours of a symbol the prompt names. See
    ``_code_diagram.prompt_offer``. It is not part of the recall, and its
    failure costs the diagram only. None to a server the recall's guards hold
    back from. Its requests share one deadline, the recall's own budget (the
    slow budget on a server marked slow), as the lookup can be waited for no
    longer than the recall runs; ``wait`` stops at ``_DIAGRAM_TIMEOUT`` or when
    it is called after the recall, whichever is later, and waits up to
    ``grace`` seconds more for a lookup still running then. A lookup it stops
    waiting for is logged (``code_diagram_skipped``, reason ``timeout``) with
    how many of its requests the server had answered.
    """
    found: dict = {}
    answered: list = []
    started = time.monotonic()

    def work():
        try:
            import _code_diagram
            import _code_graph

            runtime = resolve_runtime_mode()
            service_url = str(runtime.get("base_url") or "")
            trouble = _diagram_trouble(service_url)
            if trouble:
                hook_log("code_diagram_skipped", {"reason": trouble})
                return
            budget = _recall_budget(runtime)
            if time.time() < recall_slow_until(service_url):
                budget = min(budget, _float_env("COGNEE_RECALL_SLOW_BUDGET", 5.0))
            deadline = started + budget

            def left() -> float:
                return deadline - time.monotonic()

            def fetch(dataset: str, code_query: dict):
                result = recall_via_http(
                    "code graph",
                    session_id="",
                    top_k=TOP_K,
                    scope=["code"],
                    dataset=dataset,
                    code_query=code_query,
                    timeout=left(),
                )
                answered.append(code_query.get("operation"))
                return result

            def confirm(state: dict) -> bool:
                from _plugin_common import _api_key

                return _code_graph.confirm_pending_completed(
                    state, service_url, _api_key(), request_timeout=min(left(), 5.0)
                )

            found["offer"] = _code_diagram.prompt_offer(
                prompt,
                cwd,
                service_url,
                fetch,
                confirm=confirm,
                offered=_offered_diagrams(),
                log=_diagram_log,
            )
        except Exception as exc:
            hook_log("code_diagram_error", {"step": "diagram lookup", "error": str(exc)[:200]})

    thread = threading.Thread(target=work, name="cognee-code-diagram", daemon=True)
    thread.start()

    def wait() -> dict:
        # Called once the recall has returned: what is left of the diagram's own
        # time, and nothing past a recall that took longer, but ``grace`` more for
        # a lookup still running (see ``_diagram_grace``). One still running
        # after that is a daemon thread, and its late answer is dropped.
        thread.join(max(0.0, started + _DIAGRAM_TIMEOUT - time.monotonic()))
        if thread.is_alive() and grace > 0:
            thread.join(grace)
        if thread.is_alive():
            hook_log(
                "code_diagram_skipped",
                {
                    "reason": "timeout",
                    "waited_s": round(time.monotonic() - started, 1),
                    "grace_s": grace,
                    "requests_answered": len(answered),
                },
            )
        offer = found.get("offer")
        return offer if isinstance(offer, dict) else {}

    return wait


def _appended(output: dict | None, block: str) -> dict:
    """A copy of ``output`` with ``block`` after the recalled context."""
    if not output:
        return {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": block,
            }
        }
    specific = dict(output.get("hookSpecificOutput") or {"hookEventName": "UserPromptSubmit"})
    context = str(specific.get("additionalContext") or "")
    specific["additionalContext"] = f"{context}\n\n{block}" if context else block
    return {**output, "hookSpecificOutput": specific}


def _with_diagram(output: dict | None, offer) -> tuple:
    """``(output, form)``: ``output`` with the offered diagram note after the recalled context.

    The note names a saved diagram and says how to show it; no diagram goes
    into the context. ``form`` is ``block`` when the note went in, "" when it
    did not (no offer, or no room). The printed output never passes the
    injection limit: past it Claude Code replaces the hook's context with a
    file and a short preview, and the recalled memory would be lost with it.
    """
    if not isinstance(offer, dict) or not offer.get("block"):
        return output, ""
    text = str(offer["block"])
    kind = str(offer.get("kind") or "")
    candidate = _appended(output, text)
    if len(json.dumps(candidate)) + 1 <= injection_limit():
        detail = {"chars": len(text), "form": "block", "kind": kind}
        detail.update({k: offer[k] for k in ("matches", "drawn", "has_more") if k in offer})
        hook_log("code_diagram_offered", detail)
        return candidate, "block"
    hook_log("code_diagram_skipped", {"reason": "no_room", "kind": kind})
    return output, ""


def _record_offered(offer: dict) -> None:
    """Record the offer's name and places as offered for the rest of the session."""
    keys = offer.get("keys") or ([offer["key"]] if offer.get("key") else [])
    if not keys:
        return
    from _injection_ledger import add_diagram_key

    session = get_session_key()
    for key in keys:
        add_diagram_key(session, str(key))


def _diagram_delivered(offer: dict) -> None:
    """After the hook printed an offered diagram note: it now counts as shown."""
    try:
        import _code_diagram

        _code_diagram.delivered(offer, log=_diagram_log)
        _record_offered(offer)
    except Exception as exc:
        hook_log("code_diagram_error", {"step": "delivery record", "error": str(exc)[:200]})


def _diagram_dropped(offer: dict) -> None:
    """An offer that put no note in: not fetched again on every prompt.

    Left out for lack of room, or a name that drew nothing (``skipped``). A
    name counts as offered for the session; a first look counts as one of its
    attempts.
    """
    try:
        import _code_diagram

        _code_diagram.dropped(offer, log=_diagram_log)
        _record_offered(offer)
    except Exception as exc:
        hook_log("code_diagram_error", {"step": "drop record", "error": str(exc)[:200]})


def _reserve_for_diagram_note(prompt: str, cwd: str) -> int:
    """Characters to keep out of the recall's budget for a diagram note.

    Set before the recall starts, from local state alone, and only on a prompt
    that may carry a note (``_code_diagram.note_expected``): the note is found
    beside the recall, and the two must fit in one hook output together.
    """
    try:
        import _code_diagram

        service_url = str(resolve_runtime_mode().get("base_url") or "")
        if _diagram_trouble(service_url):
            return 0
        if _code_diagram.note_expected(prompt, cwd, service_url, offered=_offered_diagrams()):
            return _code_diagram.NOTE_RESERVE
    except Exception as exc:
        hook_log("code_diagram_error", {"step": "reserve", "error": str(exc)[:200]})
    return 0


def main():
    if is_observer_child():
        return
    payload_raw = sys.stdin.read()
    if not payload_raw.strip():
        return

    try:
        payload = json.loads(payload_raw)
    except json.JSONDecodeError:
        return

    from _recall_prompt import recall_user_prompt

    prompt = recall_user_prompt(
        payload,
        on_skip=lambda reason: hook_log(
            "context_lookup_machine_prompt_skipped", {"reason": reason}
        ),
    )
    if not prompt:
        return
    payload = {**payload, "prompt": prompt}

    session_key_candidate, session_key_source = resolve_session_key_from_payload(payload)
    if session_key_candidate:
        set_session_key(session_key_candidate)
    hook_log(
        "context_lookup_session_key", {"source": session_key_source, "value": session_key_candidate}
    )
    if not get_session_key():
        hook_log("context_lookup_missing_session_key")
        return

    if coding_memory_enabled():
        output = _coding_prompt(payload)
        if output:
            print(json.dumps(output))
        return

    prompt = payload.get("prompt", "")
    try:
        from _capture_policy import sanitize

        # Every recall lane and the audit line see only this copy.
        prompt = sanitize(prompt) if isinstance(prompt, str) else ""
    except Exception as exc:  # a malformed custom pattern: no recall, never the raw text
        hook_log("context_lookup_sanitize_failed", {"error": str(exc)[:200]})
        return
    if not prompt or len(prompt) < 5:
        return
    # Only a raised floor applies here: the stock gate above keeps its exact
    # behavior (whitespace counts), so an unset variable changes nothing.
    min_chars = _recall_min_prompt_chars()
    if min_chars > 5 and len(prompt.strip()) < min_chars:
        hook_log("context_lookup_short_prompt", {"chars": len(prompt.strip()), "min": min_chars})
        return
    cwd = str(payload.get("cwd") or "") or os.getcwd()

    notice_output = with_base_url_notice(None, "UserPromptSubmit") or {}
    notice = str(notice_output.get("hookSpecificOutput", {}).get("additionalContext") or "")
    output = None
    global _context_reserve
    _context_reserve = _reserve_for_diagram_note(prompt, cwd)
    grace = _diagram_grace(_first_prompt_of_session(), _context_reserve > 0)
    diagram = _start_diagram_lookup(prompt, cwd, grace=grace)
    try:
        with quiet_hook_output("session-context-lookup"):
            output = asyncio.run(_run(prompt, cwd, notice=notice))
    except Exception as exc:
        hook_log("context_lookup_exception", {"error": str(exc)[:200]})
        phase_end("recalling", count=0, ok=False)
    if output is None and notice:
        header = "Cognee memory: recall unavailable"
        output = _recall_output(header, _bounded_notice(header, notice))
    offer = diagram()
    output, form = _with_diagram(output, offer)
    if output:
        print(json.dumps(output))
    if form:
        _diagram_delivered(offer)
    elif offer:
        _diagram_dropped(offer)


if __name__ == "__main__":
    main()
