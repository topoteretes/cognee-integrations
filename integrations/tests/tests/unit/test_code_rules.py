"""Rule proposals: mined candidates, linted as drafts, accepted into the tree.

The server mines (``constraints_mine``, which stores the candidates), returns
them ranked (the ``rule_proposals`` CODE operation: without the rejected ids,
with the lessons that relate) and lints (``constraints_lint``). The candidates
and lint reports below are what a real server returned (cognee 029d36a78,
enola 0.5.4), cut down; ``fixtures/code_search_native.json`` holds a whole
``rule_proposals`` answer of cognee f2b6de507. The server is a fake opener.

Claude Code only.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from utils.code_analysis import (
    ANALYZE,
    OPENAPI,
    RECALL,
    SPEC_WITHOUT_ROUTE,
    FakeServer,
    code_rows,
    index_by_path,
    make_repo,
)


def candidate(rank: int, rule_id: str, statement: str, exceptions=(), witnesses=()) -> dict:
    return {
        "type": "candidate",
        "rank": rank,
        "family": "naming",
        "kind": "symbol",
        "identity": "naming||symbol|" + rule_id,
        "statement": statement,
        "numerator": 6,
        "denominator": 9,
        "confidence": 0.6666,
        "exceptions": list(exceptions),
        "witnesses": list(witnesses),
        "yaml": (
            'components:\n  - name: "mined"\n    kind: "symbol"\n'
            '    match:\n      - "inventory/**"\n'
            'rules:\n  - id: "%s"\n    require_name: "mined"\n    pattern: "Inventory*"\n'
            '    mode: "advisory"\n    because: "Mined regularity."\n' % rule_id
        ),
    }


PRICING = candidate(
    1,
    "mined-pricing",
    "6/9 symbol facts under inventory/ are named inventory/store.Inventory*",
    exceptions=[
        {
            "name": "inventory/pricing.compute_total",
            "file": "inventory/pricing.py",
            "detail": "name outside inventory/store.Inventory*",
        }
    ],
    witnesses=[{"name": "inventory/store.InventoryStore", "file": "inventory/store.py"}],
)
EMPTY = candidate(2, "mined-empty", "5/5 symbol facts have language containing go")
BILLING = candidate(
    3,
    "mined-billing",
    "4/5 symbol facts under billing/ are named Invoice*",
    exceptions=[
        {"name": "billing/invoice.make_invoice", "file": "billing/invoice.py", "detail": "x"}
    ],
)
REPORT = [
    {"type": "mining-report", "candidates": 3, "fact_count": 22},
    PRICING,
    {"type": "suppressed", "family": "allow-only", "below_support_floor": 2},
    EMPTY,
    BILLING,
]
LINT_OK = (
    "\nproj: no declaration yet; linting the draft alone.\n"
    "  /tmp/x/declaration.yaml: 1 component(s), 1 rule(s), 0 exemption(s)\n"
)
LINT_EMPTY = (
    "\nproj: no declaration yet; linting the draft alone.\n"
    "  /var/folders/T/cognee-enola-analysis-wtwdwcji/declaration.yaml: 1 component(s), "
    "1 rule(s), 0 exemption(s)\n"
    "    draft adds components: mined\n\n"
    "  mined   0 member(s)  <- matches nothing; every rule naming it holds vacuously\n\n"
    "--fail-empty: 1 component or layer selects nothing; each counts as a problem.\n\n"
    "FAIL — 1 validation problem.\n"
)


def reply(analysis: str, output, exit_code: int = 0) -> dict:
    return {
        "analysis": analysis,
        "dataset_id": "10d70858-43cf-5f39-919b-5aa182eda938",
        "data_ids": [],
        "enola_version": "0.5.4",
        "exit_code": exit_code,
        "output": output,
        "stored_as": "rule_proposals" if analysis == "constraints_mine" else None,
    }


def candidate_id(mined: dict) -> str:
    """The server's id of a candidate: the formula the plugin used before it."""
    return hashlib.sha256(mined["identity"].encode("utf-8")).hexdigest()[:10]


