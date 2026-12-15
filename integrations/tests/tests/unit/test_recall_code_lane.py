"""The code lane inside the per-prompt recall fan-out.

This lane runs on the keystroke->answer path, so its whole design is "cost
nothing unless it can pay for itself". These tests pin that bargain end to end
through ``_run``:

  * an ordinary prompt dispatches exactly the one memory request — no extra
    request, no extra budget spent, and the visibility header keeps the shape
    its consumers already parse;
  * a prompt naming a symbol inside an INDEXED repo adds a second request,
    carrying the repo's own dataset and a structured ``code_query`` — the
    memory request is untouched, because the lane is additive, never a
    substitute;
  * code facts are injected under their own heading, ahead of memory, and
    counted separately;
  * a failure anywhere in the gate degrades to "no code lane" rather than
    taking the prompt's memory down with it.

The gate's pure logic lives in unit/test_code_graph_gate.py; the wire contract
in integration/test_code_graph.py.
"""

from __future__ import annotations

import pytest
from utils.recall import CODE_SCOPES, SCOPES, URL, drive_recall

#: A 1.6.0-shaped memory item: the server's rendered LLM input, question and all.
MEMORY = {"graph": [{"source": "graph", "text": "The question is: `q`\n\nContext:\n`a`"}]}


def _header(run) -> str:
    """The one-line visibility header, wherever the suite puts it.

    claude-code nests systemMessage inside hookSpecificOutput; codex keeps it
    for the Stop hook to print under the answer. The header text is identical.
    """
    return run.message()


@pytest.fixture
def lookup(suite, hook_module):
    return hook_module(suite, "session-context-lookup.py")


@pytest.fixture
def indexed_repo(suite, isolated_modules, tmp_path):
    """A repo recorded as indexed, so the lane's opt-in requirement is met.

    Indexed on the server ``drive_recall`` talks to, which is a remote one: the
    state is the one a server-side clone of this checkout leaves. Where graphs
    are bound to the server that built them, the state names that server.
    """
    cg = isolated_modules(suite, "_code_graph")
    repo = tmp_path / "proj"
    (repo / "src").mkdir(parents=True)
    state = {
        "spec": "https://github.com/acme/proj",
        "spec_kind": "url",
        "repo_root": str(repo),
        "dataset": "codebase-proj",
        "fingerprint": "seed",
    }
    if suite.asks_before_code_index:
        state["server"] = cg.server_identity(URL)
    cg.save_repo_state(state)
    return repo


# ── the lane stays off ─────────────────────────────────────────────────────


def test_conversational_prompt_dispatches_only_the_memory_request(
    lookup, monkeypatch, indexed_repo
):
    """Inside an indexed repo, prose still costs nothing extra."""
    run = drive_recall(
        lookup, monkeypatch, prompt="thanks, that looks right", cwd=str(indexed_repo)
    )
    assert run.calls == list(SCOPES)
    assert not run.fired("code_lane_armed")


def test_identifier_outside_an_indexed_repo_does_not_arm(lookup, monkeypatch, tmp_path):
    """No opt-in for this checkout — the lane must not query someone else's graph."""
    run = drive_recall(lookup, monkeypatch, prompt="what calls process_payment?", cwd=str(tmp_path))
    assert run.calls == list(SCOPES)


def test_header_shape_is_unchanged_when_the_lane_is_off(suite, lookup, monkeypatch):
    """The one-line header is parsed downstream; adding a code counter to every
    turn would change a line that most turns have no code content for.

    claude-code's header counts the memory items (``recall N memory``); codex's
    reads in plain words (``N memory hits · … turns had hits this session``).
    """
    run = drive_recall(lookup, monkeypatch, prompt="what happened earlier", recall=MEMORY)
    header = _header(run)
    assert "code" not in header
    if not suite.has_rich_statusline:
        assert "memory hit" in header and "turns had hits this session" in header
    else:
        assert "Cognee · recall 1 memory; " in header


# ── the lane fires ─────────────────────────────────────────────────────────


def test_identifier_in_an_indexed_repo_adds_the_lane(lookup, monkeypatch, indexed_repo):
    run = drive_recall(
        lookup,
        monkeypatch,
        prompt="what calls process_payment?",
        cwd=str(indexed_repo / "src"),
    )
    # Additive: the memory request still ran alongside it. The two are
    # dispatched concurrently, so only membership is meaningful, not order.
    assert sorted(run.calls) == sorted(CODE_SCOPES), run.calls

    armed = run.detail("code_lane_armed")
    assert armed["identifier"] == "process_payment"
    assert armed["dataset"] == "codebase-proj"


def test_lane_carries_the_repo_dataset_and_structured_query(lookup, monkeypatch, indexed_repo):
    """The repo's own narrow dataset — not the session dataset — and a
    deterministic code_query the server can execute without an LLM."""
    run = drive_recall(lookup, monkeypatch, prompt="explain UserService", cwd=str(indexed_repo))
    code_kwargs = run.kwargs["code"]
    assert code_kwargs["dataset"] == "codebase-proj"
    assert code_kwargs["code_query"]["operation"] == "query_facts"
    assert code_kwargs["code_query"]["name"] == "UserService"


def test_the_memory_request_keeps_the_session_dataset(lookup, monkeypatch, indexed_repo):
    """The code lane's dataset override must not leak into the memory request."""
    run = drive_recall(lookup, monkeypatch, prompt="explain UserService", cwd=str(indexed_repo))
    for scope in SCOPES:
        assert run.kwargs[scope].get("dataset") != "codebase-proj"
        assert run.kwargs[scope].get("code_query") is None


