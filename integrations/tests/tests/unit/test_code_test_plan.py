"""Test plan for a change: changed symbols, the tests that reference them, the
endpoints and flows through them, and what to run first.

The server computes the plan (the ``test_plan`` CODE operation); the script
makes the graph current, sends the diff once and renders the answer. The
answer here is what cognee f2b6de507 returned, over the graph enola 0.5.4
built, for a change to a small repository (``fixtures/code_search_native.json``,
``test_plan``). The server is a fake opener.

Claude Code only.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from utils.code_analysis import (
    ANALYZE,
    RECALL,
    FakeServer,
    code_rows,
    index_by_path,
    make_repo,
)

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "code_search_native.json"
RECORDED = json.loads(FIXTURE.read_text(encoding="utf-8"))["test_plan"]


@pytest.fixture
def env(suite, hook_module, monkeypatch, tmp_path):
    if suite.name != "claude-code":
        pytest.skip("the test plan script ships with the Claude Code plugin")
    tp = hook_module(suite, "cognee-test-plan.py")
    ca = tp._code_analysis
    server = FakeServer()
    answer = SimpleNamespace(raw=copy.deepcopy(RECORDED), order=[])

    def recall(body):
        answer.order.append("test_plan")
        return 200, code_rows(answer.raw)

    server.on("POST", RECALL, recall)
    monkeypatch.setattr(ca, "_HTTPS_OPENER", SimpleNamespace(open=server))
    monkeypatch.setattr(ca, "runtime", lambda: server.rt)
    monkeypatch.setattr(
        tp._code_review, "_refresh_graph", lambda *a, **k: answer.order.append("refresh") or ""
    )
    repo = make_repo(tmp_path / "shop")
    state = index_by_path(ca._code_graph, repo)
    (repo / "pricing.py").write_text("def line_total(price, qty):\n    return 0\n", "utf-8")
    monkeypatch.chdir(repo)
    return SimpleNamespace(
        tp=tp, ca=ca, server=server, answer=answer, repo=repo, state=state, rt=server.rt
    )


def build(env, base="main"):
    return env.tp.build_plan(str(env.repo), base, env.rt)


def test_the_plan_is_one_search_with_the_diff_after_the_graph_is_made_current(env):
    plan = build(env)
    assert plan["ok"]
    # The graph's lines are those of the last index: the tree is loaded first.
    assert env.answer.order == ["refresh", "test_plan"]
    assert [path for _method, path, _body in env.server.calls] == [RECALL]
    body = env.server.bodies(RECALL)[0]
    assert body["datasets"] == [env.state["dataset"]] and body["scope"] == ["code"]
    assert set(body["code_query"]) == {"operation", "repo", "diff"}
    assert body["code_query"]["operation"] == "test_plan"
    # This checkout's repository, by the name the server gives it.
    assert body["code_query"]["repo"] == "shop"
    assert "+    return 0" in body["code_query"]["diff"]


def test_the_report_names_symbols_tests_untested_endpoints_flows_and_what_to_run_first(env, capsys):
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Cognee test plan for shop: 5 changed symbol(s) in 4 file(s), against ")
    assert out.split("\n", 1)[1] == (
        "\n"
        "Changed symbols and the tests that reference them\n"
        "- app/api.get_order (function, app/api.py:9): no test references it, 1 dependent(s)\n"
        "- app/service.price_order (function, app/service.py:12): 1 test file(s), "
        "5 dependent(s)\n"
        "    tests/test_service.py (directly)\n"
        "- app/util.normalize (function, app/util.py:1): 1 test file(s), 9 dependent(s)\n"
        "    tests/test_service.py (2 hops)\n"
        "- app/util.fresh (function, app/util.py:9): no test references it, 0 dependent(s)\n"
        # Another symbol is named web.format: no test is not "no test references it".
        "- web.format (function, web/a.ts:1): tests not determined\n"
        "\n"
        "No test references (2 of 4 determined; within 6 hops, by name)\n"
        "- app/api.get_order (app/api.py:9)\n"
        "- app/util.fresh (app/util.py:9)\n"
        "\n"
        "Endpoints that reach the change (2)\n"
        "- GET /order/{order_id} -> app/api.get_order (app/api.py:8), reaches "
        "app/api.get_order (its handler), app/util.normalize (2 hops)\n"
        "- POST /orders/{order_id}/price -> app/api.post_price (app/api.py:13), reaches "
        "app/service.price_order (directly), app/util.normalize (3 hops)\n"
        "\n"
        "Flows through the change (2)\n"
        "- POST /orders/{order_id}/price [route], enters at app/api.post_price "
        "(app/api.py:14), through app/service.price_order, app/util.normalize\n"
        "- GET /order/{order_id} [route], enters at app/api.get_order (app/api.py:9), "
        "through app/api.get_order, app/util.normalize\n"
        "\n"
        "Run first\n"
        "1. tests/test_service.py: references app/service.price_order, app/util.normalize "
        "(directly)\n"
        "Then exercise the 2 endpoint(s) and 2 flow(s) above, in the order listed.\n"
        "\n"
        "Changed files with no symbol in the code graph (2; test files, documents, "
        "configuration, deleted files): run a changed test file itself\n"
        "- NOTES.md (the graph has no symbol span for it (a document))\n"
        "- tests/test_util.py (a test file: run it itself)\n"
        "\n"
        "Not determined (1)\n"
        "- references of web.format (web/a.ts): 1 other symbol(s) of this repository are "
        "named the same; a reference enola could not tie to one of them is not in the graph, "
        "so its dependents, tests, endpoints and flows may be incomplete\n"
    )


def test_json_prints_the_servers_plan_with_the_change_it_was_asked_for(env, capsys):
    assert env.tp.main(["main", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert (plan["repo"], plan["base"], plan["max_depth"]) == ("shop", "main", 6)
    for key in (
        "symbols",
        "untested",
        "endpoints",
        "flows",
        "run_first",
        "files_without_symbols",
        "not_determined",
        "repositories",
    ):
        assert plan[key] == RECORDED[key], key
    assert plan["graph_lag"] == "" and plan["untracked_files"] == []


def test_a_same_named_symbol_with_tests_is_listed_as_possibly_incomplete(env, capsys):
    shared = env.answer.raw["symbols"][-1]
    assert shared["name_shared_by"] == 1
    shared["tests"] = [{"file": "web/a.test.ts", "depth": 2, "node_id": "t"}]
    shared["dependents"] = 2
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert (
        "- web.format (function, web/a.ts:1): 1 test file(s), 2 dependent(s) "
        "(may be incomplete, see Not determined)\n    web/a.test.ts (2 hops)\n"
    ) in out
    assert "No test references (2 of 5 determined;" in out


def test_what_the_graph_cannot_say_is_not_determined_never_none_found(env, capsys):
    raw = env.answer.raw
    raw["endpoints"], raw["flows"] = [], []
    for symbol in raw["symbols"]:
        symbol["endpoints"], symbol["flows"] = [], []
    raw["not_determined"] = [
        {
            "what": "endpoints",
            "routes": ["GET /loose"],
            "reason": "1 served route(s) have a handler the graph ties to no symbol, so "
            "whether they reach the change is unknown",
        },
        {"what": "flows", "reason": "the code graph holds no flows"},
    ]
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert "Endpoints that reach the change (0)\n- none found (see Not determined)\n" in out
    assert "Flows through the change (0)\n- none found (see Not determined)\n" in out
    assert (
        "Not determined (2)\n"
        "- endpoints: 1 served route(s) have a handler the graph ties to no symbol, so "
        "whether they reach the change is unknown\n"
        "- flows: the code graph holds no flows\n"
    ) in out
    assert "Then exercise" not in out


def test_the_client_call_sites_of_an_endpoint_are_listed(env, capsys):
    env.answer.raw["endpoints"][0]["callers"] = [
        {"name": "app.fetchOrder", "repo": "web", "file": "app/client.ts", "line": 5, "via": "x"},
        {"name": None, "repo": "web", "file": "app/other.ts", "line": 7, "via": "/order"},
    ]
    assert env.tp.main(["main"]) == 0
    assert (
        "    called from app/client.ts:5 (app.fetchOrder)\n    called from app/other.ts:7\n"
    ) in capsys.readouterr().out


def test_a_dataset_with_a_repository_of_a_longer_name_answers_for_this_one_only(env, capsys):
    """The server matches ``repo`` as a substring: ``shop`` also selects ``shop-origin``,
    whose symbols, endpoints, flows and test files then come back beside this repository's."""
    raw = env.answer.raw
    theirs = json.loads(
        json.dumps({key: RECORDED[key] for key in ("symbols", "untested", "endpoints", "flows")})
        .replace('"shop"', '"shop-origin"')
        .replace("-", "f")  # other node ids: the repository's own nodes
        .replace('"shopforigin"', '"shop-origin"')
    )
    # A test file only the other repository's copy references.
    theirs["symbols"][0]["tests"] = [{"file": "tests/test_api.py", "depth": 1, "node_id": "t"}]
    for key, entries in theirs.items():
        raw[key] = [*raw[key], *entries]
    raw["repositories"].append({"repo": "shop-origin", "graph_snapshot_id": "sha256:other"})
    raw["not_determined"].append(dict(raw["not_determined"][0], repo="shop-origin"))
    # As the server merges them: every test file once, for the symbols of both.
    raw["run_first"] = [
        dict(RECORDED["run_first"][0], symbols=RECORDED["run_first"][0]["symbols"] * 2),
        {"file": "tests/test_api.py", "depth": 1, "symbols": ["app/api.get_order"]},
    ]
    assert len(raw["symbols"]) == 10 and len(raw["flows"]) == 4

    assert env.tp.main(["main", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    for key in ("symbols", "untested", "endpoints", "flows", "run_first", "not_determined"):
        assert plan[key] == RECORDED[key], key
    assert plan["repositories"] == [{"repo": "shop", "graph_snapshot_id": None}]


def test_a_graph_that_could_not_be_made_current_is_said(env, capsys, monkeypatch):
    monkeypatch.setattr(env.tp._code_review, "_refresh_graph", lambda *a, **k: "unreachable")
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert "Not determined (2)\n" in out
    assert (
        "- code graph refresh: unreachable; symbols are read from the graph as last indexed\n"
    ) in out


def test_the_refresh_is_the_reviews_reindex_of_a_changed_tree(env, monkeypatch):
    """The helper the review uses: ``_code_graph.reingest_if_changed``, waited for."""
    monkeypatch.undo()
    calls = []

    def reingest(root, service_url, api_key, **kwargs):
        calls.append((root, kwargs["run_in_background"]))
        return {"changed": True, "submitted": True}

    env.tp._code_graph.reingest_if_changed = reingest
    env.ca._HTTPS_OPENER = SimpleNamespace(open=env.server)
    try:
        plan = build(env)
    finally:
        del env.tp._code_graph.reingest_if_changed
    assert plan["ok"] and plan["graph_lag"] == ""
    assert calls == [(env.state["repo_root"], False)]


def test_no_change_says_so_and_asks_nothing(env, capsys):
    (env.repo / "pricing.py").write_text(
        "def line_total(price, qty):\n    return price * qty\n\n\n"
        "def total(lines):\n    return sum(line_total(p, q) for p, q in lines)\n",
        encoding="utf-8",
    )
    (env.repo / "new_module.py").write_text("x = 1\n", encoding="utf-8")
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Cognee test plan for shop: no change against merge-base ")
    assert "1 untracked file(s) are not in the diff and not in this plan" in out
    assert "new_module.py" in out
    assert env.server.calls == [] and env.answer.order == []


def test_the_snapshot_enola_writes_into_the_repository_is_not_part_of_the_change(env, capsys):
    # Untracked in one directory, committed and then rewritten in the other.
    for directory in (".enola", ".enola-1234"):
        (env.repo / directory).mkdir()
        (env.repo / directory / "facts.jsonl").write_text("{}\n", encoding="utf-8")
    git = ["git", "-C", str(env.repo)]
    subprocess.run([*git, "add", ".enola-1234"], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "-m", "snapshot"], check=True, capture_output=True)
    (env.repo / ".enola-1234" / "facts.jsonl").write_text('{"a": 1}\n', encoding="utf-8")
    plan = build(env, base="main~1")
    assert plan["untracked_files"] == []
    diff = env.server.bodies(RECALL)[0]["code_query"]["diff"]
    assert ".enola" not in diff and "pricing.py" in diff


def test_a_change_outside_the_graph_says_so(env, capsys):
    env.answer.raw = {
        "operation": "test_plan",
        "max_depth": 6,
        "repositories": [],
        "symbols": [],
        "untested": [],
        "endpoints": [],
        "flows": [],
        "run_first": [],
        "files_without_symbols": [{"file": "pricing.py", "reason": "not_in_graph"}],
        "not_determined": [],
    }
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert "Cognee test plan for shop: the change touches no symbol in the code graph." in out
    assert "- pricing.py (not in the code graph)" in out


def test_no_base_asks_for_one(env, capsys):
    assert env.tp.main([]) == 2
    out = capsys.readouterr().out
    assert out.startswith("Cognee test plan: name the base ref to compare against")
    assert env.tp.main(["no-such-ref"]) == 2
    assert "git finds no merge-base of no-such-ref and HEAD" in capsys.readouterr().out
    assert env.server.calls == []


def test_a_server_without_the_operation_says_it_needs_a_newer_one(env, capsys):
    env.server.on(
        "POST", RECALL, (422, {"detail": "Unsupported CODE operation", "code": "unknown_operation"})
    )
    assert env.tp.main(["main"]) == 2
    out = capsys.readouterr().out.strip()
    assert out == (
        "Cognee test plan needs a newer Cognee server: this one has no test_plan CODE "
        "operation. Connected to http://127.0.0.1:1."
    )
    # One search and no chain of analyses in its place.
    assert [path for _method, path, _body in env.server.calls] == [RECALL]
    assert env.server.bodies(ANALYZE) == []


def test_a_repository_that_is_not_indexed_or_a_cloud_server_answers_one_line(env, capsys):
    env.ca._code_graph._state_path(os.path.realpath(str(env.repo))).unlink()
    assert env.tp.main(["main"]) == 2
    out = capsys.readouterr().out.strip()
    assert "this checkout is not indexed by path" in out and out.count("\n") == 0

    env.rt["service_url"] = "https://tenant.cloud.cognee.ai"
    assert env.tp.main(["main"]) == 2
    out = capsys.readouterr().out.strip()
    assert "Connected to https://tenant.cloud.cognee.ai (a remote server)." in out
    assert env.server.calls == []


def test_an_unreachable_server_fails_the_plan(env, capsys):
    env.server.on("POST", RECALL, ConnectionRefusedError("refused"))
    assert env.tp.main(["main"]) == 2
    out = capsys.readouterr().out.strip()
    assert out.startswith("Cognee test plan: could not read the plan: the Cognee server at")
    assert out.count("\n") == 0


def test_bad_arguments(env, capsys):
    assert env.tp.main(["--nope"]) == 1
    assert env.tp.main(["a", "b"]) == 1
    # One search has nothing to budget: the flag went with the chain of calls.
    assert env.tp.main(["--budget", "30"]) == 1
    assert "see --help" in capsys.readouterr().err
    assert env.tp.main(["--help"]) == 0
    assert "cognee-test-plan.py [<base-ref>]" in capsys.readouterr().out


def test_the_wrapper_and_the_skill_name_the_script(suite):
    if suite.name != "claude-code":
        pytest.skip("Claude Code plugin files")
    wrapper = suite.scripts_dir / "cognee-test-plan.sh"
    assert os.access(wrapper, os.X_OK)
    assert 'exec python3 "${SELF_DIR}/cognee-test-plan.py" "$@"' in wrapper.read_text("utf-8")
    skill = suite.scripts_dir.parent / "skills" / "cognee-test-plan" / "SKILL.md"
    assert '"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-test-plan.sh"' in skill.read_text("utf-8")


# -- Areas, blind spots and the report file -----------------------------------------

#: What cognee 5162989a9 answered for a change to a small layered repository with two
#: declared rules (enola 0.5.4): ``change_diagrams`` of the fixture, the ``test_plan``
#: and ``review`` CODE operations asked for a Mermaid diagram.
DRAWN = json.loads(FIXTURE.read_text(encoding="utf-8"))["change_diagrams"]


@pytest.fixture
def drawing(env):
    """A server that groups dependents by area, reports blind spots and draws."""
    env.draws = True
    plan = DRAWN["test_plan"]

    def recall(body):
        query = body["code_query"]
        if query["operation"] == "capabilities":
            raw = {"operation": "capabilities", "operations": ["test_plan"]}
            if env.draws:
                raw["diagram_views"] = DRAWN["capabilities"]["diagram_views"]
            return 200, code_rows(raw)
        env.answer.order.append("test_plan")
        raw = copy.deepcopy(plan)
        if "diagram" not in query:
            raw.pop("diagram")
        return 200, code_rows(raw)

    env.server.on("POST", RECALL, recall)
    return env


def test_the_plan_groups_dependents_by_area_and_lists_blind_spots(drawing, capsys):
    assert drawing.tp.main(["main"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1] == (
        "The change as a whole has 9 dependent(s) (2 directly) across 3 area(s): "
        "app 7, (root) 1, tests 1."
    )
    assert out[4:7] == [
        "- app/util.clean (function, app/util.py:1): 1 test file(s), 10 dependent(s) "
        "across 3 area(s): app 8, (root) 1, tests 1",
        "    tests/test_service.py (2 hops)",
        "- app/util.reload (function, app/util.py:9): no test references it, 0 dependent(s)",
    ]
    start = out.index(
        "Blind spots (what the code graph did not see, so an empty answer is not proof):"
    )
    assert out[start - 1] == "" and out[start + 1 :] == [
        "  - shop: enola parsed 5 of 7 source file(s), 2 not (claimed by python, no facts "
        "emitted: 1; no extractor for .zig: 1)",
        "  - shop: relations to a target the graph has no fact for (a package outside the "
        "repository, or code that was not parsed): 5 imports, 1 calls",
        "  - native/fast.zig has no symbols in the graph because enola did not parse it: "
        "enola has no extractor for .zig files (1 in this repository).",
    ]
    # No report was asked for: the server is not asked what it draws, nor for a diagram.
    assert [body["code_query"]["operation"] for body in drawing.server.bodies(RECALL)] == [
        "test_plan"
    ]
    assert "diagram" not in drawing.server.bodies(RECALL)[0]["code_query"]


def test_report_writes_the_plan_and_the_change_diagram(drawing, capsys, tmp_path):
    env = drawing
    assert env.tp.main(["main", "--report"]) == 0
    out = capsys.readouterr().out.splitlines()
    path = Path(out[-1][len("Report: ") :])
    assert path == env.tp._code_report.default_path("test-plan", os.path.realpath(str(env.repo)))
    assert path.name.startswith("test-plan-shop-")
    assert os.path.realpath(str(env.repo)) not in os.path.realpath(str(path))
    queries = [body["code_query"] for body in env.server.bodies(RECALL)]
    assert [query["operation"] for query in queries] == ["capabilities", "test_plan"]
    assert queries[1]["diagram"] == "mermaid" and "view" not in queries[1]
    report = path.read_text(encoding="utf-8")
    assert report.startswith(
        "# Cognee test plan: shop against main\n\n```text\n" + "\n".join(out[:-1]) + "\n```\n"
    )
    assert report.count("```mermaid") == 1
    assert "```mermaid\n" + DRAWN["test_plan"]["diagram"]["source"] + "```\n" in report
    assert "Not drawn: 4 dependent(s) more than 1 hop(s) from the change" in report
    assert report.rstrip("\n").endswith("    gh pr comment <n> --body-file " + str(path))

    target = tmp_path / "plan.md"
    assert env.tp.main(["--report", str(target), "main", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["diagram"]["view"] == "change"
    assert captured.err.strip() == "Report: " + str(target)
    assert target.read_text(encoding="utf-8").count("```mermaid") == 1


def test_an_older_server_gets_the_plan_without_a_diagram_and_one_line(drawing, capsys):
    env = drawing
    env.draws = False
    assert env.tp.main(["main", "--report"]) == 0
    path = Path(capsys.readouterr().out.splitlines()[-1][len("Report: ") :])
    assert "diagram" not in env.server.bodies(RECALL)[1]["code_query"]
    report = path.read_text(encoding="utf-8")
    assert "```mermaid" not in report
    assert report.count("Diagrams: this Cognee server draws none") == 1
    assert "Changed symbols and the tests that reference them" in report


def test_a_server_without_the_new_fields_prints_the_plan_as_before(env, capsys):
    """The recorded answer of an older server has no areas and no blind spots."""
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert "area(s)" not in out and "Blind spots" not in out
    assert "The change as a whole" not in out
