"""PreToolUse(Read) file context (``file-context.py``, Claude Code only).

The hook is additive and must be cheap, so the tests pin its two contracts:

* the gates — nothing is fetched (and nothing printed) for a disabled hook, a
  non-file Read, a sensitive path, a path already served this session, a
  server known to be down, or a file no lane can say anything about;
* the rendering — the code-graph facts collapse into a compact map (symbols by
  kind with line numbers, cross-file calls, imports) and come back in the
  documented ``hookSpecificOutput.additionalContext`` shape.

Everything the hook would ask the server is faked at ``recall_via_http``; the
indexed-repo lookup is faked at ``_code_graph.find_indexed_repo``.
"""

from __future__ import annotations

import json
import sys

import pytest

_SESSION = "host-session-1"


@pytest.fixture
def fc(suite, hook_module):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: file-context.py is a Claude Code hook")
    return hook_module(suite, "file-context.py")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    return root


def _facts(rel="pkg/mod.py"):
    stem = rel.rsplit(".", 1)[0]
    return [
        {
            "kind": "file_ref",
            "name": rel,
            "file": rel,
            "line": 1,
            "relations": [{"type": "calls", "target": "pkg/log.get_logger"}],
        },
        {
            "kind": "symbol",
            "name": f"{stem}.Widget",
            "line": 10,
            "properties": {"symbol_kind": "class", "exported": True},
            "relations": [
                {"type": "calls", "target": f"{stem}._helper"},  # in-file: not "calls out"
                {"type": "calls", "target": "pkg/util.normalize"},
                {"type": "has_method", "target": f"{stem}.Widget.run"},
            ],
        },
        {
            "kind": "symbol",
            "name": f"{stem}.Widget.run",
            "line": 14,
            "properties": {"symbol_kind": "method", "exported": True},
            "relations": [],
        },
        {
            "kind": "symbol",
            "name": f"{stem}._helper",
            "line": 3,
            "properties": {"symbol_kind": "function", "exported": False},
            "relations": [],
        },
        {"kind": "dependency", "name": f"{stem} -> os", "line": 1},
        {"kind": "dependency", "name": f"{stem} -> pkg.util", "line": 2},
    ]


def _payload(path, cwd=""):
    return {
        "session_id": _SESSION,
        "cwd": str(cwd),
        "hook_event_name": "PreToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": str(path)},
    }


@pytest.fixture
def wire(fc, repo, monkeypatch, isolated_modules, suite):
    """Fake the indexed repo + server; return (calls, run) where calls records recalls."""
    code_graph = isolated_modules(suite, "_code_graph")
    calls: list[dict] = []
    state = {"repo_root": str(repo), "dataset": "codebase-repo-1234"}
    monkeypatch.setattr(
        code_graph,
        "find_indexed_repo",
        lambda cwd, **_kw: state if str(cwd).startswith(str(repo)) else {},
    )

    def fake_recall(query, **kw):
        calls.append({"query": query, **kw})
        if kw.get("scope") == ["code"]:
            return [{"source": "code", "raw": {"operation": "query_facts", "facts": _facts()}}]
        return [{"source": "graph", "text": "We decided Widget.run must stay idempotent."}]

    monkeypatch.setattr(fc, "recall_via_http", fake_recall)
    monkeypatch.setitem(fc.recall_graph.__globals__, "recall_via_http", fake_recall)
    monkeypatch.setattr(
        fc,
        "load_resolved",
        lambda *a, **k: {"session_id": "cognee-sess", "dataset": "agent_sessions"},
    )
    monkeypatch.setitem(fc.server_known_bad.__globals__, "read_connection_state", lambda: {})
    return calls


# ── rendering ────────────────────────────────────────────────────────────────