def test_code_facts_are_injected_ahead_of_memory_and_counted(
    suite, lookup, monkeypatch, indexed_repo
):
    run = drive_recall(
        lookup,
        monkeypatch,
        prompt="what calls process_payment?",
        cwd=str(indexed_repo),
        recall={
            **MEMORY,
            "code": [{"source": "code", "text": "process_payment (function) — billing/pay.py:42"}],
        },
    )
    context = run.output["hookSpecificOutput"]["additionalContext"]
    assert "=== Code graph facts ===" in context
    assert "billing/pay.py:42" in context
    # Deterministic facts read first; the rendered memory block follows.
    assert context.index("=== Code graph facts ===") < context.index(suite.memory_heading)

    counts = run.detail("context_lookup_hit")["counts"]
    assert counts["code"] == 1 and counts["graph_context"] == 1
    assert "1 code" in _header(run)


def test_a_query_facts_payload_renders_one_line_per_symbol(lookup, monkeypatch, indexed_repo):
    """The server's JSON is for machines; the model gets ``name [kind] file:line``."""
    payload = (
        '{"operation": "query_facts", "facts": [{"name": "billing/pay.process_payment", '
        '"file": "billing/pay.py", "line": 42, "symbol_kind": "function", '
        '"relations": [{"type": "calls", "target": "billing/card.validate_card"}]}], '
        '"total": 1, "offset": 0, "limit": 5, "has_more": false}'
    )
    run = drive_recall(
        lookup,
        monkeypatch,
        prompt="what calls process_payment?",
        cwd=str(indexed_repo),
        recall={**MEMORY, "code": [{"source": "code", "text": payload}]},
    )
    context = run.output["hookSpecificOutput"]["additionalContext"]
    assert "- billing/pay.process_payment [function] billing/pay.py:42" in context
    assert "  → calls billing/card.validate_card" in context
    assert '"operation"' not in context, "raw JSON must not reach the model"
    assert run.detail("context_lookup_hit")["counts"]["code"] == 1


def test_an_empty_query_facts_payload_is_a_miss_not_a_hit(lookup, monkeypatch, indexed_repo):
    """36 of 57 armed turns on a real install injected ``{"facts": []}`` and
    counted it as a hit (SDK-904). The server's empty answer is a miss."""
    empty = (
        '{"operation": "query_facts", "facts": [], "total": 0, "offset": 0, '
        '"limit": 5, "has_more": false}'
    )
    run = drive_recall(
        lookup,
        monkeypatch,
        prompt="what calls process_payment?",
        cwd=str(indexed_repo),
        recall={**MEMORY, "code": [{"source": "code", "text": empty}]},
    )
    context = run.output["hookSpecificOutput"]["additionalContext"]
    assert "=== Code graph facts ===" not in context and '"facts": []' not in context
    assert run.detail("context_lookup_hit")["counts"]["code"] == 0
    assert "0 code" in _header(run)


def test_empty_code_lane_is_not_an_error(lookup, monkeypatch, indexed_repo):
    """A seed the graph cannot resolve returns nothing server-side; the turn
    must look exactly like a normal turn that found no code facts."""
    run = drive_recall(
        lookup,
        monkeypatch,
        prompt="what calls process_payment?",
        cwd=str(indexed_repo),
        recall=MEMORY,
    )
    context = run.output["hookSpecificOutput"]["additionalContext"]
    assert "=== Code graph facts ===" not in context
    assert "0 code" in _header(run)
    assert not run.fired("recall_error")


# ── failure containment ────────────────────────────────────────────────────


def test_a_broken_gate_never_breaks_the_prompt(lookup, monkeypatch, indexed_repo):
    """The gate is best-effort: if it raises, recall proceeds without the lane."""
    import sys
    import types

    broken = types.ModuleType("_code_graph")

    def _boom(*_a, **_kw):
        raise RuntimeError("gate exploded")

    broken.auto_code_lane = _boom
    monkeypatch.setitem(sys.modules, "_code_graph", broken)

    run = drive_recall(
        lookup,
        monkeypatch,
        prompt="what calls process_payment?",
        cwd=str(indexed_repo),
        recall=MEMORY,
    )
    assert run.calls == list(SCOPES)
    assert run.fired("code_lane_gate_error")
    assert "The question is: `q`" in run.output["hookSpecificOutput"]["additionalContext"]


# ── the server the recall goes to decides ──────────────────────────────────


@pytest.mark.parametrize(("server", "armed"), [(URL, True), ("https://other.example", False)])
def test_the_lane_reads_only_a_graph_on_the_server_it_queries(
    suite, lookup, monkeypatch, isolated_modules, tmp_path, server, armed
):
    """A graph lives on the server that built it. The lane asks the server this
    recall goes to, so a graph on another one (another tenant, another local
    port) would be a dataset that server does not have."""
    if not suite.asks_before_code_index:
        pytest.skip("this host's code lane does not bind graphs to a server")
    cg = isolated_modules(suite, "_code_graph")
    repo = tmp_path / "proj"
    (repo / "src").mkdir(parents=True)
    cg.save_repo_state(
        {
            "spec": "https://github.com/acme/proj",
            "spec_kind": "url",
            "repo_root": str(repo),
            "server": cg.server_identity(server),
            "dataset": "codebase-proj",
            "fingerprint": "seed",
        }
    )
    run = drive_recall(
        lookup, monkeypatch, prompt="what calls process_payment?", cwd=str(repo / "src")
    )
    assert bool(run.fired("code_lane_armed")) is armed
    assert sorted(run.calls) == sorted(CODE_SCOPES if armed else SCOPES), run.calls