def rule_id(mined: dict) -> str:
    return mined["identity"].rsplit("|", 1)[-1]


def proposed(mined: dict, lessons=()) -> dict:
    """A mined candidate as ``rule_proposals`` returns it."""
    return {
        **mined,
        "id": candidate_id(mined),
        "rule_name": rule_id(mined),
        "rule_file": "enola/constraints/%s.yaml" % rule_id(mined),
        "lessons": list(lessons),
    }


class Proposals:
    """The ``rule_proposals`` operation over REPORT: it drops ``exclude``, puts
    the candidates ``related`` names a lesson for first, and keeps ``limit``."""

    def __init__(self):
        self.related: dict = {}
        self.repos = ["proj"]

    def __call__(self, body):
        query = body["code_query"]
        assert query["operation"] == "rule_proposals"
        mined = [r for r in REPORT if r["type"] == "candidate"]
        kept = [c for c in mined if candidate_id(c) not in query["exclude"]]
        ranked = sorted(
            (proposed(c, self.related.get(rule_id(c), ())) for c in kept),
            key=lambda c: (not c["lessons"], c["rank"]),
        )
        shown = ranked[: query["limit"]]
        return 200, code_rows(
            {
                "operation": "rule_proposals",
                "proposals": [
                    {
                        "repo": repo,
                        "mined_at": "2026-11-29T18:50:24+00:00",
                        "graph_snapshot_id": "sha256:aaa",
                        "current_graph_snapshot_id": "sha256:aaa",
                        "total": len(mined),
                        "excluded": len(mined) - len(kept),
                        "below_floors": 0,
                        "not_shown": len(ranked) - len(shown),
                        "candidates": shown if repo == "proj" else [proposed(BILLING)],
                        "suppressed": [r for r in REPORT if r["type"] == "suppressed"],
                    }
                    for repo in self.repos
                ],
            }
        )


def analyses(body):
    """mine answers the report; lint fails the candidate whose draft is EMPTY's."""
    if body["analysis"] == "constraints_mine":
        return 200, reply("constraints_mine", REPORT)
    assert body["params"]["fail_empty"] is True
    if "mined-empty" in body["params"]["declaration"]:
        return 200, reply("constraints_lint", LINT_EMPTY, 1)
    return 200, reply("constraints_lint", LINT_OK)


@pytest.fixture
def env(suite, hook_module, monkeypatch, tmp_path):
    if suite.name != "claude-code":
        pytest.skip("the rules script ships with the Claude Code plugin")
    rules = hook_module(suite, "cognee-rules.py")
    ca = rules._code_analysis
    proposals = Proposals()
    server = FakeServer().on("POST", ANALYZE, analyses).on("POST", RECALL, proposals)
    monkeypatch.setattr(ca, "_HTTPS_OPENER", SimpleNamespace(open=server))
    monkeypatch.setattr(ca, "runtime", lambda: server.rt)
    monkeypatch.setattr(rules, "stored_lessons", lambda cwd: ([], "coding memory is off"))
    repo = make_repo(tmp_path / "proj")
    state = index_by_path(ca._code_graph, repo)
    monkeypatch.chdir(repo)
    return SimpleNamespace(
        rules=rules,
        ca=ca,
        server=server,
        proposals=proposals,
        repo=repo,
        state=state,
        rt=server.rt,
    )


def propose(env, lessons=(), limit=20, **params):
    return env.rules.propose(str(env.repo), env.rt, params, limit, list(lessons))


def mined(result) -> list:
    """The shown candidates as enola mined them, without what the server adds."""
    return [{k: v for k, v in e["candidate"].items() if k in PRICING} for e in result["shown"]]