def test_code_facts_render_as_compact_map(fc):
    block = fc.format_code_facts(_facts(), "pkg/mod.py")
    lines = block.splitlines()
    assert lines[0] == "Symbols in pkg/mod.py (name:line):"
    # Kinds in a stable order, names shortened to the file, private flagged.
    assert "  classes: Widget:10" in lines
    assert "  functions: _helper:3 (private)" in lines
    assert "  methods: Widget.run:14" in lines
    # Only cross-file calls are listed, including module-level (file_ref) ones.
    calls = next(line for line in lines if line.startswith("Calls out to:"))
    assert "pkg/util (normalize)" in calls
    assert "pkg/log (get_logger)" in calls
    assert "_helper" not in calls
    assert "Imports: os, pkg.util" in lines


def test_code_facts_cap_symbols(fc):
    facts = [
        {
            "kind": "symbol",
            "name": f"pkg/mod.f{i}",
            "line": i,
            "properties": {"symbol_kind": "function"},
        }
        for i in range(1, 51)
    ]
    block = fc.format_code_facts(facts, "pkg/mod.py", max_symbols=10)
    assert "f10:10" in block and "f11:11" not in block
    assert "… 40 more symbols not shown" in block


def test_empty_facts_render_nothing(fc):
    assert fc.format_code_facts([], "pkg/mod.py") == ""
    assert fc.format_code_facts([{"kind": "file_ref", "name": "pkg/mod.py"}], "pkg/mod.py") == ""


def test_facts_from_accepts_raw_or_text(fc):
    facts = _facts()
    via_raw = fc.facts_from([{"raw": {"facts": facts}}])
    via_text = fc.facts_from([{"text": json.dumps({"facts": facts})}])
    assert len(via_raw) == len(via_text) == len(facts)
    assert fc.facts_from([{"text": "not json"}, "junk", None]) == []


# ── the hook end to end (in-process) ─────────────────────────────────────────


def test_read_in_indexed_repo_injects_code_context(fc, repo, wire, capsys, monkeypatch):
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    out = json.loads(capsys.readouterr().out)
    hso = out["hookSpecificOutput"]
    assert hso["hookEventName"] == "PreToolUse"
    assert "permissionDecision" not in hso  # additive only: never blocks the read
    assert hso["additionalContext"].startswith("## Cognee · about mod.py")
    assert "Widget:10" in hso["additionalContext"]
    assert "\n  classes: Widget:10\n" in hso["additionalContext"]
    assert 'cognee-search.sh "<symbol>" --code' in hso["additionalContext"]
    # The code lane queried the repo's OWN dataset, filtered to this file.
    (call,) = wire
    assert call["dataset"] == "codebase-repo-1234"
    assert call["code_query"] == {
        "operation": "query_facts",
        "file": "pkg/mod.py",
        "limit": fc.CODE_LIMIT,
    }


def test_with_the_credit_line_on_the_files_context_asks_for_it_once_a_turn(
    fc, repo, wire, capsys, monkeypatch
):
    # Coding memory off: the code graph's context of the file. The shared environment
    # turns the credit line off (``_credit``); it is on here.
    monkeypatch.setenv("COGNEE_CREDIT_LINE", "on")
    payload = {**_payload(repo / "pkg" / "mod.py", cwd=repo), "prompt_id": "prompt-0001"}
    _run(fc, monkeypatch, payload)
    context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert context.startswith("## Cognee · about mod.py")
    assert "\n\nCrediting Cognee: " in context

    (repo / "pkg" / "other.py").write_text("y = 2\n", encoding="utf-8")
    _run(fc, monkeypatch, {**payload, "tool_input": {"file_path": str(repo / "pkg" / "other.py")}})
    out = capsys.readouterr().out
    assert "Crediting Cognee" not in out, "the turn had it already"


LATE_LINE = "Cognee · the code index did not answer in 2 s; this read went through unchanged"


def test_a_late_line_and_the_graph_context_come_out_as_one_output(
    fc, repo, wire, capsys, monkeypatch
):
    monkeypatch.setattr(
        fc._read_gate,
        "choose_read_response",
        lambda payload, deadline=None: fc._read_gate.ContextAddition(line=LATE_LINE),
    )
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    out = json.loads(capsys.readouterr().out)
    assert out["systemMessage"] == LATE_LINE
    assert "Widget:10" in out["hookSpecificOutput"]["additionalContext"]
    assert "permissionDecision" not in out["hookSpecificOutput"]


