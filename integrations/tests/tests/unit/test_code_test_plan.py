"""Test plan for a change: changed symbols, the tests that reference them, the
endpoints and flows through them, and what to run first.

The server's answers are what enola 0.5.4 printed for ``locate -diff``,
``impact -max-depth=6``, ``flows -through`` and ``endpoint`` on a small
repository with two test files (``fixtures/test_plan_enola_0_5_4.json``; only
keys the plan does not read were cut, and the repository renamed). The server
is a fake opener.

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
    OPENAPI,
    SPEC_WITHOUT_ROUTE,
    FakeServer,
    index_by_path,
    make_repo,
)

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "test_plan_enola_0_5_4.json"
RECORDED = json.loads(FIXTURE.read_text(encoding="utf-8"))
TAX = "file:app/pricing.py app/pricing.tax"


def reply(analysis: str, output) -> dict:
    return {"analysis": analysis, "enola_version": "0.5.4", "exit_code": 0, "output": output}


class Recorded:
    """Answers each analysis with the recorded output for the same parameters."""

    def __init__(self):
        self.outputs = copy.deepcopy(RECORDED)
        self.failing: dict = {}

    def output(self, analysis: str, **params) -> dict:
        for entry in self.outputs:
            if entry["analysis"] == analysis and (
                analysis == "locate" or entry["params"] == params
            ):
                return entry["output"]
        raise AssertionError("not recorded: %s %s" % (analysis, params))

    def __call__(self, body):
        params = {k: v for k, v in body["params"].items() if k != "diff"}
        key = (body["analysis"], json.dumps(params, sort_keys=True))
        if key in self.failing:
            return self.failing[key]
        return 200, reply(body["analysis"], self.output(body["analysis"], **params))

    def fail(self, analysis: str, params: dict, status: int, detail: str) -> None:
        self.failing[(analysis, json.dumps(params, sort_keys=True))] = (status, {"detail": detail})


@pytest.fixture
def env(suite, hook_module, monkeypatch, tmp_path):
    if suite.name != "claude-code":
        pytest.skip("the test plan script ships with the Claude Code plugin")
    tp = hook_module(suite, "cognee-test-plan.py")
    ca = tp._code_analysis
    recorded = Recorded()
    server = FakeServer().on("POST", ANALYZE, recorded)
    monkeypatch.setattr(ca, "_HTTPS_OPENER", SimpleNamespace(open=server))
    monkeypatch.setattr(ca, "runtime", lambda: server.rt)
    repo = make_repo(tmp_path / "shop")
    state = index_by_path(ca._code_graph, repo)
    (repo / "pricing.py").write_text("def line_total(price, qty):\n    return 0\n", "utf-8")
    monkeypatch.chdir(repo)
    return SimpleNamespace(
        tp=tp, ca=ca, server=server, recorded=recorded, repo=repo, state=state, rt=server.rt
    )


def build(env, base="main", **kwargs):
    return env.tp.build_plan(str(env.repo), base, env.rt, **kwargs)


def asked(env) -> list:
    return [
        (body["analysis"], {k: v for k, v in body["params"].items() if k != "diff"})
        for body in env.server.bodies(ANALYZE)
    ]


def test_the_plan_asks_each_analysis_with_the_parameters_the_server_takes(env):
    plan = build(env)
    assert plan["ok"]
    calls = asked(env)
    assert calls[0] == ("locate", {})
    assert "return 0" in env.server.bodies(ANALYZE)[0]["params"]["diff"]
    assert env.server.bodies(ANALYZE)[0]["dataset"] == env.state["dataset"]
    # Largest change first; the file scope keeps a same-named symbol out.
    assert [c for c in calls if c[0] == "impact"][0] == (
        "impact",
        {"target": "file:web/src/client.ts web/src.unused", "max_depth": 6, "max_nodes": 500},
    )
    assert ("impact", {"target": TAX, "max_depth": 6, "max_nodes": 500}) in calls
    assert ("flows", {"through": "app/pricing.tax", "top": 500}) in calls
    assert [c for c in calls if c[0] == "endpoint"] == [
        ("endpoint", {"endpoint": "GET /price/{item_id}"}),
        ("endpoint", {"endpoint": "POST /helper"}),
    ]
    # Every impact before any flows, every flows before any endpoint.
    assert [c[0] for c in calls] == ["locate"] + ["impact"] * 5 + ["flows"] * 5 + ["endpoint"] * 2


def test_the_report_names_symbols_tests_untested_endpoints_flows_and_what_to_run_first(env, capsys):
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Cognee test plan for shop: 5 changed symbol(s) in 2 file(s), against ")
    assert (
        "- app/pricing.tax (function, app/pricing.py:9): 2 test file(s), 7 dependent(s)\n"
        "    tests/test_pricing.py (directly)\n"
        "    tests/test_api.py (2 hops)\n"
    ) in out
    assert (
        "- app/pricing.untested_helper (function, app/pricing.py:13): no test references it, "
        "2 dependent(s)\n"
    ) in out
    assert (
        "No test references (3 of 5 determined; within 6 hops, by name)\n"
        "- app/pricing.untested_helper (app/pricing.py:13)\n"
        "- app/pricing.brand_new (app/pricing.py:17)\n"
        "- web/src.unused (web/src/client.ts:10)\n"
    ) in out
    assert (
        "Endpoints that reach the change (2)\n"
        "- GET /price/{item_id} -> app/api.get_price (app/api.py:8), reaches "
        "app/pricing.base_price (2 hops), app/pricing.tax (directly)\n"
        "    called from web/src/client.ts (web/src.fetchPrice)\n"
        "- POST /helper -> app/api.post_helper (app/api.py:14), reaches "
        "app/pricing.tax (2 hops), app/pricing.untested_helper (directly)\n"
        "    called from web/src/client.ts (web/src.postHelper)\n"
    ) in out
    assert (
        "Flows through the change (3)\n"
        "- GET /price/{item_id} [route], enters at app/api.get_price (app/api.py:9), through "
        "app/pricing.base_price, app/pricing.tax\n"
        "- POST /helper [route], enters at app/api.post_helper (app/api.py:15), through "
        "app/pricing.tax, app/pricing.untested_helper\n"
        "- app/main.main [main], enters at app/main.main (app/main.py:4), through "
        "app/pricing.base_price\n"
    ) in out
    assert (
        "Run first\n"
        "1. tests/test_pricing.py: references app/pricing.base_price, app/pricing.tax (directly)\n"
        "2. tests/test_api.py: references app/pricing.base_price, app/pricing.tax (2 hops)\n"
        "Then exercise the 2 endpoint(s) and 3 flow(s) above, in the order listed.\n"
    ) in out
    # A changed test file has no symbol in the graph: it is listed, not dropped.
    assert "Changed files with no symbol in the code graph (1;" in out
    assert "- tests/test_api.py\n" in out
    assert "Not determined" not in out


def test_the_same_change_gives_the_same_report(env):
    assert env.tp.report(build(env)) == env.tp.report(build(env))


def test_json_carries_the_plan_and_the_run_order(env, capsys):
    assert env.tp.main(["main", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert [t["file"] for t in plan["run_first"]] == ["tests/test_pricing.py", "tests/test_api.py"]
    assert plan["run_first"][0] == {
        "file": "tests/test_pricing.py",
        "depth": 1,
        "symbols": ["app/pricing.base_price", "app/pricing.tax"],
    }
    assert plan["base"] == "main" and len(plan["merge_base"]) == 40
    tax = next(s for s in plan["symbols"] if s["name"] == "app/pricing.tax")
    assert tax["tests_total"] == 2 and tax["dependents"] == 7 and tax["flows_total"] == 2
    assert plan["files_without_symbols"] == ["tests/test_api.py"]


def test_a_failed_impact_is_not_determined_and_never_untested(env, capsys):
    env.recorded.fail(
        "impact",
        {"target": TAX, "max_depth": 6, "max_nodes": 500},
        500,
        'enola impact: no facts matching "app/pricing.tax"',
    )
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert "- app/pricing.tax (function, app/pricing.py:9): tests not determined\n" in out
    assert "No test references (3 of 4 determined; within 6 hops, by name)" in out
    untested = out.split("No test references", 1)[1].split("\n\n", 1)[0]
    assert "app/pricing.tax" not in untested
    assert "Not determined (1)\n- tests and endpoints of app/pricing.tax: " in out
    assert 'no facts matching "app/pricing.tax"' in out
    # The other symbols' flows and the remaining endpoint are still there.
    assert "Flows through the change (3)" in out
    assert "Endpoints that reach the change (2)" in out


def test_an_impact_that_answered_for_another_symbol_is_not_used(env):
    env.recorded.output("impact", target=TAX, max_depth=6, max_nodes=500)["target"] = (
        "app/pricing.tax_rate"
    )
    plan = build(env)
    tax = next(s for s in plan["symbols"] if s["name"] == "app/pricing.tax")
    assert "tests" not in tax
    assert plan["not_determined"] == [
        "tests and endpoints of app/pricing.tax: impact answered for app/pricing.tax_rate"
    ]


def test_tests_beyond_the_listing_cap_are_counted(env):
    output = env.recorded.output("impact", target=TAX, max_depth=6, max_nodes=500)
    output["tally"]["by_kind"]["test_ref"] = 5
    output["stats"]["truncated"] = True
    report = env.tp.report(build(env))
    assert (
        "- app/pricing.tax (function, app/pricing.py:9): 5 test file(s), 7 dependent(s)" in report
    )
    assert "    3 more test file(s) not listed\n" in report


def test_flows_beyond_the_listing_cap_are_counted(env):
    env.recorded.output("flows", through="app/pricing.tax", top=500)["total"] = 9
    assert "- 7 more flow(s) through app/pricing.tax not listed" in env.tp.report(build(env))


def test_what_the_budget_left_unasked_is_counted(env, monkeypatch):
    clock = iter([0.0] + [1.0] * 4 + [100.0] * 50)
    monkeypatch.setattr(env.tp.time, "monotonic", lambda: next(clock))
    plan = build(env, budget=50.0)
    # locate and three impacts were asked; nothing after the budget was spent.
    assert [name for name, _ in asked(env)] == ["locate", "impact", "impact", "impact"]
    assert plan["not_determined"] == [
        "tests and endpoints of 2 of 5: not asked, the 50-second budget was spent (raise --budget)",
        "flows of 5 of 5: not asked, the 50-second budget was spent (raise --budget)",
        # The endpoint an answered impact named: its callers were not asked either.
        "callers of 1 of 1: not asked, the 50-second budget was spent (raise --budget)",
    ]
    report = env.tp.report(plan)
    assert report.count(": tests not determined") == 2
    assert "No test references (2 of 3 determined;" in report
    # An empty section is not "none" when nothing was asked.
    assert (
        "Flows through the change (0)\n"
        "- none found for the 0 of 5 symbol(s) answered (see Not determined)\n"
    ) in report


def test_two_symbols_of_one_name_in_different_files_stay_two(env):
    located = {
        "files": [
            {"path": "a.py", "symbols": [{"id": "1" * 32, "name": "pkg.run", "file": "a.py"}]},
            {"path": "b.py", "symbols": [{"id": "2" * 32, "name": "pkg.run", "file": "b.py"}]},
            {"path": "a.py", "symbols": [{"id": "1" * 32, "name": "pkg.run", "file": "a.py"}]},
            {"path": "docs/x.md", "match": "no_file"},
        ]
    }
    symbols, outside = env.tp.changed_symbols(located)
    assert [(s["name"], s["file"]) for s in symbols] == [("pkg.run", "a.py"), ("pkg.run", "b.py")]
    assert outside == ["docs/x.md"]


def test_a_caller_of_another_matched_route_is_left_out(env):
    endpoint = {"key": "GET /price/{item_id}"}
    env.tp.read_endpoint(
        endpoint,
        {
            "callers": [
                {"file": "web/a.ts", "calls_from": ["web.a"], "calls": ["GET /price/{item_id}"]},
                {"file": "web/b.ts", "calls": ["GET /price/{item_id}/history"]},
                {"file": "web/c.ts", "screen": "/shop"},
            ],
            "models": ["app.Price"],
            "tables": ["prices"],
        },
    )
    assert endpoint["callers"] == [
        {"file": "web/a.ts", "calls_from": ["web.a"], "screen": ""},
        {"file": "web/c.ts", "calls_from": [], "screen": "/shop"},
    ]
    assert (endpoint["models"], endpoint["tables"]) == (["app.Price"], ["prices"])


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
    assert env.server.bodies(ANALYZE) == []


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
    assert ".enola" not in env.server.bodies(ANALYZE)[0]["params"]["diff"]
    assert "pricing.py" in env.server.bodies(ANALYZE)[0]["params"]["diff"]


def test_a_change_outside_the_graph_says_so(env, capsys):
    env.recorded.outputs[0]["output"] = {
        "diff": {"side": "new", "files": [{"path": "pricing.py", "match": "no_file"}]}
    }
    assert env.tp.main(["main"]) == 0
    out = capsys.readouterr().out
    assert "Cognee test plan for shop: the change touches no symbol in the code graph." in out
    assert "- pricing.py" in out
    assert [name for name, _ in asked(env)] == ["locate"]


def test_no_base_asks_for_one(env, capsys):
    assert env.tp.main([]) == 2
    out = capsys.readouterr().out
    assert out.startswith("Cognee test plan: name the base ref to compare against")
    assert env.tp.main(["no-such-ref"]) == 2
    assert "git finds no merge-base of no-such-ref and HEAD" in capsys.readouterr().out
    assert env.server.bodies(ANALYZE) == []


def test_a_server_without_the_analysis_api_answers_one_line(env, capsys):
    env.server.on("GET", OPENAPI, (200, SPEC_WITHOUT_ROUTE))
    assert env.tp.main(["main"]) == 2
    out = capsys.readouterr().out.strip()
    assert out.count("\n") == 0
    assert out.startswith(
        "Cognee test plan needs a local Cognee server 1.6.11+ with a path-indexed repository"
    )
    assert "no /api/v1/code/analyze route" in out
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
    env.server.on("POST", ANALYZE, ConnectionRefusedError("refused"))
    assert env.tp.main(["main"]) == 2
    assert "Cognee test plan: the Cognee server at" in capsys.readouterr().out


def test_bad_arguments(env, capsys):
    assert env.tp.main(["--budget", "0"]) == 1
    assert env.tp.main(["--budget", "nan"]) == 1
    assert env.tp.main(["--budget", "inf"]) == 1
    assert env.tp.main(["--nope"]) == 1
    assert env.tp.main(["a", "b"]) == 1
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