def test_the_candidates_are_mined_then_read_back_in_one_search(env):
    env.ca.write_json(
        env.ca.repo_state_path(env.state["repo_root"], "rules-"), {"rejected": ["0123456789"]}
    )
    lessons = [
        {
            "id": "l1",
            "lesson_type": "convention",
            "body": "b",
            "files": ["a.py"],
            "symbols": [{"name": "a.f", "body_hash": "x"}],
            "created_at": "2026-11-01",
        }
    ]
    assert propose(env, lessons, limit=7)["ok"]
    calls = [(path, body) for _method, path, body in env.server.calls if path != OPENAPI]
    assert [path for path, _body in calls] == [ANALYZE, RECALL, ANALYZE, ANALYZE, ANALYZE]
    search = calls[1][1]
    assert search["datasets"] == [env.state["dataset"]] and search["scope"] == ["code"]
    assert search["code_query"] == {
        "operation": "rule_proposals",
        "repo": "proj",
        # The ids rejected earlier, and the lessons to match: the server ranks.
        "exclude": ["0123456789"],
        "lessons": [{k: v for k, v in lessons[0].items() if k != "created_at"}],
        "limit": 7,
    }


def test_every_candidate_is_linted_as_a_draft_and_none_is_dropped(env):
    result = propose(env, min_support=5)
    assert mined(result) == [PRICING, EMPTY, BILLING]
    assert [e["id"] for e in result["shown"]] == [
        candidate_id(c) for c in (PRICING, EMPTY, BILLING)
    ]
    assert [e["lint"]["ok"] for e in result["shown"]] == [True, False, True]
    mine, *lints = env.server.bodies(ANALYZE)
    assert mine == {
        "analysis": "constraints_mine",
        "params": {"min_support": 5},
        "dataset": env.state["dataset"],
    }
    assert [b["params"]["declaration"] for b in lints] == [
        c["yaml"] for c in (PRICING, EMPTY, BILLING)
    ]
    assert result["suppressed"] == [REPORT[2]]


def test_a_failing_candidate_is_shown_with_its_reason(env, capsys):
    assert env.rules.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "Cognee rules: 3 candidate rule(s) for proj" in out
    assert "  lint: FAILS" in out
    assert (
        "    - --fail-empty: 1 component or layer selects nothing; each counts as a problem." in out
    )
    assert "matches nothing" in out
    # The server's scratch path is not part of the reason.
    assert "/var/folders" not in out
    assert out.count("  lint: passes") == 2
    assert "  support: 6/9 (confidence 0.67), family naming" in out
    assert "    - inventory/pricing.compute_total (inventory/pricing.py): name outside" in out
    assert "  rule file: enola/constraints/mined-pricing.yaml" in out


def test_lint_problem_lines(env):
    text = (
        "\nproj: linting.\n  /tmp/a/declaration.yaml: 0 component(s), 1 rule(s), 0 exemption(s)\n"
        '  /tmp/a/declaration.yaml: rules[0] (bad): require "nope" names no declared component\n'
        "  /tmp/a/declaration.yaml: rules[0] (bad): needs a because\n\n"
        "FAIL — 2 validation problems.\n"
    )
    assert env.rules.lint_problems(text) == [
        'rules[0] (bad): require "nope" names no declared component',
        "rules[0] (bad): needs a because",
    ]
    assert env.rules.lint_problems("FAIL — 1 validation problem.") == [
        "FAIL — 1 validation problem."
    ]
    assert env.rules.lint_problems("") == ["lint reported problems (no detail)"]


def test_a_lint_call_that_fails_marks_the_candidate_failing(env):
    def flaky(body):
        if body["analysis"] == "constraints_lint":
            return 500, {"detail": "boom"}
        return 200, reply("constraints_mine", REPORT)

    env.server.on("POST", ANALYZE, flaky)
    result = propose(env)
    assert len(result["shown"]) == 3
    assert all(not e["lint"]["ok"] for e in result["shown"])
    assert "lint could not run" in result["shown"][0]["lint"]["problems"][0]