def test_a_late_line_is_shown_without_coding_memory_context(fc, repo, wire, capsys, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "1")
    monkeypatch.setattr(
        fc._read_gate,
        "choose_read_response",
        lambda payload, deadline=None: fc._read_gate.ContextAddition(line=LATE_LINE),
    )
    # A file without lessons: no request leaves the test (a server on the
    # default port would otherwise answer, or be late).
    monkeypatch.setattr(fc, "_coding_lessons_for", lambda payload, deadline=None: ("", ""))
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    assert json.loads(capsys.readouterr().out) == {"systemMessage": LATE_LINE}
    assert wire == []


def test_a_refusal_still_ends_the_hook(fc, repo, wire, capsys, monkeypatch):
    refusal = fc._read_gate.Denial("already read", "Cognee · skipped a repeated read of mod.py")
    monkeypatch.setattr(
        fc._read_gate, "choose_read_response", lambda payload, deadline=None: refusal
    )
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "additionalContext" not in out
    assert wire == []


LESSONS = "## Cognee · lessons for mod.py\n- [L-000001] Retry three times."
LESSON_LINE = 'Cognee · 1 lesson for mod.py: "Retry three times."'


def test_coding_memory_gives_a_late_line_and_lessons_in_one_output(
    fc, repo, wire, capsys, monkeypatch
):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "1")
    deadlines = []

    def decide(payload, deadline=None):
        deadlines.append(deadline)
        return fc._read_gate.ContextAddition(line=LATE_LINE)

    def lessons(payload, deadline):
        deadlines.append(deadline)
        return LESSONS, LESSON_LINE

    monkeypatch.setattr(fc._read_gate, "choose_read_response", decide)
    monkeypatch.setattr(fc, "_coding_lessons_for", lessons)
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    # One JSON document: Claude Code reads nothing from a hook that prints two.
    assert json.loads(capsys.readouterr().out) == {
        "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": LESSONS},
        "systemMessage": f"{LATE_LINE}\n{LESSON_LINE}",
    }
    # The read gate and the lessons share one limit for the server.
    assert len(deadlines) == 2 and deadlines[0] is not None and deadlines[0] == deadlines[1]
    assert wire == []


def test_a_refused_read_in_coding_memory_carries_the_files_lessons(
    fc, repo, wire, capsys, monkeypatch
):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "1")
    refusal = fc._read_gate.Denial("The map of mod.py: ...", "Cognee · mod.py from the code index")
    monkeypatch.setattr(
        fc._read_gate, "choose_read_response", lambda payload, deadline=None: refusal
    )
    monkeypatch.setattr(fc, "_coding_lessons_for", lambda payload, deadline: (LESSONS, LESSON_LINE))
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert out["hookSpecificOutput"]["permissionDecisionReason"] == (
        f"The map of mod.py: ...\n\n{LESSONS}"
    )
    assert out["systemMessage"] == f"Cognee · mod.py from the code index\n{LESSON_LINE}"


def test_no_file_context_when_all_content_exceeds_budget(fc, repo, wire, capsys, monkeypatch):
    monkeypatch.setenv("COGNEE_INJECT_MAX_CHARS", "256")
    monkeypatch.setattr(fc, "format_code_facts", lambda *args: "Symbols\n" + "🧠" * 2000)
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    assert capsys.readouterr().out == ""


def test_small_budget_keeps_first_symbols_and_reports_injected_counts(fc, monkeypatch):
    monkeypatch.setenv("COGNEE_INJECT_MAX_CHARS", "1024")
    monkeypatch.setenv("COGNEE_FILE_CONTEXT_MAX_SYMBOLS", "100")
    facts = [
        {
            "kind": "symbol",
            "name": f"pkg/mod.symbol_{i:03}",
            "line": i,
            "properties": {"symbol_kind": "function"},
        }
        for i in range(1, 101)
    ]
    monkeypatch.setattr(fc, "recall_via_http", lambda *a, **k: [{"raw": {"facts": facts}}])
    context, stats = fc.build_context(
        "/missing/mod.py", {"rel": "pkg/mod.py", "dataset": "code"}, {}, fc.time.monotonic() + 10
    )
    assert "symbol_001:1" in context and "symbol_100:100" not in context
    assert context.count("Symbols in") == 1
    assert "\n\n  functions:" not in context
    assert 0 < stats["code"] < stats["retrieved_code"] == 100
    assert stats["entries_kept"] == stats["code"]
    assert len(json.dumps(fc._output(context))) + 1 <= 1024


