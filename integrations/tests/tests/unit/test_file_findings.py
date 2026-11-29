"""Code-analysis findings on Read and before an Edit (``_file_findings``, Claude Code only).

``file-context.py`` and ``edit-guidance.py`` print the findings enola's
explainers left about the file at hand. The server is a fake opener
(``utils.code_analysis.FakeServer``); what it answers is real: the results of
the ``insights`` CODE operation over a small repository indexed with the enola
0.5.4 binary (``fixtures/insights_for_file.json``, which says how it was made).

The tests pin:

* the request (one ``insights`` call with ``file``, the explainer set and
  ``informational: false``) and the text of the section;
* what is shown when: once per file on Read, before an Edit the findings about
  the code it replaces first, the rest only when not shown yet;
* that a section which cannot be had (no time, an older server, a server
  error, the setting) costs nothing else: the symbol map and the rules are
  printed as before.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from utils.code_analysis import ANALYZE, RECALL, FakeServer, code_rows, index_by_path, make_repo

_SESSION = "host-session-1"
ORDERS = "shop/services/orders.py"
REAL = json.loads(
    (Path(__file__).parents[2] / "fixtures" / "insights_for_file.json").read_text(encoding="utf-8")
)

CYCLE = "  - [cycles] Cyclic dependency detected (2 modules): shop/models, shop/services"
DEAD_LEGACY = (
    "  - [dead-code] Dead code candidate: function legacy_total:35 (confidence 0.8, may be wrong)"
)
DEAD_TANGLED = (
    "  - [dead-code] Dead code candidate: function tangled:42 (confidence 0.8, may be wrong)"
)
NESTED_TANGLED = (
    "  - [performance] Performance risk (nested-loop, depth 2): tangled:42 "
    "(confidence 0.8, may be wrong)"
)
NESTED_MATRIX = (
    "  - [performance] Performance risk (nested-loop, depth 3): OrderService.matrix:20 "
    "(confidence 0.8, may be wrong)"
)
COMPLEX = (
    "  - [complexity-outliers] High cyclomatic complexity: tangled:42 (15) "
    "(confidence 0.7, may be wrong)"
)
IN_LOOP = (
    "  - [performance] Performance risk (call-in-loop, O(n)): OrderService.list_orders:11 "
    "(confidence 0.6, may be wrong)"
)
COMPOUNDED = (
    "  - [performance] Performance risk (compounded, depth 4+): OrderService.matrix:20 "
    "(confidence 0.5, may be wrong)"
)
#: The server's order: most confident first.
ALL = [
    CYCLE,
    DEAD_LEGACY,
    DEAD_TANGLED,
    NESTED_TANGLED,
    NESTED_MATRIX,
    COMPLEX,
    IN_LOOP,
    COMPOUNDED,
]
FILE_TITLE = "Findings about this file (code analysis, enola):"
EDIT_TITLE = "Findings about the code this edit changes (code analysis, enola):"
OTHER_TITLE = "Other findings about this file (code analysis, enola):"
#: A line of OrderService.list_orders (lines 11-18) and one of legacy_total (35-39).
IN_LIST_ORDERS = "            orders.extend(cursor.fetchall())\n"
IN_LEGACY_TOTAL = "        total += order[1]\n"


def _symbol_facts() -> list:
    """The symbols of orders.py as ``query_facts`` returns them: the facts the findings cite."""
    facts = {}
    for insight in REAL["orders"]["insights"]:
        for fact in insight["evidence"]:
            if fact.get("file") == ORDERS:
                facts[fact["name"]] = fact
    return list(facts.values())


class _Env:
    def __init__(self, fc, eg, ff, server, repo, state, monkeypatch):
        self.fc, self.eg, self.ff, self.server, self.repo = fc, eg, ff, server, repo
        self.state, self.monkeypatch = state, monkeypatch
        self.path = str(repo / ORDERS)

    def read(self, rel=ORDERS, session=_SESSION) -> str:
        return self.fc.run(
            {
                "session_id": session,
                "cwd": str(self.repo),
                "hook_event_name": "PreToolUse",
                "tool_name": "Read",
                "tool_input": {"file_path": str(self.repo / rel)},
            }
        )

    def edit(self, old=IN_LIST_ORDERS, tool="Edit", rel=ORDERS, session=_SESSION) -> str:
        tool_input = {"file_path": str(self.repo / rel)}
        if tool == "MultiEdit":
            tool_input["edits"] = [{"old_string": text, "new_string": "pass\n"} for text in old]
        elif tool == "Write":
            tool_input["content"] = "x = 1\n"
        else:
            tool_input.update(old_string=old, new_string="pass\n")
        return self.eg.run(
            {
                "session_id": session,
                "cwd": str(self.repo),
                "hook_event_name": "PreToolUse",
                "tool_name": tool,
                "tool_input": tool_input,
            },
            opener=self.server,
        )

    def asked(self) -> list:
        """The ``insights`` requests the server got."""
        return [body["code_query"] for body in self.server.bodies(RECALL)]

    def events(self, name="file_findings_skipped") -> list:
        import _plugin_common

        lines = _plugin_common._HOOK_LOG.read_text(encoding="utf-8").splitlines()
        return [json.loads(line)["detail"] for line in lines if '"%s"' % name in line]


def _answer(body):
    by_file = {ORDERS: "orders", "store/store.go": "store", "shop/models/cart.py": "cart"}
    return 200, code_rows(REAL[by_file[body["code_query"]["file"]]])


@pytest.fixture
def env(suite, hook_module, isolated_modules, monkeypatch, tmp_path):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the findings hooks are Claude Code hooks")
    fc = hook_module(suite, "file-context.py")
    eg = hook_module(suite, "edit-guidance.py")
    # Loaded last: the hooks import _file_findings when they run, and each
    # isolated load pops the modules loaded before it.
    ff = isolated_modules(suite, "_file_findings")
    code_graph = ff._code_analysis._code_graph
    server = FakeServer()
    repo = make_repo(tmp_path / "proj")
    (repo / ORDERS).parent.mkdir(parents=True)
    (repo / ORDERS).write_text(REAL["orders_source"], encoding="utf-8")
    (repo / "shop" / "models").mkdir()
    (repo / "shop" / "models" / "cart.py").write_text("class Cart:\n    pass\n", encoding="utf-8")
    state = index_by_path(code_graph, repo)
    repo = type(repo)(state["repo_root"])
    server.on("POST", RECALL, _answer)
    monkeypatch.setattr(ff, "_runtime", lambda: server.rt)
    # file-context.py passes no opener: its requests leave through the client's own.
    monkeypatch.setattr(ff._code_analysis, "_HTTPS_OPENER", SimpleNamespace(open=server))
    monkeypatch.setattr(eg, "_runtime", lambda: server.rt)
    for hook in (fc, eg):
        monkeypatch.setattr(hook, "read_connection_state", lambda: {})
    monkeypatch.setattr(
        fc,
        "recall_via_http",
        lambda query, **kw: [
            {"source": "code", "raw": {"operation": "query_facts", "facts": _symbol_facts()}}
        ],
    )
    monkeypatch.setattr(fc, "lessons_block", lambda *a, **k: "")
    monkeypatch.setattr(fc, "load_resolved", lambda *a, **k: {"session_id": "cognee-sess"})
    return _Env(fc, eg, ff, server, repo, state, monkeypatch)


def _section(context: str, title: str) -> list:
    """The entries under ``title``: up to the next blank line or counting line."""
    lines = context.splitlines()
    start = end = lines.index(title) + 1
    while end < len(lines) and lines[end].startswith("  - "):
        end += 1
    return lines[start:end]


# -- On Read -----------------------------------------------------------------------


def test_a_read_gets_the_findings_with_the_symbol_map_and_the_lessons(env):
    env.monkeypatch.setattr(
        env.fc,
        "lessons_block",
        lambda *a, **k: (
            "Lessons from earlier sessions about this file:\n"
            "  - [list_orders] Orders are read per customer on purpose. (session 2026-11-28)"
        ),
    )
    context = env.read()
    assert env.asked() == [
        {
            "operation": "insights",
            "file": ORDERS,
            "sources": list(env.ff.DEFAULT_EXPLAINERS),
            "informational": False,
        }
    ]
    assert env.server.bodies(RECALL)[0]["datasets"] == [env.state["dataset"]]
    assert context.splitlines()[0] == "## Cognee: about orders.py"
    assert "  functions: legacy_total:35" in context
    assert "  - [list_orders] Orders are read per customer on purpose." in context
    assert _section(context, FILE_TITLE) == ALL
    # The symbol map, the lessons, then the findings, then the pointer.
    parts = ("Symbols in", "Lessons from", FILE_TITLE, "(For more")
    order = [context.index(text) for text in parts]
    assert order == sorted(order)
    injected = env.events("file_context_injected")[-1]
    assert (injected["findings"], injected["findings_cut"], injected["findings_found"]) == (8, 0, 8)


def test_confidence_is_shown_below_one_and_said_to_be_fallible(env):
    context = env.read()
    assert CYCLE in context and "confidence" not in CYCLE
    assert "legacy_total:35 (confidence 0.8, may be wrong)" in context
    assert "OrderService.matrix:20 (confidence 0.5, may be wrong)" in context


def test_findings_of_a_go_file_and_of_a_file_cited_through_its_module(env):
    store = env.ff.parse(REAL["store"], "store/store.go")
    assert [finding["line"] for finding in store["findings"]] == [
        "  - [dead-code] Dead code candidate: function unusedHelper:22 "
        "(confidence 0.8, may be wrong)",
        "  - [query-loops] OrderStore.Totals:9 issues database/sql.DB.QueryRow once per iteration "
        "(confidence 0.8, may be wrong)",
        "  - [dead-code] Dead code candidate: struct OrderStore:5 (confidence 0.6, may be wrong)",
    ]
    assert [finding["spans"] for finding in store["findings"]] == [[[22, 24]], [[9, 20]], [[5, 7]]]
    cart = env.ff.parse(REAL["cart"], "shop/models/cart.py")
    assert [finding["line"] for finding in cart["findings"]] == [CYCLE]
    assert cart["findings"][0]["spans"] == [] and cart["more"] == 0


def test_a_file_is_given_its_findings_once(env):
    assert FILE_TITLE in env.read()
    assert env.read() == ""
    assert len(env.asked()) == 1
    # Another session has its own context.
    assert FILE_TITLE in env.read(session="host-session-2")
    assert len(env.asked()) == 2


def test_a_file_without_findings_gets_its_symbol_map_and_no_section(env):
    env.server.on(
        "POST",
        RECALL,
        (200, code_rows({"operation": "insights", "insights": [], "total": 0, "file": ORDERS})),
    )
    context = env.read()
    assert "Symbols in" in context and "Findings" not in context
    assert env.events() == []


# -- The explainer set ---------------------------------------------------------------


def test_the_default_set_leaves_repository_wide_explainers_out(env):
    assert env.ff.explainers() == list(env.ff.DEFAULT_EXPLAINERS)
    for name in ("query-loops", "performance", "dead-code", "god-class", "cycles", "constraints"):
        assert name in env.ff.DEFAULT_EXPLAINERS
    for name in ("package-metrics", "exported-surface", "coverage", "import-closure", "domain"):
        assert name not in env.ff.DEFAULT_EXPLAINERS


def test_the_setting_names_the_explainers_or_turns_the_section_off(env):
    env.monkeypatch.setenv("COGNEE_FILE_FINDINGS", " dead-code, Cycles ,")
    env.read()
    assert env.asked()[0]["sources"] == ["dead-code", "cycles"]

    env.monkeypatch.setenv("COGNEE_FILE_FINDINGS", "off")
    context = env.read(session="host-session-2")
    assert "Symbols in" in context and "Findings" not in context
    assert env.edit(session="host-session-2") == ""
    assert len(env.asked()) == 1
    assert env.events() == []


# -- Before an Edit --------------------------------------------------------------------


def test_an_edit_gets_the_findings_about_the_code_it_changes_first(env):
    context = env.edit(IN_LIST_ORDERS)
    assert len(env.asked()) == 1 and env.server.bodies(ANALYZE) == []
    assert context.splitlines()[0] == "## Cognee: findings for orders.py"
    assert _section(context, EDIT_TITLE) == [IN_LOOP]
    assert _section(context, OTHER_TITLE) == [line for line in ALL if line != IN_LOOP]
    assert context.index(EDIT_TITLE) < context.index(OTHER_TITLE)
    assert "permissionDecision" not in json.dumps(env.eg._output(context))
    injected = env.events("edit_guidance_injected")[-1]
    assert (injected["findings"], injected["findings_edited"], injected["rules"]) == (8, 1, 0)


def test_an_edit_after_a_read_asks_nothing_and_repeats_only_the_edited_code(env):
    env.read()
    context = env.edit(IN_LEGACY_TOTAL)
    assert len(env.asked()) == 1
    assert context.splitlines() == [
        "## Cognee: findings for orders.py",
        "",
        EDIT_TITLE,
        DEAD_LEGACY,
        "… 7 other finding(s) about this file were shown earlier in this session",
    ]
    # The same code again: nothing new to say.
    assert env.edit(IN_LEGACY_TOTAL) == ""
    # Other code of the file: its findings once more, before the edit.
    assert _section(env.edit(IN_LIST_ORDERS), EDIT_TITLE) == [IN_LOOP]
    assert env.edit(IN_LIST_ORDERS) == ""
    assert len(env.asked()) == 1


def test_a_multi_edit_covers_every_piece_and_a_write_lists_the_file(env):
    context = env.edit([IN_LIST_ORDERS, IN_LEGACY_TOTAL], tool="MultiEdit")
    assert _section(context, EDIT_TITLE) == [DEAD_LEGACY, IN_LOOP]

    written = env.edit(tool="Write", session="host-session-2")
    assert EDIT_TITLE not in written
    assert _section(written, FILE_TITLE) == ALL


def test_text_the_file_does_not_hold_lists_the_file_as_on_read(env):
    assert _section(env.edit("not in the file\n"), FILE_TITLE) == ALL


def test_findings_come_under_the_rules_that_govern_the_file(env):
    rules = env.repo / "enola" / "constraints"
    rules.mkdir(parents=True)
    (rules / "layers.yaml").write_text("rules: []\n", encoding="utf-8")
    rule = {
        "rule": "services-below-api",
        "statement": "services must not reach api via imports",
        "because": "the API is the top layer",
        "mode": "ratchet",
    }
    plan = {
        "repo": "proj",
        "snapshot": {},
        "constraints_declared": True,
        "targets": [{"target": ORDERS, "components": [{"component": "services", "rules": [rule]}]}],
    }
    env.server.on("POST", ANALYZE, (200, {"analysis": "plan", "exit_code": 0, "output": plan}))
    context = env.edit(IN_LIST_ORDERS)
    lines = context.splitlines()
    assert lines[0] == "## Cognee: rules and findings for orders.py"
    assert "  - services-below-api (ratchet): services must not reach api via imports." in lines[3]
    assert lines.index(lines[3]) < lines.index(EDIT_TITLE) < lines.index(OTHER_TITLE)
    assert len(env.server.bodies(ANALYZE)) == 1 and len(env.asked()) == 1


def test_a_finding_about_a_broken_rule_ranks_with_the_rules(env):
    breach = {
        "id": "breach-1",
        "kind": "insight",
        "name": "Rule services-below-api broken by shop/services/orders.OrderService.checkout",
        "properties": {"source": "constraints", "confidence": 1},
        "evidence": [
            {
                "kind": "symbol",
                "name": "shop/services/orders.OrderService.checkout",
                "file": ORDERS,
                "line": 28,
                "end_line": 32,
            }
        ],
    }
    raw = {**REAL["orders"], "insights": REAL["orders"]["insights"] + [breach], "total": 9}
    env.server.on("POST", RECALL, (200, code_rows(raw)))
    # A limit that cannot hold every finding: the general ones are cut first.
    env.monkeypatch.setenv("COGNEE_INJECT_MAX_CHARS", "1024")
    context = env.read()
    assert _section(context, env.ff.RULES_TITLE) == [
        "  - [constraints] Rule services-below-api broken by OrderService.checkout:28"
    ]
    assert "… " in context and "more finding(s) not shown (injection limit)" in context


# -- The injection limit ---------------------------------------------------------------


def test_findings_cut_by_the_injection_limit_are_counted_and_shown_before_an_edit(env):
    env.monkeypatch.setenv("COGNEE_INJECT_MAX_CHARS", "1024")
    env.monkeypatch.setattr(env.fc, "recall_via_http", lambda query, **kw: [])
    context = env.read()
    shown = _section(context, FILE_TITLE)
    assert 0 < len(shown) < len(ALL) and shown == ALL[: len(shown)]
    cut = len(ALL) - len(shown)
    assert context.splitlines()[-1] == "… %d more finding(s) not shown (injection limit)" % cut
    assert len(json.dumps(env.fc._output(context))) <= 1024
    assert env.events("file_context_injected")[-1]["findings_cut"] == cut

    # What the limit cut was not shown: the next edit of the file lists it.
    env.monkeypatch.setenv("COGNEE_INJECT_MAX_CHARS", "9000")
    before_edit = env.edit("not in the file\n")
    assert _section(before_edit, FILE_TITLE) == ALL[len(shown) :]
    assert before_edit.splitlines()[-1] == (
        "… %d other finding(s) about this file were shown earlier in this session" % len(shown)
    )


def test_findings_past_the_servers_page_are_counted(env):
    raw = {**REAL["orders"], "total": 60, "has_more": True}
    env.server.on("POST", RECALL, (200, code_rows(raw)))
    assert env.read().splitlines()[-1] == (
        "… 52 more finding(s) about this file not shown (first 8 fetched)"
    )


# -- When the section cannot be had ------------------------------------------------------


def test_no_time_left_drops_the_section_and_keeps_the_symbol_map(env):
    env.monkeypatch.setenv("COGNEE_FILE_CONTEXT_BUDGET", "0.5")
    facts = _symbol_facts()

    def slow_recall(query, **kw):
        time.sleep(0.3)
        return [{"source": "code", "raw": {"operation": "query_facts", "facts": facts}}]

    env.monkeypatch.setattr(env.fc, "recall_via_http", slow_recall)
    context = env.read()
    assert "Symbols in" in context and "Findings" not in context
    assert env.asked() == []
    assert env.events() == [{"reason": "no_time"}]


def test_a_slow_findings_request_costs_the_budget_and_no_more(env):
    env.monkeypatch.setenv("COGNEE_EDIT_GUIDANCE_BUDGET", "0.4")

    def slow(body):
        time.sleep(1.5)
        return _answer(body)

    env.server.on("POST", RECALL, slow)
    started = time.monotonic()
    assert env.edit() == ""
    assert time.monotonic() - started < 1.0
    assert env.events() == [{"reason": "request_failed", "code": "timeout"}]
    # Nothing was kept: the next edit asks again.
    env.server.on("POST", RECALL, _answer)
    env.monkeypatch.setenv("COGNEE_EDIT_GUIDANCE_BUDGET", "5")
    assert EDIT_TITLE in env.edit()


def test_an_older_server_shows_no_findings_and_is_asked_once(env):
    # A server without the file filter ignores it: every finding, and no "file".
    assert "file" not in REAL["older_server"] and REAL["older_server"]["total"] > 8
    env.server.on("POST", RECALL, (200, code_rows(REAL["older_server"])))
    context = env.read()
    assert "Symbols in" in context and "Findings" not in context
    assert env.events() == [{"reason": "older_server"}]
    # Remembered for the server: no request for the next file, nor before an edit.
    env.read("shop/models/cart.py")
    assert env.edit() == ""
    assert len(env.asked()) == 1
    assert env.events()[-1] == {"reason": "older_server"}
    assert env.ff._code_analysis.operation_known(env.server.rt, "insights")


def test_a_server_without_the_insights_operation_is_asked_once(env):
    env.server.on(
        "POST",
        RECALL,
        (422, {"detail": "Unsupported CODE operation", "code": "unknown_operation"}),
    )
    assert "Findings" not in env.read()
    assert env.edit() == ""
    assert len(env.asked()) == 1
    assert [event["reason"] for event in env.events()] == ["request_failed", "older_server"]


def test_a_server_error_is_silent_and_the_next_edit_asks_again(env):
    env.server.on("POST", RECALL, (500, {"detail": "boom"}))
    context = env.read()
    assert "Symbols in" in context and "Findings" not in context
    assert env.events() == [{"reason": "request_failed", "code": "http_500"}]
    assert env.edit() == ""
    env.server.on("POST", RECALL, _answer)
    assert EDIT_TITLE in env.edit()
    assert len(env.asked()) == 3


def test_a_server_known_to_be_down_is_not_asked(env):
    env.monkeypatch.setattr(env.eg, "read_connection_state", lambda: {"state": "unreachable"})
    assert env.edit() == ""
    assert env.server.calls == []


# -- Staleness ---------------------------------------------------------------------------


def test_a_file_changed_since_the_index_is_said_so_once(env):
    code_graph = env.ff._code_analysis._code_graph
    code_graph.save_repo_state({**env.state, "last_index_at": time.time() - 3600})
    os.utime(env.path, None)
    note = env.ff.STALE_NOTE
    # On Read the symbol map carries the note, and the findings do not repeat it.
    assert env.read().count(note) == 1
    # Before an edit there is no symbol map: the findings carry it.
    before_edit = env.edit(session="host-session-2")
    assert before_edit.count(note) == 1
    assert before_edit.splitlines()[2:4] == [EDIT_TITLE, note]


def test_a_re_index_reads_the_findings_again(env):
    code_graph = env.ff._code_analysis._code_graph
    env.read()
    code_graph.save_repo_state({**env.state, "last_index_at": time.time() + 60})
    assert EDIT_TITLE in env.edit(IN_LEGACY_TOTAL)
    assert len(env.asked()) == 2