def test_the_servers_lessons_and_order_are_shown_as_given(env, capsys):
    """Which lessons relate and which candidate comes first is the server's answer."""
    lesson = {"lesson_type": "constraint", "body": "Invoices are   built in billing only."}
    env.proposals.related = {"mined-billing": [lesson]}
    result = propose(env, [lesson])
    assert mined(result) == [BILLING, PRICING, EMPTY]
    assert [e["lessons"] for e in result["shown"]] == [[lesson], [], []]
    env.rules._print(result, "")
    out = capsys.readouterr().out
    assert "  lesson (constraint): Invoices are built in billing only.\n" in out
    assert out.index("mined-billing") < out.index("mined-pricing")


def test_a_real_servers_answer_is_listed(env, capsys):
    """``rule_proposals`` of cognee f2b6de507 over what enola 0.5.4 mined."""
    recorded = json.loads(
        (Path(__file__).resolve().parents[2] / "fixtures" / "code_search_native.json").read_text(
            encoding="utf-8"
        )
    )["rule_proposals"]
    recorded = json.loads(json.dumps(recorded).replace('"shop"', '"proj"'))
    env.server.on("POST", RECALL, (200, code_rows(recorded)))
    assert env.rules.main(["list"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Cognee rules: 2 candidate rule(s) for proj\n")
    assert (
        "[fc9119ea59] 6/6 symbol facts have language containing python\n"
        "  support: 6/6 (confidence 1.00), family prop-implication\n"
        "  exceptions (0): none\n"
        "  lint: passes\n"
        "  rule file: enola/constraints/mined-symbol-all-language-python.yaml\n"
    ) in out
    assert env.rules.main(["accept", "fc9119ea59"]) == 0
    written = env.repo / "enola" / "constraints" / "mined-symbol-all-language-python.yaml"
    assert written.read_text(encoding="utf-8") == recorded["proposals"][0]["candidates"][0]["yaml"]


def test_a_dataset_with_a_repository_of_a_longer_name_answers_for_this_one_only(env):
    """The server matches ``repo`` as a substring: ``proj`` also selects ``proj-origin``."""
    env.proposals.repos = ["proj-origin", "proj"]
    assert mined(propose(env)) == [PRICING, EMPTY, BILLING]
    env.proposals.repos = ["proj-origin"]
    answer = propose(env)
    assert not answer["ok"] and answer["code"] == "not_stored"


def test_the_limit_bounds_what_is_linted_and_the_rest_is_counted(env, capsys):
    result = propose(env, limit=1)
    assert len(result["shown"]) == 1 and result["not_shown"] == 2
    assert len(env.server.bodies(ANALYZE)) == 2  # mine + one lint
    assert env.server.bodies(RECALL)[0]["code_query"]["limit"] == 1
    assert env.rules.main(["list", "--limit", "1"]) == 0
    assert "2 more not shown (raise --limit)" in capsys.readouterr().out


def test_accept_writes_the_rule_file_and_nothing_else(env, capsys):
    shown = propose(env)["shown"]
    env.server.calls.clear()
    wanted = shown[0]["id"]
    assert env.rules.main(["accept", wanted]) == 0
    path = env.repo / "enola" / "constraints" / "mined-pricing.yaml"
    assert path.read_text(encoding="utf-8") == PRICING["yaml"]
    assert "not committed" in capsys.readouterr().out
    # No request, no commit, nothing staged.
    assert env.server.calls == []
    import subprocess

    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=env.repo, capture_output=True, text=True
    ).stdout
    assert status.strip() == "?? enola/"
    # A second accept never overwrites.
    assert env.rules.main(["accept", wanted]) == 1
    assert "already exists" in capsys.readouterr().out
    assert env.rules.main(["accept", wanted, "--name", "pricing-names"]) == 0
    assert (path.parent / "pricing-names.yaml").exists()


def test_a_candidate_that_fails_lint_is_not_written(env, capsys):
    failing = [e for e in propose(env)["shown"] if not e["lint"]["ok"]][0]
    assert env.rules.main(["accept", failing["id"]]) == 1
    assert "fails lint and was not written" in capsys.readouterr().out
    assert not (env.repo / "enola").exists()
    assert env.rules.main(["accept", "0000000000"]) == 1
    assert "no candidate 0000000000 in the last list" in capsys.readouterr().out


def test_a_rejected_candidate_is_not_proposed_again(env, capsys):
    shown = propose(env)["shown"]
    assert env.rules.main(["reject", shown[2]["id"]]) == 0
    assert "will not be proposed again" in capsys.readouterr().out
    again = propose(env)
    assert env.server.bodies(RECALL)[-1]["code_query"]["exclude"] == [candidate_id(BILLING)]
    assert mined(again) == [PRICING, EMPTY]
    assert again["rejected"] == 1
    assert env.rules.main(["list"]) == 0
    assert "1 rejected earlier" in capsys.readouterr().out
    saved = json.loads(env.ca.repo_state_path(env.state["repo_root"], "rules-").read_text())
    assert saved["rejected"] == [shown[2]["id"]]
    assert env.rules.main(["reject", "ffffffffff"]) == 1


def test_a_server_that_cannot_mine_gets_one_line(env, capsys, tmp_path, monkeypatch):
    env.server.on("GET", OPENAPI, (200, SPEC_WITHOUT_ROUTE))
    assert env.rules.main(["list"]) == 2
    out = capsys.readouterr().out.strip()
    assert out.count("\n") == 0
    assert out.startswith("Cognee rules needs a local Cognee server 1.6.11+ with a path-indexed")
    assert "no /api/v1/code/analyze route" in out
    monkeypatch.chdir(make_repo(tmp_path / "other"))
    assert env.rules.main(["list"]) == 2
    assert "not indexed by path" in capsys.readouterr().out
    assert env.rules.main(["accept", "x"]) == 2
    assert os.path.isdir(tmp_path / "other") and not (tmp_path / "other" / "enola").exists()


def test_a_server_without_the_operation_says_it_needs_a_newer_one(env, capsys):
    env.server.on(
        "POST", RECALL, (422, {"detail": "Unsupported CODE operation", "code": "unknown_operation"})
    )
    assert env.rules.main(["list"]) == 2
    assert capsys.readouterr().out.strip() == (
        "Cognee rules needs a newer Cognee server: this one has no rule_proposals CODE "
        "operation. Connected to http://127.0.0.1:1."
    )
    # Nothing is ranked or linted in its place.
    assert [b["analysis"] for b in env.server.bodies(ANALYZE)] == ["constraints_mine"]


def test_candidates_the_server_did_not_store_are_not_read_from_an_earlier_run(env, capsys):
    """A dataset of several repositories is mined as a cluster and stores nothing."""

    def cluster(body):
        return 200, {**reply("constraints_mine", REPORT), "stored_as": None}

    env.server.on("POST", ANALYZE, cluster)
    assert env.rules.main(["list"]) == 2
    out = capsys.readouterr().out.strip()
    assert out.startswith("Cognee rules: the server mined proj but stored no candidates")
    assert out.count("\n") == 0


def test_a_list_made_before_the_server_named_the_rule_files_is_listed_again(env, capsys):
    env.ca.write_json(
        env.ca.repo_state_path(env.state["repo_root"], "rules-"),
        {"candidates": {"aaaaaaaaaa": {"candidate": PRICING, "lint": {"ok": True}}}},
    )
    assert env.rules.main(["accept", "aaaaaaaaaa"]) == 1
    assert "run `cognee-rules.sh list`" in capsys.readouterr().out
    assert not (env.repo / "enola").exists()


def test_lessons_are_skipped_with_a_note_when_coding_memory_is_off(suite, hook_module):
    if suite.name != "claude-code":
        pytest.skip("the rules script ships with the Claude Code plugin")
    rules = hook_module(suite, "cognee-rules.py")
    lessons, note = rules.stored_lessons(os.getcwd())
    assert lessons == [] and "coding memory is off" in note