def test_same_file_is_served_once_per_ttl(fc, repo, wire, capsys, monkeypatch):
    payload = _payload(repo / "pkg" / "mod.py", cwd=repo)
    _run(fc, monkeypatch, payload)
    assert capsys.readouterr().out.strip()
    _run(fc, monkeypatch, payload)
    assert capsys.readouterr().out == ""
    assert len(wire) == 1


def test_failed_lookup_does_not_mark_file_seen(fc, repo, wire, capsys, monkeypatch):
    """A timeout/error is not an answer: the next Read of the file tries again."""
    real = fc.recall_via_http
    attempts: list[int] = []

    def flaky(query, **kw):
        attempts.append(1)
        if len(attempts) == 1:
            raise TimeoutError("read deadline exhausted")
        return real(query, **kw)

    monkeypatch.setattr(fc, "recall_via_http", flaky)
    payload = _payload(repo / "pkg" / "mod.py", cwd=repo)
    _run(fc, monkeypatch, payload)
    assert capsys.readouterr().out == ""
    _run(fc, monkeypatch, payload)
    assert (
        "Widget:10"
        in json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    )
    assert len(attempts) == 2


def test_empty_answer_still_marks_file_seen(fc, repo, wire, capsys, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(fc, "recall_via_http", lambda q, **kw: calls.append(1) or [])
    payload = _payload(repo / "pkg" / "mod.py", cwd=repo)
    _run(fc, monkeypatch, payload)
    _run(fc, monkeypatch, payload)
    assert capsys.readouterr().out == ""
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("offset", "stale"),
    [(-100.0, True), (+100.0, False), (None, False)],
    ids=["edited-after-index", "indexed-after-edit", "no-index-stamp"],
)
def test_edit_after_index_flags_line_numbers(fc, repo, wire, capsys, monkeypatch, offset, stale):
    """mtime past ``last_index_at`` adds a shifted-lines note; unknown adds nothing."""
    target = repo / "pkg" / "mod.py"
    mtime = target.stat().st_mtime
    state = {"repo_root": str(repo), "dataset": "codebase-repo-1234"}
    if offset is not None:
        state["last_index_at"] = mtime + offset
    monkeypatch.setattr(sys.modules["_code_graph"], "find_indexed_repo", lambda cwd, **_kw: state)
    _run(fc, monkeypatch, _payload(target, cwd=repo))
    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "Widget:10" in ctx  # the map is still served either way
    assert ("line numbers may have shifted" in ctx) is stale


def test_edited_since_index_tolerates_bad_inputs(fc, tmp_path):
    f = tmp_path / "a.py"
    f.write_text("", encoding="utf-8")
    assert not fc.edited_since_index(str(f), None)
    assert not fc.edited_since_index(str(f), "garbage")
    assert not fc.edited_since_index(str(tmp_path / "missing.py"), 1.0)
    assert fc.edited_since_index(str(f), 1.0)


def test_seen_marker_expires(fc, monkeypatch):
    fc.mark_seen(_SESSION, "/a/b.py", now=1000.0)
    assert fc.recently_seen(_SESSION, "/a/b.py", ttl=100.0, now=1050.0)
    assert not fc.recently_seen(_SESSION, "/a/b.py", ttl=100.0, now=1200.0)
    assert not fc.recently_seen(_SESSION, "/other.py", ttl=100.0, now=1050.0)


