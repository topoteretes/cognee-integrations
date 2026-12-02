"""Code-graph diagrams in a form the session's surface can show (SDK-1885).

The server draws a CODE search as Mermaid. A terminal prints that as source, so
the plugin hands the agent a ``diagram_view``: the Mermaid block where the
surface draws it, a text map where it does not, and a saved Markdown file
either way. These tests pin:

  * which surface gets which form, and that the setting overrides the guess;
  * the text map says what the Mermaid says (same nodes, same links);
  * a search asks for a diagram only where one can be drawn, and a server that
    refuses the request still answers the search;
  * a repository's architecture is shown once, without being asked: with the
    index result when the graph is ready, else with the first prompt after;
  * a prompt naming a symbol carries that symbol's neighbours, bounded.
"""

from __future__ import annotations

import json

import pytest

SERVER = "https://tenant-a.cognee.example"

#: What the server's renderer writes: one node or edge per line, shapes by kind.
MERMAID = """---
title: "architecture"
---
flowchart LR
    n0[["api"]]
    n1[["services"]]
    n2[["storage"]]
    n3>"POST /orders"]
    n4[("orders_db")]
    n5[/"stripe"/]
    n6(["a #lt;b#gt; #38; #quot;c#quot;"])
    n0 -- "imports x14" --> n1
    n0 -- "imports x3" --> n2
    n1 -- "imports x9" --> n2
    n3 -- "handled_by" --> n0
    n2 --> n4
    n1 --> n5
    classDef highlight stroke:#d64545,stroke-width:3px
    class n0 highlight
"""


def _raw(source: str = MERMAID, operation: str = "architecture") -> dict:
    return {"operation": operation, "diagram": {"format": "mermaid", "source": source}}


def _answer(source: str = MERMAID, operation: str = "architecture") -> list:
    return [{"source": "code", "raw": _raw(source, operation)}]


def _big(count: int) -> str:
    lines = ["flowchart LR"] + [f'    n{i}(["sym_{i}"])' for i in range(count)]
    lines += [f'    n0 -- "calls" --> n{i}' for i in range(1, count)]
    return "\n".join(lines) + "\n"


@pytest.fixture
def diagram(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip("only the Claude Code plugin shows code-graph diagrams")
    return isolated_modules(suite, "_code_diagram")


@pytest.fixture
def indexed(diagram, tmp_path):
    """A checkout recorded as indexed on ``SERVER``; returns ``(repo, state)``."""
    cg = diagram._code_graph
    repo = (tmp_path / "shop").resolve()
    (repo / "src").mkdir(parents=True)
    state = {
        "spec": "https://github.com/acme/shop",
        "spec_kind": "url",
        "repo_root": str(repo),
        "server": cg.server_identity(SERVER),
        "dataset": "codebase-shop-1234",
        "fingerprint": "seed",
    }
    cg.save_repo_state(state)
    return repo, state


# -- Which form a surface gets ------------------------------------------------------


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}, "mermaid"),
        ({"CLAUDE_CODE_ENTRYPOINT": "cli"}, "text"),
        ({"CLAUDE_CODE_ENTRYPOINT": "claude-vscode"}, "text"),
        ({}, "text"),
        ({"CLAUDE_CODE_ENTRYPOINT": "cli", "COGNEE_DIAGRAM_FORMAT": "mermaid"}, "mermaid"),
        ({"CLAUDE_CODE_ENTRYPOINT": "claude-desktop", "COGNEE_DIAGRAM_FORMAT": "text"}, "text"),
        ({"CLAUDE_CODE_ENTRYPOINT": "claude-desktop", "COGNEE_DIAGRAM_FORMAT": "svg"}, "mermaid"),
    ],
)
def test_only_a_surface_seen_to_draw_mermaid_gets_it(diagram, environ, expected):
    assert diagram.chat_format(environ) == expected


def test_the_runs_nobody_reads_are_the_ones_the_index_question_skips(diagram, suite, hook_module):
    start = hook_module(suite, "session-start.py")
    assert diagram.HEADLESS_ENTRYPOINTS == start._HEADLESS_ENTRYPOINTS


# -- The text map ---------------------------------------------------------------------