@pytest.mark.parametrize(
    ("env", "path_name"),
    [
        ({"COGNEE_FILE_CONTEXT": "false"}, "pkg/mod.py"),
        ({}, ".env"),  # sensitive: never even asked about
        ({}, "secrets/id_rsa"),
    ],
)
def test_gates_fetch_nothing(fc, repo, wire, monkeypatch, capsys, env, path_name):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    _run(fc, monkeypatch, _payload(repo / path_name, cwd=repo))
    assert capsys.readouterr().out == ""
    assert wire == []


def test_file_outside_indexed_repo_has_no_lane(fc, tmp_path, wire, capsys, monkeypatch):
    other = tmp_path / "elsewhere" / "x.py"
    other.parent.mkdir()
    other.write_text("", encoding="utf-8")
    _run(fc, monkeypatch, _payload(other))
    assert capsys.readouterr().out == ""
    assert wire == []


def test_known_down_server_is_not_asked(fc, repo, wire, monkeypatch, capsys):
    monkeypatch.setattr(fc, "server_known_bad", lambda: "unreachable")
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    assert capsys.readouterr().out == ""
    assert wire == []


def test_graph_lane_is_opt_in(fc, repo, wire, monkeypatch, capsys):
    monkeypatch.setenv("COGNEE_FILE_CONTEXT_SCOPES", "code,graph")
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "Memory about this file:" in ctx
    assert "Widget.run must stay idempotent" in ctx
    scopes = [c["scope"] for c in wire]
    assert scopes == [["code"], ["graph"]]
    assert wire[1]["search_type"] == "HYBRID_COMPLETION"
    assert wire[1]["dataset"] == "agent_sessions"


def test_non_read_tool_and_bad_payload_are_ignored(fc, wire, capsys, monkeypatch):
    _run(fc, monkeypatch, {"tool_name": "Bash", "tool_input": {"command": "ls"}})
    _run(fc, monkeypatch, "{not json")
    _run(fc, monkeypatch, "")
    assert capsys.readouterr().out == ""
    assert wire == []


def test_observer_child_exits_before_reading(fc, repo, wire, monkeypatch, capsys):
    """Inside the observer's own ``claude -p`` child no hook may call the server."""
    monkeypatch.setenv("COGNEE_OBSERVER_CHILD", "1")
    _run(fc, monkeypatch, _payload(repo / "pkg" / "mod.py", cwd=repo))
    assert capsys.readouterr().out == ""
    assert wire == []


def test_file_path_resolves_relative_to_cwd(fc):
    # normpath uses the platform separator (\\w\\a\\b.py on Windows).
    norm = fc.os.path.normpath
    assert fc.file_path_from({"cwd": "/w", "tool_input": {"file_path": "a/b.py"}}) == norm(
        "/w/a/b.py"
    )
    assert fc.file_path_from({"tool_input": {"file_path": "/abs/x.py"}}) == norm("/abs/x.py")
    assert fc.file_path_from({"tool_input": {}}) == ""
    assert fc.file_path_from({"tool_input": "nope"}) == ""


def _run(fc, monkeypatch, payload) -> None:
    monkeypatch.setattr(fc.sys, "stdin", _Stdin(payload))
    fc.main()


class _Stdin:
    def __init__(self, payload):
        self._text = payload if isinstance(payload, str) else json.dumps(payload)

    def read(self):
        return self._text


@pytest.mark.parametrize(
    ("server", "found"), [("https://cloud.example", True), ("https://other.example", False)]
)
def test_the_code_lane_reads_only_a_graph_on_the_server_it_asks(
    suite, fc, repo, isolated_modules, monkeypatch, server, found
):
    """File context asks the server the hooks talk to, so only a graph built on
    that server answers for the file."""
    cg = isolated_modules(suite, "_code_graph")
    monkeypatch.setenv("COGNEE_LOCAL_API_URL", "https://cloud.example")
    root = repo.resolve()
    cg.save_repo_state(
        {
            "spec": "https://github.com/acme/repo",
            "spec_kind": "url",
            "repo_root": str(root),
            "server": cg.server_identity(server),
            "dataset": "codebase-repo-1234",
            "fingerprint": "seed",
        }
    )
    lane = fc.code_lane_for(str(root / "pkg" / "mod.py"))
    assert (lane.get("dataset") == "codebase-repo-1234") is found