def test_the_text_map_has_every_node_and_link_of_the_diagram(diagram):
    graph = diagram.parse_mermaid(MERMAID)
    assert graph["title"] == "architecture"
    assert [n["kind"] for n in graph["nodes"].values()] == [
        "module",
        "module",
        "module",
        "route",
        "storage",
        "service",
        "symbol",
    ]
    assert len(graph["edges"]) == 6

    text = diagram.text_map(MERMAID)
    assert text.splitlines()[0].startswith("architecture (7 node(s), 6 link(s)")
    assert "* api [module]" in text
    assert "  imports x14 -> services" in text
    assert "  imports x3 -> storage" in text
    assert "  handled_by -> api" in text
    assert "  -> orders_db [storage]" in text
    assert "  -> stripe [service]" in text
    # A node nothing links to is still named, with its label as the code has it.
    assert 'Not linked: a <b> & "c"' in text


def test_a_long_map_is_cut_and_says_so(diagram):
    source = "flowchart LR\n" + "".join(
        f'    n{i}(["s{i}"])\n    n{i} --> n{i + 1}\n' for i in range(0, 60, 2)
    )
    source += "".join(f'    n{i}(["s{i}"])\n' for i in range(1, 61, 2))
    text = diagram.text_map(source, max_lines=10)
    assert text.splitlines()[-1] == "... 50 more line(s) in the file"
    assert diagram.text_map("flowchart LR\n") == ""


# -- The view a result carries --------------------------------------------------------


def test_a_terminal_gets_the_map_and_the_file_holds_the_mermaid(diagram):
    shown = diagram.view(_raw(), "shop-architecture", "Architecture of shop", environ={})
    assert shown["format"] == "text"
    assert (shown["nodes"], shown["edges"]) == (7, 6)
    assert shown["show"] == diagram.text_map(MERMAID)
    assert "flowchart" not in shown["show"]
    assert "ASCII boxes" in shown["how"] and "small" in shown["how"]
    saved = open(shown["file"], encoding="utf-8").read()
    assert shown["file"].endswith("/diagrams/shop-architecture.md")
    assert "```mermaid\n---\ntitle:" in saved and "## As text" in saved


def test_the_desktop_app_gets_the_mermaid_block(diagram):
    shown = diagram.view(
        _raw(), "shop-architecture", "x", environ={"CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}
    )
    assert shown["format"] == "mermaid"
    assert shown["show"].startswith("```mermaid\n") and shown["show"].endswith("\n```")
    assert "draws Mermaid" in shown["how"]


def test_a_large_graph_is_not_redrawn_as_boxes(diagram):
    shown = diagram.view(_raw(_big(30)), "big", "x", environ={})
    assert "Do not redraw it as ASCII boxes" in shown["how"]


def test_a_diagram_too_long_for_a_prompt_goes_in_as_the_map(diagram):
    desktop = {"CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}
    shown = diagram.view(_raw(_big(30)), "big", "x", environ=desktop, inline_max_chars=200)
    assert shown["format"] == "text"
    assert "too large to put in the reply" in shown["how"]


@pytest.mark.parametrize(
    "raw",
    [{}, {"diagram": None}, {"diagram": {"source": ""}}, {"diagram": {"source": "flowchart LR\n"}}],
)
def test_a_result_with_nothing_drawn_has_no_view(diagram, raw):
    assert diagram.view(raw, "n", "h", environ={}) is None


def test_a_fence_in_a_label_cannot_close_the_block(diagram):
    source = 'flowchart LR\n    n0(["a ``` b"])\n'
    block = diagram.mermaid_block(source)
    assert block.startswith("````mermaid\n") and block.endswith("\n````")


# -- Searches ask for a diagram where one can be drawn -------------------------------


@pytest.mark.parametrize(
    ("query", "added"),
    [
        ('{"operation": "impact_analysis", "targets": ["pay"]}', True),
        ('{"operation": "explore", "name": "Pay"}', True),
        ('{"operation": "architecture"}', True),
        ('{"operation": "query_facts", "kind": "route"}', False),
        ('{"operation": "delta"}', False),
        ('{"operation": "explore", "name": "Pay", "diagram": "dot"}', False),
        ("", False),
        ("not json", False),
    ],
)
def test_only_a_graph_answer_is_asked_to_be_drawn(diagram, query, added):
    asked, changed = diagram.ask_for_diagram(query)
    assert changed is added
    if added:
        assert json.loads(asked) == {**json.loads(query), "diagram": "mermaid"}
    else:
        assert asked == query


def test_a_search_result_carries_its_view(diagram):
    results = _answer(operation="impact_analysis")
    results[0]["raw"]["targets"] = [{"id": "1", "name": "process_payment"}]
    results.append({"source": "code", "raw": {"operation": "delta"}})
    out = diagram.attach_views(results, "codebase-shop-1234", environ={})
    assert out[0]["diagram_view"]["file"].endswith(
        "/diagrams/codebase-shop-1234-impact_analysis-process_payment.md"
    )
    assert "diagram_view" not in out[1]
    error = {"error": "nope", "status": 400}
    assert diagram.attach_views(error, "d") is error


@pytest.fixture
def search(suite, hook_module, diagram, monkeypatch):
    """``cognee_search.py`` with the request captured; returns ``(module, calls)``."""
    module = hook_module(suite, "cognee_search.py")
    monkeypatch.setattr(
        module,
        "_runtime",
        lambda: {
            "session_id": "s",
            "dataset": "agent_sessions",
            "dataset_ids": "",
            "recall_auto": "",
            "service_url": SERVER,
            "api_key": "k",
        },
    )
    monkeypatch.setattr(module, "_code_dataset", lambda cwd, url: "codebase-shop-1234")
    calls: list = []
    return module, calls


def test_a_graph_search_is_sent_with_the_diagram_and_prints_its_view(search, monkeypatch, capsys):
    module, calls = search

    def recall(rt, query, scope, top_k, dataset, code_query):
        calls.append(json.loads(code_query))
        return json.dumps(_answer(operation="explore"))

    monkeypatch.setattr(module, "_recall", recall)
    query = '{"operation": "explore", "name": "Pay"}'
    assert module.main(["Pay", "--code", "--code-query", query]) == 0
    assert calls == [{"operation": "explore", "name": "Pay", "diagram": "mermaid"}]
    printed = json.loads(capsys.readouterr().out)
    assert printed[0]["diagram_view"]["format"] == "text"


def test_a_server_that_refuses_the_diagram_still_answers_the_search(search, monkeypatch, capsys):
    module, calls = search
    plain = [{"source": "code", "raw": {"operation": "explore", "nodes": []}}]

    def recall(rt, query, scope, top_k, dataset, code_query):
        calls.append(json.loads(code_query))
        if "diagram" in calls[-1]:
            return json.dumps({"error": "unknown field diagram", "status": 422})
        return json.dumps(plain)

    monkeypatch.setattr(module, "_recall", recall)
    query = '{"operation": "explore", "name": "Pay"}'
    assert module.main(["Pay", "--code", "--code-query", query]) == 0
    assert [("diagram" in c) for c in calls] == [True, False]
    assert json.loads(capsys.readouterr().out) == plain


def test_a_listing_is_sent_as_it_came(search, monkeypatch, capsys):
    module, calls = search

    def recall(rt, query, scope, top_k, dataset, code_query):
        calls.append(json.loads(code_query))
        return json.dumps({"error": "bad kind", "status": 400})

    monkeypatch.setattr(module, "_recall", recall)
    query = '{"operation": "query_facts", "kind": "route"}'
    assert module.main(["routes", "--code", "--code-query", query]) == 0
    # One request: an error on a query nobody changed is the answer, not a reason to retry.
    assert calls == [{"operation": "query_facts", "kind": "route"}]
    assert json.loads(capsys.readouterr().out)["error"] == "bad kind"


# -- The architecture, once per repository -------------------------------------------


def test_a_repository_is_shown_its_architecture_once(diagram, indexed):
    repo, state = indexed
    asked: list = []

    def fetch(dataset, code_query):
        asked.append((dataset, code_query))
        return _answer()

    first = diagram.prompt_block("fix the bug", str(repo / "src"), SERVER, fetch, environ={})
    assert "has not been shown to the user yet" in first
    assert "* api [module]" in first and "/diagrams/codebase-shop-1234-architecture.md" in first
    assert asked == [("codebase-shop-1234", {"operation": "architecture", "diagram": "mermaid"})]
    # A second prompt, and a later session, ask nothing and show nothing.
    assert diagram.prompt_block("and the tests", str(repo), SERVER, fetch, environ={}) == ""
    assert len(asked) == 1


def test_an_index_still_running_is_asked_again_later_then_given_up_on(diagram, indexed):
    _repo, state = indexed
    empty = lambda dataset, code_query: _answer("flowchart LR\n")  # noqa: E731
    step = diagram.FIRST_LOOK_RETRY_SECONDS
    assert diagram.first_look_block(state, empty, environ={}, now=1000.0) == ""
    # Not on every prompt: the next attempt waits.
    assert not diagram.first_look_owed(state["server"], state["dataset"], now=1000.0 + step - 1)
    ready = lambda dataset, code_query: _answer()  # noqa: E731
    assert diagram.first_look_block(state, ready, environ={}, now=1000.0 + step)
    assert not diagram.first_look_owed(state["server"], state["dataset"], now=1e12)


def test_a_graph_that_stays_empty_stops_being_asked(diagram, indexed):
    _repo, state = indexed
    empty = lambda dataset, code_query: []  # noqa: E731
    now = 1000.0
    for _ in range(diagram.FIRST_LOOK_MAX_ATTEMPTS):
        assert diagram.first_look_owed(state["server"], state["dataset"], now=now)
        assert diagram.first_look_block(state, empty, environ={}, now=now) == ""
        now += diagram.FIRST_LOOK_RETRY_SECONDS
    assert not diagram.first_look_owed(state["server"], state["dataset"], now=now * 10)


@pytest.mark.parametrize("entrypoint", ["sdk-cli", "sdk-py", "claude-code-github-action"])
def test_a_run_nobody_reads_is_shown_nothing_and_keeps_its_turn(diagram, indexed, entrypoint):
    repo, state = indexed
    fetch = lambda dataset, code_query: pytest.fail("no request for a headless run")  # noqa: E731
    environ = {"CLAUDE_CODE_ENTRYPOINT": entrypoint}
    assert diagram.prompt_block("x", str(repo), SERVER, fetch, environ=environ) == ""
    assert diagram.first_look_owed(state["server"], state["dataset"])


def test_a_checkout_with_no_graph_on_this_server_costs_no_request(diagram, indexed, tmp_path):
    repo, _state = indexed
    fetch = lambda dataset, code_query: pytest.fail("nothing to ask about")  # noqa: E731
    other = "https://tenant-b.cognee.example"
    assert diagram.prompt_block("process_payment", str(repo), other, fetch, environ={}) == ""
    assert diagram.prompt_block("process_payment", str(tmp_path), SERVER, fetch, environ={}) == ""


def test_a_failing_request_costs_the_diagram_only(diagram, indexed):
    repo, _state = indexed

    def boom(dataset, code_query):
        raise OSError("timed out")

    assert diagram.prompt_block("process_payment", str(repo), SERVER, boom, environ={}) == ""


def test_an_index_that_built_the_graph_returns_the_diagram_with_its_result(
    diagram, monkeypatch, tmp_path
):
    cg = diagram._code_graph
    import _recall_http

    sent: list = []

    def do_recall(service_url, api_key, query, session_id, scope, top_k, dataset, **kwargs):
        sent.append((dataset, kwargs["code_query"]))
        return _answer()

    monkeypatch.setattr(_recall_http, "do_recall", do_recall)
    result = {"dataset": "codebase-shop-1234", "queryable": True}
    out = cg._with_first_diagram({**result}, SERVER, "k", str(tmp_path / "shop"))
    assert out["diagram_view"]["file"].endswith("/diagrams/codebase-shop-1234-architecture.md")
    assert sent == [("codebase-shop-1234", {"operation": "architecture", "diagram": "mermaid"})]
    # Shown with the index result, so the prompt hook does not show it again.
    assert not diagram.first_look_owed(cg.server_identity(SERVER), "codebase-shop-1234")
    again = cg._with_first_diagram({**result}, SERVER, "k", str(tmp_path / "shop"))
    assert "diagram_view" not in again and len(sent) == 1


# -- A symbol's neighbours, with the prompt that names it ---------------------------


@pytest.fixture
def seen(diagram, indexed):
    """The indexed checkout with its architecture already shown."""
    repo, state = indexed
    diagram.mark_first_look_shown(state["server"], state["dataset"])
    return repo


def test_a_prompt_naming_a_symbol_carries_its_neighbours(diagram, seen):
    asked: list = []

    def fetch(dataset, code_query):
        asked.append((dataset, code_query))
        return _answer(operation="explore")

    block = diagram.prompt_block(
        "what calls process_payment?", str(seen), SERVER, fetch, environ={}
    )
    assert asked == [
        (
            "codebase-shop-1234",
            {
                "operation": "explore",
                "name": "process_payment",
                "max_depth": 1,
                "diagram": "mermaid",
            },
        )
    ]
    assert 'a diagram of "process_payment"' in block
    assert "only if your answer is about how this code is connected" in block
    assert "* api [module]" in block


def test_an_ordinary_prompt_asks_for_no_diagram(diagram, seen):
    fetch = lambda dataset, code_query: pytest.fail("no symbol, no request")  # noqa: E731
    assert diagram.prompt_block("thanks, that works", str(seen), SERVER, fetch, environ={}) == ""


def test_a_symbol_with_many_neighbours_names_the_file_only(diagram, seen):
    fetch = lambda dataset, code_query: _answer(_big(40), "explore")  # noqa: E731
    block = diagram.prompt_block("process_payment", str(seen), SERVER, fetch, environ={})
    assert "has 40 linked nodes, too many to show" in block
    assert "sym_3" not in block and "codebase-shop-1234-explore-process_payment.md" in block


def test_a_symbol_the_graph_cannot_resolve_draws_nothing(diagram, seen):
    fetch = lambda dataset, code_query: {"error": "ambiguous seed", "status": 400}  # noqa: E731
    assert diagram.prompt_block("process_payment", str(seen), SERVER, fetch, environ={}) == ""


# -- The prompt hook ------------------------------------------------------------------


@pytest.fixture
def lookup(suite, hook_module, diagram):
    return hook_module(suite, "session-context-lookup.py")


def test_the_diagram_goes_after_the_recalled_context(lookup):
    recalled = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": "Cognee memory: recall 1 memory",
            "systemMessage": "Cognee memory: recall 1 memory",
        }
    }
    out = lookup._with_diagram(recalled, "DIAGRAM")
    assert out["hookSpecificOutput"]["additionalContext"] == (
        "Cognee memory: recall 1 memory\n\nDIAGRAM"
    )
    assert out["hookSpecificOutput"]["systemMessage"] == "Cognee memory: recall 1 memory"


def test_a_prompt_with_no_recall_still_gets_its_diagram(lookup):
    out = lookup._with_diagram(None, "DIAGRAM")
    assert out == {
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "DIAGRAM"}
    }
    untouched = {"hookSpecificOutput": {"additionalContext": "x"}}
    assert lookup._with_diagram(untouched, "") is untouched
    assert lookup._with_diagram(None, "") is None


def test_the_hook_looks_the_diagram_up_on_the_server_recall_uses(lookup, monkeypatch):
    import _code_diagram

    seen_args: list = []
    requests: list = []

    def prompt_block(prompt, cwd, service_url, fetch, environ=None):
        seen_args.append((prompt, cwd, service_url))
        fetch("codebase-shop-1234", {"operation": "architecture", "diagram": "mermaid"})
        return "DIAGRAM"

    def recall_via_http(query, **kwargs):
        requests.append(kwargs)
        return []

    monkeypatch.setattr(_code_diagram, "prompt_block", prompt_block)
    monkeypatch.setattr(lookup, "recall_via_http", recall_via_http)
    monkeypatch.setattr(lookup, "resolve_runtime_mode", lambda: {"base_url": SERVER})
    assert lookup._start_diagram_lookup("p", "/repo")() == "DIAGRAM"
    assert seen_args == [("p", "/repo", SERVER)]
    assert requests[0]["scope"] == ["code"] and requests[0]["dataset"] == "codebase-shop-1234"
    # No session id: the code graph is not bound to the session's dataset.
    assert requests[0]["session_id"] == ""


def test_a_lookup_that_fails_costs_the_diagram_not_the_prompt(lookup, monkeypatch):
    def boom():
        raise RuntimeError("no runtime")

    monkeypatch.setattr(lookup, "resolve_runtime_mode", boom)
    assert lookup._start_diagram_lookup("p", "/repo")() == ""
