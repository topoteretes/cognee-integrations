"""Architecture review of a change: the script, its report and the prompt notice.

The server runs enola; the plugin posts to ``/api/v1/code/analyze`` and reads
the stored verdict with the ``review`` CODE operation. The server here is a
fake opener (``utils.code_analysis.FakeServer``); the verdicts are the shapes a
real server returned for a small repository (cognee 029d36a78, enola 0.5.4).

Claude Code only: the other hosts do not ship these scripts.
"""

from __future__ import annotations

import json
import os
import socket
import time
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

REVIEW = {
    "repo": "proj",
    "base": "main",
    "base_commit": "bf6d4f7586df41348837f2a238d4f07931301f3e",
    "reviewed_at": "2026-11-26T17:17:25.662805+00:00",
    "graph_snapshot_id": "sha256:aaa",
    "rule_files_changed": [],
}
CYCLE = {
    "title": "Cyclic dependency detected (2 modules)",
    "source": "cycles",
    "evidence": [{"fact": "billing", "detail": "module is part of the cycle"}],
}
DEAD = {
    "title": "Dead code candidate: function billing/invoice.unused_helper",
    "source": "dead-code",
    "evidence": [{"file": "billing/invoice.py", "symbol": "x", "line": 6}],
}
REGRESSION = {
    "status": "regression",
    "failures": [CYCLE],
    "measurements": [
        {
            "name": "spillover_packages",
            "label": "package(s) reached outside the declared scope",
            "count": 1,
        }
    ],
    "breaches": [{"measurement": {"name": "spillover_packages", "count": 1}, "fatal": True}],
    "edges_added": 10,
    "edges_removed": 2,
    "facts_added": 9,
    "facts_removed": 0,
    "facts_changed": 1,
    "edge_kinds_added": {"calls": 1, "imports": 5, "declares": 3, "instantiates": 1},
    "edge_kinds_removed": {"imports": 2},
    "diff": {"comparability": {"comparable": True}, "findings_new": [CYCLE, DEAD, DEAD]},
}
#: A breach of a rule declared under enola/constraints/, as ``check
#: --fail-on=constraints,layers,intent`` reported it (enola 0.5.4).
RULE_BREACH = {
    "title": "Constraint storage-sends-nothing violated: layersgate/storage -> "
    "layersgate/notify -> layersgate/notify via imports",
    "source": "constraints",
    "confidence": 1,
    "evidence": [
        {
            "file": "storage/storage.go",
            "symbol": "layersgate/storage -> layersgate/notify",
            "fact": "layersgate/notify",
            "detail": "forbidden imports edge",
            "line": 3,
        }
    ],
}
BROKEN_RULE = {
    "status": "regression",
    "policy": {
        "fail_explainers": ["constraints", "layers", "intent"],
        "min_confidence": 1,
        "warn_only": False,
    },
    "law": {"rules": 1, "by_mode": {"ratchet": 1}, "breaches": 1},
    "failures": [RULE_BREACH],
    "advisories": [dict(DEAD, confidence=0.8)],
    "edges_added": 2,
    "edges_removed": 0,
    "facts_added": 1,
    "facts_removed": 0,
    "facts_changed": 0,
    "edge_kinds_added": {"imports": 1, "calls": 1},
    "diff": {
        "comparability": {"comparable": True},
        "findings_new": [RULE_BREACH, dict(DEAD, confidence=0.8)],
    },
}
#: ``check --reviewers`` (enola 0.5.4): Dave changed a module Bob wrote, and Dave
#: wrote less than 5% of it; nobody is suggested for the module Dave owns.
REVIEWERS = {
    "actor": "Dave",
    "window": 500,
    "routes": [
        {
            "module": "layersgate/storage",
            "owner": "Bob",
            "owner_share": 0.9736842105263158,
            "minor": 1,
            "total": 2,
            "commits": 38,
            "actor_share": 0.02631578947368421,
            "actor_is_minor": True,
            "via_dependents": [{"dependent": "layersgate/app", "share": 0.8571428571428571}],
        },
        {
            "module": "layersgate/app",
            "owner": "Dave",
            "owner_share": 0.8571428571428571,
            "minor": 0,
            "total": 2,
            "commits": 7,
            "actor_share": 0.8571428571428571,
        },
    ],
}
CLEAN = {
    "status": "clean",
    "edges_added": 3,
    "edges_removed": 0,
    "facts_added": 3,
    "facts_removed": 0,
    "facts_changed": 0,
    "edge_kinds_added": {"imports": 3},
    "diff": {"comparability": {"comparable": True}},
}


def check_reply(verdict: dict, exit_code: int = 0, **review) -> dict:
    return {
        "analysis": "check",
        "dataset_id": "10d70858-43cf-5f39-919b-5aa182eda938",
        "data_ids": ["d20a90fe-e1cd-5bf6-b1b2-06b6bfcb5895"],
        "enola_version": "0.5.4",
        "exit_code": exit_code,
        "output": verdict,
        "review": {**REVIEW, **review},
    }


def stored(verdict: dict, exit_code: int = 0, **fields) -> dict:
    review = {
        **REVIEW,
        "enola_version": "0.5.4",
        "exit_code": exit_code,
        "current_graph_snapshot_id": "sha256:aaa",
        "verdict": verdict,
        **fields,
    }
    return {"operation": "review", "reviews": [review]}


@pytest.fixture
def env(suite, isolated_modules, monkeypatch, tmp_path):
    """The review modules, a fake server and a checkout indexed by path."""
    if suite.name != "claude-code":
        pytest.skip("the review scripts ship with the Claude Code plugin")
    # One load: each isolated load re-imports the plugin's modules, so the
    # copies the review module holds are the ones to patch.
    cr = isolated_modules(suite, "_code_review")
    ca, cg = cr._code_analysis, cr._code_graph
    server = FakeServer()
    monkeypatch.setattr(ca, "_HTTPS_OPENER", SimpleNamespace(open=server))
    repo = make_repo(tmp_path / "proj")
    state = index_by_path(cg, repo)
    return SimpleNamespace(cg=cg, ca=ca, cr=cr, server=server, repo=repo, state=state, rt=server.rt)


def run(env, base="main", **params):
    return env.cr.run_review(str(env.repo), base, params, env.rt)


# -- Running a review ------------------------------------------------------------


def test_a_review_posts_check_for_the_checkouts_code_dataset(env):
    env.server.on("POST", ANALYZE, (200, check_reply(CLEAN)))
    answer = run(env, fail_on=["cycles"], max_spillover=0)
    assert answer["ok"]
    assert env.server.bodies(ANALYZE) == [
        {
            "analysis": "check",
            "params": {
                "base": "main",
                "reviewers": True,
                "fail_on": ["cycles"],
                "max_spillover": 0,
            },
            "dataset": env.state["dataset"],
        }
    ]


def test_the_report_of_a_regression_names_findings_edges_and_scope(env):
    text = env.cr.report(REVIEW, REGRESSION, 1, "0.5.4")
    assert text.splitlines()[0] == (
        "Cognee review: proj against main (merge-base bf6d4f7586), enola 0.5.4"
    )
    assert "Status: REGRESSION" in text
    assert "  - [cycles] Cyclic dependency detected (2 modules)" in text
    assert "New findings by explainer: dead-code 2, cycles 1" in text
    assert "(billing/invoice.py:6)" in text
    assert (
        "Edges added: 10 (imports 5, declares 3, calls 1, instantiates 1); removed: 2 (imports 2)"
        in text
    )
    assert "Facts added: 9; removed: 0; changed: 1" in text
    assert (
        "Outside the expected scope: 1 package(s) reached outside the declared scope "
        "(over the limit)"
    ) in text
    assert "RULE FILES" not in text and "reloaded" not in text


def test_a_broken_declared_rule_is_named_in_the_report(env):
    text = env.cr.report(REVIEW, BROKEN_RULE, 1, "0.5.4")
    assert (
        "Status: REGRESSION, the review's policy failed: 1 declared rule violation(s) "
        "(fail-on constraints,layers,intent)"
    ) in text
    assert (
        "  - [constraints] Constraint storage-sends-nothing violated: layersgate/storage -> "
        "layersgate/notify -> layersgate/notify via imports (storage/storage.go:3), confidence 1"
    ) in text


def test_the_report_lists_the_reviewers_enola_suggests(env):
    text = env.cr.report(REVIEW, dict(CLEAN, reviewers=REVIEWERS), 0)
    assert text.splitlines()[-2:] == [
        "Suggested reviewers (authorship over the last 500 commits; never part of the verdict):",
        "  - Bob: wrote 97% of layersgate/storage, Dave wrote 3%",
    ]


@pytest.mark.parametrize(
    "reviewers",
    [
        None,
        # No history to measure (``--reviewer-window`` larger than what touched the modules).
        {"window": 1},
        # The author is not in the history: enola reports owners and suggests nobody.
        {
            "actor": "Nobody",
            "actor_unknown": True,
            "window": 500,
            "routes": [{"module": "m", "owner": "Bob", "owner_share": 0.97, "commits": 38}],
        },
        # The author wrote enough of the module: an owner, but no suggestion.
        {
            "actor": "Dave",
            "window": 500,
            "routes": [{"module": "m", "owner": "Bob", "owner_share": 0.87, "actor_share": 0.13}],
        },
    ],
)
def test_no_suggested_reviewer_prints_nothing(env, reviewers):
    verdict = dict(CLEAN, reviewers=reviewers)
    assert env.cr.suggested_reviewers(verdict) == []
    assert "reviewer" not in env.cr.report(REVIEW, verdict, 0).lower()
    assert env.cr.reviewer_notice_line(verdict) == ""


def test_the_report_of_a_clean_review(env):
    text = env.cr.report(REVIEW, CLEAN, 0)
    assert "Status: clean" in text and "REGRESSION" not in text
    assert "New findings: none" in text
    assert "Edges added: 3 (imports 3); removed: 0" in text
    assert "Outside the expected scope: nothing reported" in text


def test_findings_below_the_confidence_floor_are_explained(env):
    """enola counts a --fail-on finding only at its confidence floor (default 1): a
    heuristic finding is reported, the verdict stays clean, and the report says why."""
    heuristic = dict(DEAD, confidence=0.8)
    verdict = dict(
        CLEAN,
        policy={"fail_explainers": ["dead-code"], "min_confidence": 1, "warn_only": False},
        diff={"findings_new": [heuristic, dict(CYCLE, confidence=1)]},
    )
    text = env.cr.report(REVIEW, verdict, 0)
    assert "Status: clean" in text
    assert "(billing/invoice.py:6), confidence 0.8" in text
    assert (
        "1 new finding(s) of the --fail-on explainers did not count: enola's confidence in "
        "them (highest 0.8) is below the floor 1. Pass --min-confidence 0.8 to count them."
    ) in text
    # Without a --fail-on policy, or once the floor admits the finding, nothing to explain.
    assert "did not count" not in env.cr.report(REVIEW, dict(verdict, policy={}), 0)
    counted = dict(verdict, policy={"fail_explainers": ["dead-code"], "min_confidence": 0.8})
    assert "did not count" not in env.cr.report(REVIEW, counted, 0)


def test_the_script_passes_the_confidence_floor(env, script):
    env.server.on("POST", ANALYZE, (200, check_reply(CLEAN)))
    script.main(["main", "--fail-on", "dead-code", "--min-confidence", "0.8"])
    assert env.server.bodies(ANALYZE)[0]["params"] == {
        "base": "main",
        "reviewers": True,
        "fail_on": ["dead-code"],
        "min_confidence": 0.8,
    }


def test_changed_rule_files_get_a_prominent_line(env):
    review = {**REVIEW, "rule_files_changed": ["enola/constraints/layers.yaml"]}
    lines = env.cr.report(review, CLEAN, 0).splitlines()
    assert lines[2].startswith(
        "!! RULE FILES CHANGED by this change: enola/constraints/layers.yaml"
    )


def test_a_stored_review_says_when_the_graph_was_reloaded_since(env):
    env.server.on(
        "POST",
        RECALL,
        (200, code_rows(stored(CLEAN, current_graph_snapshot_id="sha256:bbb"))),
    )
    answer = env.cr.stored_review(str(env.repo), env.rt)
    review = answer["review"]
    assert "The code graph was reloaded since this review" in env.cr.report(
        review, review["verdict"], review["exit_code"]
    )
    # The repository's name is the query and the filter: free text would filter it out.
    body = env.server.bodies(RECALL)[0]
    assert body["query"] == "proj" and body["code_query"] == {"operation": "review", "repo": "proj"}
    assert body["scope"] == ["code"] and body["datasets"] == [env.state["dataset"]]


def test_a_declined_base_is_reported_as_not_comparable(env):
    verdict = {"status": "declined", "diff": {"comparability": {"reason": "different config"}}}
    assert "Status: DECLINED, the base is not comparable: different config" in env.cr.report(
        REVIEW, verdict, 3
    )


def test_the_default_base_is_the_remote_default_branch(env):
    env.server.on("POST", ANALYZE, (200, check_reply(CLEAN)))
    missing = run(env, base="")
    assert not missing["ok"] and missing["code"] == "no_base"
    assert "name the base ref" in missing["message"]
    assert env.server.bodies(ANALYZE) == []

    import subprocess

    subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk"],
        cwd=env.repo,
        check=True,
    )
    assert run(env, base="")["ok"]
    assert env.server.bodies(ANALYZE)[0]["params"] == {"base": "origin/trunk", "reviewers": True}


# -- A server that cannot do it: one clear line ----------------------------------


def assert_one_clear_line(answer, *fragments):
    assert not answer["ok"]
    message = answer["message"]
    assert "\n" not in message and "Traceback" not in message
    assert "needs a local Cognee server 1.6.11+ with a path-indexed repository" in message
    for fragment in fragments:
        assert fragment in message, message


def test_a_server_without_the_route_is_named_and_not_posted_to(env):
    env.server.on("GET", OPENAPI, (200, SPEC_WITHOUT_ROUTE))
    assert_one_clear_line(run(env), "no /api/v1/code/analyze route", env.server.url)
    assert env.server.bodies(ANALYZE) == []
    # The verdict is cached per server: the next run asks nothing at all.
    before = len(env.server.calls)
    run(env)
    assert len(env.server.calls) == before


def test_a_cloud_server_with_a_url_indexed_repository(env, monkeypatch):
    for path in env.cg._STATE_DIR.glob("*.json"):
        path.unlink()
    env.cg.save_repo_state(
        {
            "spec": "https://github.com/acme/proj",
            "spec_kind": "url",
            "repo_root": "",
            "dataset": "d",
        }
    )
    cloud = FakeServer("https://tenant.cognee.example")
    monkeypatch.setattr(env.ca, "_HTTPS_OPENER", SimpleNamespace(open=cloud))
    answer = env.cr.run_review(str(env.repo), "main", {}, cloud.rt)
    assert_one_clear_line(
        answer, "indexed from a git URL", "shallow clone", "(a remote server)", cloud.url
    )
    assert cloud.calls == []


def test_a_checkout_that_is_not_indexed(env, tmp_path):
    other = make_repo(tmp_path / "other")
    answer = env.cr.run_review(str(other), "main", {}, env.rt)
    assert_one_clear_line(answer, "not indexed by path", "cognee-index-repo.sh")
    assert env.server.calls == []


def test_the_local_path_gate_refusing_the_repository(env):
    env.server.on(
        "POST",
        ANALYZE,
        (
            403,
            {"detail": "Server-side paths are not accepted for network callers [IngestionError]"},
        ),
    )
    assert_one_clear_line(
        run(env), "refused the repository path (HTTP 403", "ACCEPT_LOCAL_FILE_PATH=true"
    )


@pytest.mark.parametrize(
    "code,fragment",
    [
        ("shallow_clone", "shallow clone, which has no git history"),
        ("not_indexed", "code graph is not loaded on the server yet"),
        ("repository_unavailable", "cannot find the repository's directory"),
        ("no_code_repository", "holds no code repository"),
    ],
)
def test_a_repository_the_server_cannot_analyse(env, code, fragment):
    env.server.on("POST", ANALYZE, (422, {"detail": "server detail", "code": code}))
    answer = run(env)
    assert_one_clear_line(answer, fragment, "server detail")
    assert answer["code"] == code


def test_other_failures_keep_the_servers_reason(env):
    env.server.on(
        "POST", ANALYZE, (422, {"detail": "enola check: --base nope: no such commit or ref"})
    )
    answer = run(env, base="nope")
    assert not answer["ok"] and "no such commit or ref" in answer["message"]
    env.server.on("POST", ANALYZE, (404, {"detail": "Dataset 'x' not found or not accessible."}))
    assert "no write permission" in run(env)["message"]
    env.server.on("POST", ANALYZE, ConnectionRefusedError("refused"))
    assert "is unreachable" in run(env)["message"]


def test_a_spec_that_cannot_be_read_does_not_block_the_review(env):
    env.server.on("GET", OPENAPI, socket.timeout("slow"))
    env.server.on("POST", ANALYZE, (200, check_reply(CLEAN)))
    assert run(env)["ok"]
    # Unknown is not cached: a route-less server is still told apart later.
    env.server.on("GET", OPENAPI, (200, SPEC_WITHOUT_ROUTE))
    assert not run(env)["ok"]


# -- The script ------------------------------------------------------------------


@pytest.fixture
def script(env, suite, hook_module, monkeypatch):
    module = hook_module(suite, "cognee-review.py")
    monkeypatch.setattr(module._code_analysis, "_HTTPS_OPENER", SimpleNamespace(open=env.server))
    monkeypatch.setattr(module._code_analysis, "runtime", lambda: env.rt)
    monkeypatch.chdir(env.repo)
    return module


def test_the_script_exits_with_the_verdict(env, script, capsys):
    env.server.on("POST", ANALYZE, (200, check_reply(REGRESSION, 1)))
    assert script.main(["main", "--fail-on", "cycles,layers", "--max-spillover", "0"]) == 1
    assert "Status: REGRESSION" in capsys.readouterr().out
    assert env.server.bodies(ANALYZE)[0]["params"] == {
        "base": "main",
        "reviewers": True,
        "fail_on": ["cycles", "layers"],
        "max_spillover": 0,
    }
    env.server.on("POST", ANALYZE, (200, check_reply(CLEAN)))
    assert script.main(["main", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["output"]["status"] == "clean"


def test_the_script_asks_for_reviewers_and_prints_them(env, script, capsys):
    env.server.on("POST", ANALYZE, (200, check_reply(dict(CLEAN, reviewers=REVIEWERS))))
    assert script.main(["main", "--author", "Dave", "--reviewer-window", "200", "--no-where"]) == 0
    assert env.server.bodies(ANALYZE)[0]["params"] == {
        "base": "main",
        "reviewers": True,
        "author": "Dave",
        "reviewer_window": 200,
    }
    assert capsys.readouterr().out.splitlines()[-1] == (
        "  - Bob: wrote 97% of layersgate/storage, Dave wrote 3%"
    )


def test_the_script_prints_one_line_and_exits_2_when_it_cannot_run(env, script, capsys):
    env.server.on("GET", OPENAPI, (200, SPEC_WITHOUT_ROUTE))
    assert script.main(["main"]) == 2
    out = capsys.readouterr().out.strip()
    assert out.count("\n") == 0 and out.startswith("Cognee review needs a local Cognee server")
    assert script.main(["--bogus"]) == 2


def test_the_script_prints_the_stored_verdict(env, script, capsys):
    env.server.on("POST", RECALL, (200, code_rows(stored(REGRESSION, 1))))
    assert script.main(["--stored"]) == 0
    assert "Status: REGRESSION" in capsys.readouterr().out
    env.server.on("POST", RECALL, (200, code_rows({"operation": "review", "reviews": []})))
    assert script.main(["--stored"]) == 0
    assert "no stored verdict" in capsys.readouterr().out
    env.server.on("POST", RECALL, (422, {"detail": "Unsupported", "code": "unknown_operation"}))
    assert script.main(["--stored"]) == 2
    assert "no review CODE operation" in capsys.readouterr().out


# -- The next prompt ---------------------------------------------------------------


def reviewed(env, verdict, exit_code=0, **review):
    """A review the script ran: the marker is pending and the verdict is stored."""
    env.server.on("POST", ANALYZE, (200, check_reply(verdict, exit_code, **review)))
    assert run(env)["ok"]
    env.server.on("POST", RECALL, (200, code_rows(stored(verdict, exit_code, **review))))
    env.server.calls.clear()


def notice(env, **kwargs):
    return env.cr.prompt_notice(str(env.repo), lambda: env.rt, **kwargs)


def test_no_review_costs_no_request(env):
    assert notice(env) == ("", None)
    assert env.server.calls == []


def test_a_checkout_that_is_not_indexed_costs_nothing(env, tmp_path):
    other = make_repo(tmp_path / "other")
    assert env.cr.prompt_notice(str(other), lambda: env.rt) == ("", None)
    assert env.server.calls == []


def test_a_regression_is_shown_once_per_stored_verdict(env):
    reviewed(env, REGRESSION, 1)
    text, mark_shown = notice(env)
    # A failing verdict opens with a line no reader takes for a routine notice.
    assert text.splitlines()[0] == (
        "!! Cognee code review FAILED: proj against main (stored verdict, reviewed "
        "2026-11-26T17:17:25): REGRESSION, 1 other failing finding(s), 1 scope limit(s) exceeded"
    )
    assert "- [cycles] Cyclic dependency detected (2 modules)" in text
    assert "- 1 package(s) reached outside the declared scope (over the limit)" in text
    assert len(text) <= env.cr.NOTICE_MAX_CHARS
    # Not marked until it was printed: a block that did not fit is offered again.
    assert notice(env)[0] == text
    mark_shown()
    env.server.calls.clear()
    assert notice(env) == ("", None)
    assert env.server.calls == []

    # A new review of the same repository is a new verdict.
    reviewed(env, REGRESSION, 1, reviewed_at="2026-11-27T09:00:00+00:00")
    assert "reviewed 2026-11-27T09:00:00" in notice(env)[0]


def test_a_broken_declared_rule_opens_the_notice_and_is_named(env):
    reviewed(env, dict(BROKEN_RULE, reviewers=REVIEWERS), 1)
    text, _ = notice(env)
    assert text.splitlines() == [
        "!! Cognee code review FAILED: proj against main (stored verdict, reviewed "
        "2026-11-26T17:17:25): REGRESSION, 1 declared rule violation(s) "
        "(fail-on constraints,layers,intent)",
        "- [constraints] Constraint storage-sends-nothing violated: layersgate/storage -> "
        "layersgate/notify -> layersgate/notify via imports (storage/storage.go:3), confidence 1",
        "Full report: cognee-review.sh --stored (the cognee-architecture skill).",
        "Suggested reviewers: Bob (layersgate/storage)",
    ]


def test_failing_findings_past_the_listed_ones_are_counted(env):
    failures = [dict(RULE_BREACH, title="Constraint rule-%d violated" % n) for n in range(6)]
    reviewed(env, dict(BROKEN_RULE, failures=failures), 1)
    lines = notice(env)[0].splitlines()
    assert "REGRESSION, 6 declared rule violation(s)" in lines[0]
    assert lines[4].startswith("- [constraints] Constraint rule-3 violated")
    assert lines[5] == "- (2 more failing finding(s))"


def test_a_manual_clean_review_does_not_show_reviewers_again(env):
    """The script printed them; only an automatic review's are news at the next prompt."""
    reviewed(env, dict(CLEAN, reviewers=REVIEWERS))
    assert notice(env) == ("", None)


def test_changed_rule_files_are_shown_without_a_regression(env):
    reviewed(env, CLEAN, rule_files_changed=["enola-intent.yaml"])
    text, mark_shown = notice(env)
    assert "REGRESSION" not in text
    assert "Rule files changed by the change itself: enola-intent.yaml" in text
    assert callable(mark_shown)


def test_a_clean_review_shows_nothing_and_is_settled(env):
    reviewed(env, CLEAN)
    assert notice(env) == ("", None)
    env.server.calls.clear()
    assert notice(env) == ("", None)
    assert env.server.calls == []


def test_a_server_without_the_operation_is_skipped_silently_and_remembered(env):
    reviewed(env, REGRESSION, 1)
    env.server.on(
        "POST", RECALL, (422, {"detail": "Unsupported CODE operation", "code": "unknown_operation"})
    )
    assert notice(env) == ("", None)
    assert len(env.server.calls) == 1
    # Even a later review does not ask this server for an hour.
    env.server.on("POST", ANALYZE, (200, check_reply(REGRESSION, 1)))
    assert run(env)["ok"]
    env.server.calls.clear()
    assert notice(env) == ("", None)
    assert env.server.calls == []


def test_the_read_is_bounded_and_given_up_after_three_prompts(env):
    reviewed(env, REGRESSION, 1)

    def slow(body):
        time.sleep(0.6)
        return 200, code_rows(stored(REGRESSION, 1))

    env.server.on("POST", RECALL, slow)
    for _ in range(env.cr.NOTICE_MAX_ATTEMPTS):
        started = time.monotonic()
        assert notice(env, timeout=0.1) == ("", None)
        assert time.monotonic() - started < 0.5
    env.server.calls.clear()
    assert notice(env, timeout=0.1) == ("", None)
    assert env.server.calls == []


# -- The prompt hook ---------------------------------------------------------------


@pytest.fixture
def hook(env, suite, hook_module, monkeypatch):
    module = hook_module(suite, "session-context-lookup.py")
    # hook_module reloads the plugin's modules: bind the fresh copies to the server.
    import _code_analysis
    import _code_graph

    monkeypatch.setattr(_code_analysis, "_HTTPS_OPENER", SimpleNamespace(open=env.server))
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    index_by_path(_code_graph, env.repo)
    env.ca, env.cr = _code_analysis, __import__("_code_review")
    monkeypatch.setenv("COGNEE_BASE_URL", env.server.url)
    return module


def test_the_hook_puts_the_block_in_front_of_the_recall_context(env, hook):
    reviewed(env, REGRESSION, 1)
    recall = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": "Cognee memory: recall 1 memory",
        }
    }
    merged = hook._with_review_notice(recall, str(env.repo))
    context = merged["hookSpecificOutput"]["additionalContext"]
    assert context.startswith("!! Cognee code review FAILED: proj against main")
    assert context.endswith("\n\nCognee memory: recall 1 memory")
    # The first line is also what the user sees.
    assert merged["systemMessage"].startswith("!! Cognee code review FAILED: proj")
    # Shown: the next prompt gets the recall output untouched.
    assert hook._with_review_notice(recall, str(env.repo)) is recall


def test_the_hook_shows_the_block_when_recall_printed_nothing(env, hook):
    reviewed(env, REGRESSION, 1)
    merged = hook._with_review_notice(None, str(env.repo))
    assert merged["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "REGRESSION" in merged["hookSpecificOutput"]["additionalContext"]


def test_the_notice_comes_before_recall_when_both_do_not_fit(env, hook, monkeypatch):
    """Recalled context that fills the injection budget must not push the notice out:
    it is cut at a line to make room, and the cut is said."""
    reviewed(env, REGRESSION, 1)
    recall_lines = ["memory line %03d " % n + "x" * 60 for n in range(40)]
    full = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": "\n".join(recall_lines),
        }
    }
    logged = []
    monkeypatch.setattr(hook, "hook_log", lambda event, detail=None: logged.append((event, detail)))
    monkeypatch.setenv("COGNEE_INJECT_MAX_CHARS", "2000")

    merged = hook._with_review_notice(full, str(env.repo))

    assert len(json.dumps(merged)) + 1 <= 2000
    context = merged["hookSpecificOutput"]["additionalContext"]
    assert context.startswith("!! Cognee code review FAILED: proj")
    assert "REGRESSION" in context
    # Whole lines of recall are kept from the start, then the cut is named.
    assert "memory line 000 " in context and "memory line 039 " not in context
    assert context.endswith("(recalled memory was cut here to fit the code review notice)")
    ((event, detail),) = logged
    assert event == "code_review_notice_shown" and detail["recall_chars_cut"] > 0
    # Shown once: the next prompt gets its recall whole.
    assert hook._with_review_notice(full, str(env.repo)) is full


def test_a_notice_that_does_not_fit_alone_waits_for_the_next_prompt(env, hook, monkeypatch):
    reviewed(env, REGRESSION, 1)
    full = {
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "x" * 90}
    }
    # The setting cannot go below 1024, which the notice fits: bound the hook itself.
    limit = {"chars": 120}
    monkeypatch.setattr(hook, "injection_limit", lambda: limit["chars"])
    assert hook._with_review_notice(full, str(env.repo)) is full
    limit["chars"] = 9000
    assert "REGRESSION" in json.dumps(hook._with_review_notice(full, str(env.repo)))


def test_the_hook_survives_a_broken_review_module(env, hook, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(env.cr, "prompt_notice", boom)
    output = {"hookSpecificOutput": {"additionalContext": "kept"}}
    assert hook._with_review_notice(output, str(env.repo)) is output
    assert os.path.isdir(env.repo)


# -- Where to look -----------------------------------------------------------------

RECORDED = json.loads(
    (Path(__file__).resolve().parents[2] / "fixtures" / "code_search_native.json").read_text(
        encoding="utf-8"
    )
)


def recorded_where(repo: str = "proj") -> dict:
    """``where_to_look`` as a real server answered it (cognee f2b6de507, enola
    0.5.4) for the change of the fixture's repository, under this checkout's name."""
    return json.loads(
        json.dumps(RECORDED["review"]["where_to_look"]).replace('"shop"', '"%s"' % repo)
    )


def changed(name: str, line: int, dependents: int = 0, direct: int = 0, **extra) -> dict:
    """A changed symbol as the ``review`` operation returns it."""
    return {
        "id": (name.encode().hex() + "0" * 32)[:32],
        "repo": "proj",
        "file": "pricing.py",
        "name": "pricing." + name,
        "kind": "function",
        "symbol_kind": "function",
        "line": line,
        "end_line": line + 2,
        "node_id": "node-" + name,
        "changed_lines": 1,
        "name_shared_by": 0,
        "dependents": dependents,
        "direct_dependents": direct,
        "findings": [],
        **extra,
    }


def place(symbol: dict, **extra) -> dict:
    return {
        "symbol": symbol["name"],
        "repo": symbol["repo"],
        "file": symbol["file"],
        "line": symbol["line"],
        "changed": True,
        "removed": False,
        "dependents": symbol["dependents"],
        "direct_dependents": symbol["direct_dependents"],
        "findings": symbol["findings"],
        **extra,
    }


def other_place(name: str, line, repo: str = "proj", **extra) -> dict:
    """A place that is no changed symbol: a finding names it, or the change removed it."""
    return {
        "symbol": name,
        "repo": repo,
        "file": "pricing.py",
        "line": line,
        "changed": False,
        "removed": False,
        "dependents": None,
        "direct_dependents": None,
        "findings": [],
        **extra,
    }


def where_reply(symbols: list, others=(), not_determined=()) -> dict:
    """The server's ``where_to_look``: the changed symbols with a dependent or a
    finding are places, most depended-on first, then ``others``."""
    places = [place(s) for s in symbols if s["dependents"] or s["findings"]]
    places.sort(key=lambda p: (-p["dependents"], -p["direct_dependents"], -len(p["findings"])))
    return {
        "max_depth": 3,
        "changed_symbols": symbols,
        "places": [*places, *others],
        "files_without_symbols": [],
        "not_determined": list(not_determined),
    }


#: Seven changed symbols; five have dependents.
SYMBOLS = [
    changed("tiny", 10),
    changed("line_total", 20, 2, 1),
    changed("total", 30, 4, 3),
    changed("discount", 40),
    changed("tax", 50, 4, 1),
    changed("fmt", 60, 1, 1),
    changed("nit", 70),
]


def analysis_reply(output, exit_code: int = 0) -> dict:
    return {"analysis": "x", "exit_code": exit_code, "output": output, "review": None}


@pytest.fixture
def looking(env, monkeypatch):
    """A change in the checkout's working tree and a server that answers the
    ``review`` search (``env.where`` is its ``where_to_look``, ``env.recall`` a
    reply that replaces it) and the analyses (``env.answers[analysis]``)."""
    (env.repo / "pricing.py").write_text("def line_total(price, qty):\n    return 0\n")
    env.review = dict(
        REVIEW, base_commit=env.cg._run_git(["rev-parse", "HEAD"], str(env.repo)).strip()
    )
    env.where = where_reply(json.loads(json.dumps(SYMBOLS)))
    env.recall = None
    env.answers = {
        "touched": lambda p: (
            200,
            analysis_reply(
                {
                    "ranking": [
                        {"id": SYMBOLS[4]["id"], "name": "pricing.tax", "count": 2},
                        {"id": SYMBOLS[0]["id"], "name": "pricing.tiny", "count": 1},
                    ]
                }
            ),
        ),
    }

    def answer(body):
        reply = env.answers[body["analysis"]]
        return reply(body["params"]) if callable(reply) else reply

    def recall(body):
        if env.recall is not None:
            return env.recall(body) if callable(env.recall) else env.recall
        raw = dict(stored(CLEAN))
        if "diff" in body["code_query"]:
            raw["where_to_look"] = env.where
        return 200, code_rows(raw)

    env.server.on("POST", ANALYZE, answer)
    env.server.on("POST", RECALL, recall)
    env.refreshed = []
    monkeypatch.setattr(env.cr, "_refresh_graph", lambda *a, **k: env.refreshed.append(1) or "")
    return env


def look(env, verdict=CLEAN, **kwargs) -> dict:
    return env.cr.where_to_look(env.state, env.rt, env.review, verdict, **kwargs)


def asked(env) -> list:
    """The server calls in order: an analysis by name, a CODE operation as ``code:<name>``."""
    return [
        body["analysis"] if path == ANALYZE else "code:" + body["code_query"]["operation"]
        for _method, path, body in env.server.calls
        if path in (ANALYZE, RECALL)
    ]


def test_where_to_look_is_one_review_search_with_the_diff_and_the_fix_history(looking):
    env = looking
    where = look(env)
    assert asked(env) == ["code:review", "touched"]
    search = env.server.bodies(RECALL)[0]
    assert search["datasets"] == [env.state["dataset"]] and search["scope"] == ["code"]
    assert search["code_query"]["operation"] == "review"
    # The checkout's own repository, by the name the server gives it.
    assert search["code_query"]["repo"] == "proj"
    assert "+    return 0" in search["code_query"]["diff"]
    assert env.server.bodies(ANALYZE)[0]["params"] == {
        "rev": env.review["base_commit"],
        "subject": env.cr.FIX_SUBJECT,
        "top": 0,
    }
    assert len(where["changed_symbols"]) == 7
    assert env.cr.where_lines(where) == [
        "Where to look:",
        "  1. pricing.total (pricing.py:30): 4 symbol(s) depend on it (3 directly)",
        "  2. pricing.tax (pricing.py:50): 4 symbol(s) depend on it (1 directly); "
        "changed by 2 fix commit(s) before",
        "  3. pricing.line_total (pricing.py:20): 2 symbol(s) depend on it (1 directly)",
        "  4. pricing.fmt (pricing.py:60): 1 symbol(s) depend on it (1 directly)",
        # Nothing depends on it, so the server lists no place, but a fix changed it before.
        "  5. pricing.tiny (pricing.py:10): changed by 1 fix commit(s) before",
    ]
    # pricing.discount and pricing.nit: nothing depends on them, no fix: not places.
    assert len(where["places"]) == 5 and where["unavailable"] == []


def test_a_real_servers_answer_is_rendered(looking):
    """What cognee f2b6de507 answered for the fixture's change (enola 0.5.4)."""
    env = looking
    env.where = recorded_where()
    env.answers["touched"] = (200, analysis_reply({"ranking": []}))
    assert env.cr.where_lines(look(env)) == [
        "Where to look:",
        "  1. app/util.normalize (app/util.py:1): 7 symbol(s) depend on it (1 directly)",
        "  2. app/service.price_order (app/service.py:12): 5 symbol(s) depend on it (3 directly)",
        "  3. app/api.get_order (app/api.py:9): 1 symbol(s) depend on it (1 directly)",
        "  4. app/util.fresh (app/util.py:9): new finding [dead-code]",
        "  5. app/service.orphan (app/service.py:18): removed by this change; "
        "check what still refers to it",
        "Removed symbols: app/service.orphan",
        # web.format is changed and has no place: the graph cannot count what uses it.
        "Not available: references of web.format: 1 other symbol(s) of this repository are "
        "named the same; a reference enola could not tie to one of them is not in the graph, "
        "so its dependents, tests, endpoints and flows may be incomplete",
    ]


def test_a_dataset_with_a_repository_of_a_longer_name_answers_for_this_one_only(looking):
    """The server matches ``repo`` as a substring: ``proj`` also selects ``proj-origin``."""
    env = looking
    twins = json.loads(json.dumps(SYMBOLS[1:3]))
    theirs = [dict(s, repo="proj-origin", dependents=9, direct_dependents=9) for s in twins]
    env.where = where_reply(
        [*twins, *theirs],
        others=[other_place("pricing.gone", 80, repo="proj-origin", removed=True)],
        not_determined=[
            {"what": "references", "symbol": "pricing.x", "repo": "proj-origin", "reason": "r"}
        ],
    )
    env.answers["touched"] = (200, analysis_reply({"ranking": []}))
    where = look(env)
    assert {s["repo"] for s in where["changed_symbols"]} == {"proj"}
    assert env.cr.where_lines(where) == [
        "Where to look:",
        "  1. pricing.total (pricing.py:30): 4 symbol(s) depend on it (3 directly)",
        "  2. pricing.line_total (pricing.py:20): 2 symbol(s) depend on it (1 directly)",
    ]


def test_a_name_other_symbols_share_is_said_not_counted_as_certain(looking):
    """The graph holds no reference enola could not tie to one of several same-named symbols."""
    env = looking
    one = changed("helper", 4, 4, 3, name_shared_by=1)
    note = {
        "what": "references",
        "symbol": "pricing.helper",
        "repo": "proj",
        "file": "pricing.py",
        "reason": "1 other symbol(s) of this repository are named the same",
    }
    env.where = where_reply([one], not_determined=[note])
    env.answers["touched"] = (200, analysis_reply({"ranking": []}))
    assert env.cr.where_lines(look(env)) == [
        "Where to look:",
        "  1. pricing.helper (pricing.py:4): 4 symbol(s) depend on it (3 directly; "
        "1 other symbol(s) share its name, so the count may be incomplete)",
        "Not available: references of pricing.helper: 1 other symbol(s) of this repository "
        "are named the same",
    ]


def test_findings_removed_symbols_and_the_scope(looking):
    env = looking
    cycle = {"list": "failures", "index": 0, "source": "cycles", "title": CYCLE["title"]}
    again = dict(cycle, list="findings_new")
    dead = {"list": "findings_new", "index": 1, "source": "dead-code", "title": "Dead code"}
    symbols = json.loads(json.dumps(SYMBOLS[1:3]))
    symbols[1]["findings"] = [cycle, again]
    env.where = where_reply(
        symbols,
        others=[
            other_place("pricing.unused", 70, findings=[dead]),
            other_place("pricing.legacy", 80, removed=True),
        ],
    )
    env.answers["touched"] = (200, analysis_reply({"ranking": []}))
    verdict = dict(REGRESSION, diff={"findings_resolved": [DEAD]})
    where = look(env, verdict, target="pricing")
    assert env.cr.where_lines(where) == [
        "Where to look:",
        "  1. pricing.total (pricing.py:30): 4 symbol(s) depend on it (3 directly); "
        "new finding [cycles]",
        "  2. pricing.line_total (pricing.py:20): 2 symbol(s) depend on it (1 directly)",
        "  3. pricing.unused (pricing.py:70): new finding [dead-code]",
        "  4. pricing.legacy (pricing.py:80): removed by this change; "
        "check what still refers to it",
        "Resolved findings: 1",
        "  - [dead-code] Dead code candidate: function billing/invoice.unused_helper "
        "(billing/invoice.py:6)",
        "Removed symbols: pricing.legacy",
        "Reached outside pricing: 1 package(s) reached outside the declared scope (over the limit)",
    ]
    # Without --target the verdict's scope line is the report's own, not repeated here.
    assert not any(
        line.startswith("Reached outside") for line in env.cr.where_lines(look(env, verdict))
    )


def test_at_most_five_places_are_shown_and_the_rest_is_counted(looking):
    """The server lists every place; the report and the notice keep five."""
    env = looking
    many = [changed(f"f{n}", n + 1, 1, 1) for n in range(5)]
    gone = [other_place(f"pricing.gone{n}", None, removed=True) for n in (1, 2)]
    env.where = where_reply(many, others=gone)
    env.answers["touched"] = (200, analysis_reply({"ranking": []}))
    where = look(env)
    lines = env.cr.where_lines(where)
    assert len(where["places"]) == 7 and env.cr.MAX_PLACES == 5
    assert len(env.cr.place_lines(where)) == 5
    assert [line for line in lines if line.startswith("  ")][-1] == (
        "  (2 more place(s) had a reason; --json lists all the pieces)"
    )
    # Both removed symbols are named although their places were cut.
    assert "Removed symbols: pricing.gone1, pricing.gone2" in lines
    env.cr.note_where(str(env.repo), REVIEW, where)
    assert len(env.ca.read_json(env.cr._marker_path(str(env.repo)))["where"]) == 5


def test_nothing_to_look_at_says_so(looking):
    env = looking
    env.where = where_reply([changed("a", 1), changed("b", 9)])
    env.answers["touched"] = (200, analysis_reply({"ranking": []}))
    where = look(env)
    assert where["places"] == [] and where["unavailable"] == []
    assert env.cr.where_lines(where)[1].startswith("  nothing stands out: 2 changed symbol(s)")


def test_a_failing_search_costs_one_line_and_asks_nothing_more(looking):
    env = looking
    env.recall = (500, {"detail": "graph unavailable"})
    where = look(env)
    assert asked(env) == ["code:review"]
    assert env.cr.where_lines(where)[1:] == [
        "  nothing stands out: 0 changed symbol(s), none with dependents, earlier fixes, "
        "a new finding or removed",
        "Not available: changed symbols: HTTP 500: graph unavailable",
    ]


def test_a_failing_fix_history_costs_one_line_and_nothing_else(looking):
    env = looking
    env.answers["touched"] = (500, {"detail": "enola crashed"})
    lines = env.cr.where_lines(look(env))
    assert asked(env) == ["code:review", "touched"]
    assert [text for text in lines if text.startswith("Not available")] == [
        "Not available: fix history: Cognee review: the server could not run touched "
        "(HTTP 500): enola crashed"
    ]
    # The server's order is still there.
    assert lines[1].startswith("  1. pricing.total (pricing.py:30): 4 symbol(s)")
    assert "fix commit" not in "\n".join(lines)


def test_a_server_whose_review_search_takes_no_change_says_it_needs_a_newer_one(looking):
    """An older server ignores the diff and answers the stored verdicts only."""
    env = looking
    env.recall = (200, code_rows(stored(CLEAN)))
    where = look(env)
    assert asked(env) == ["code:review"]  # no chain of analyses in its place
    assert where["places"] == []
    assert where["unavailable"] == [
        "where to look: Cognee review needs a newer Cognee server: this one has no "
        "`where_to_look` in its review CODE operation. Connected to http://127.0.0.1:1."
    ]


def test_the_two_calls_share_one_time_budget(looking):
    env = looking
    where = look(env, budget=0.0)
    assert asked(env) == []  # no time left: nothing is asked, the verdict stands
    assert where["places"] == []
    assert where["unavailable"] == ["changed symbols: no time left in the review's budget"]

    def slow(body):
        time.sleep(0.3)
        return 200, code_rows({**stored(CLEAN), "where_to_look": env.where})

    env.recall = slow
    where = look(env, budget=0.2)
    assert asked(env) == ["code:review"]  # the budget ran out during it: no fix history
    assert where["unavailable"] == ["fix history: no time left in the review's budget"]
    assert len(where["places"]) == 4


def test_the_graph_is_refreshed_before_the_review_when_asked(looking):
    """Before, so the stored verdict and the places read after it describe one graph."""
    env = looking
    order: list = []
    env.answers["check"] = lambda p: order.append("check") or (200, check_reply(CLEAN))
    env.cr._refresh_graph = lambda *a, **k: order.append("refresh") or ""
    assert env.cr.run_review(str(env.repo), "main", {}, env.rt)["graph_lag"] == ""
    assert order == ["check"]
    order.clear()
    env.cr._refresh_graph = lambda *a, **k: order.append("refresh") or "unreachable"
    answer = env.cr.run_review(str(env.repo), "main", {}, env.rt, refresh=True)
    assert order == ["refresh", "check"]
    assert answer["ok"] and answer["graph_lag"] == "unreachable"


def test_a_graph_that_could_not_be_refreshed_is_said(looking):
    env = looking
    where = look(env, graph_lag="unreachable")
    assert where["unavailable"] == [
        "code graph refresh: unreachable; symbols are read from the graph as last indexed"
    ]
    assert len(where["places"]) == 5


def test_no_diff_against_the_merge_base_asks_nothing(looking):
    env = looking
    env.cg._run_git(["checkout", "--", "pricing.py"], str(env.repo))
    where = look(env)
    assert asked(env) == []
    assert where["unavailable"][0].startswith("changed symbols: git shows no diff")


def test_the_snapshot_enola_writes_into_the_repository_is_not_in_the_diff(looking):
    env = looking
    (env.repo / ".enola").mkdir()
    (env.repo / ".enola" / "facts.jsonl").write_text("{}\n", encoding="utf-8")
    env.cg._run_git(["add", "-N", ".enola"], str(env.repo))
    look(env)
    diff = env.server.bodies(RECALL)[0]["code_query"]["diff"]
    assert "pricing.py" in diff and ".enola" not in diff


def test_the_script_prints_where_to_look_after_the_verdict(looking, script, capsys, monkeypatch):
    env = looking
    # ``script`` loaded the modules again: the refresh of its own copy is the one to fake.
    monkeypatch.setattr(script._code_review, "_refresh_graph", lambda *a, **k: "")
    env.answers["check"] = (200, check_reply(CLEAN, base_commit=env.review["base_commit"]))
    assert script.main(["main"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Cognee review: proj against main")
    report_end = out.index("Outside the expected scope: nothing reported")
    assert out[report_end + 1] == "Where to look:"
    assert out[report_end + 2].startswith("  1. pricing.total (pricing.py:30)")
    # The verdict is stored before the search that reads its findings.
    assert asked(env) == ["check", "code:review", "touched"]

    assert script.main(["main", "--json"]) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply["output"] == CLEAN
    where = reply["where_to_look"]
    assert [place["symbol"] for place in where["places"]][:2] == ["pricing.total", "pricing.tax"]
    assert where["places"][0] == {
        **place(SYMBOLS[2]),
        "reasons": ["4 symbol(s) depend on it (3 directly)"],
    }
    assert {"changed_symbols", "resolved_findings", "outside_scope", "unavailable"} <= set(where)

    env.server.calls.clear()
    assert script.main(["main", "--no-where"]) == 0
    assert "Where to look" not in capsys.readouterr().out
    assert asked(env) == ["check"]


def test_a_declined_review_asks_for_nothing_more(looking, script, capsys):
    env = looking
    declined = dict(CLEAN, diff={"comparability": {"comparable": False, "reason": "no history"}})
    env.answers["check"] = (200, check_reply(declined, 3))
    assert script.main(["main"]) == 3
    assert "Where to look" not in capsys.readouterr().out
    assert asked(env) == ["check"]


def test_a_manual_review_leaves_no_places_for_the_notice(looking):
    """Only the automatic review's places go to the next prompt; a later verdict drops them."""
    env = looking
    env.answers["check"] = (200, check_reply(CLEAN))
    assert run(env)["ok"]
    env.cr.note_where(
        str(env.repo),
        REVIEW,
        {
            "places": [
                {
                    "symbol": "a.b",
                    "file": "a.py",
                    "line": 3,
                    "reasons": ["2 symbol(s) depend on it (1 directly)"],
                }
            ]
        },
    )
    env.server.on("POST", RECALL, (200, code_rows(stored(CLEAN))))
    text, _ = notice(env)
    assert text.endswith("Where to look:\n- a.b (a.py:3): 2 symbol(s) depend on it (1 directly)")
    # A new review of the repository: the places were another verdict's.
    env.answers["check"] = (200, check_reply(CLEAN, reviewed_at="2026-11-28T09:00:00+00:00"))
    assert run(env)["ok"]
    env.server.on(
        "POST", RECALL, (200, code_rows(stored(CLEAN, reviewed_at="2026-11-28T09:00:00+00:00")))
    )
    assert notice(env) == ("", None)


def test_a_regression_notice_carries_the_places_too(looking):
    env = looking
    env.answers["check"] = (200, check_reply(REGRESSION, 1))
    assert run(env)["ok"]
    env.cr.note_where(
        str(env.repo),
        REVIEW,
        {"places": [{"symbol": "a.b", "file": "", "reasons": ["new finding [cycles]"]}]},
    )
    env.server.on("POST", RECALL, (200, code_rows(stored(REGRESSION, 1))))
    text, _ = notice(env)
    assert ": REGRESSION" in text.splitlines()[0]
    assert text.endswith("Where to look:\n- a.b: new finding [cycles]")


# -- Areas, blind spots and the report file -----------------------------------------

DRAWN = RECORDED["change_diagrams"]


def drawn_where(repo: str = "proj") -> dict:
    """``where_to_look`` of a server that groups dependents by area and reports
    blind spots (``change_diagrams`` of the fixture: cognee 5162989a9, enola
    0.5.4), under this checkout's name."""
    return json.loads(json.dumps(DRAWN["review"]["where_to_look"]).replace('"shop', '"%s' % repo))


def test_a_place_names_the_areas_its_dependents_are_in(looking):
    env = looking
    env.where = drawn_where()
    env.answers["touched"] = (200, analysis_reply({"ranking": []}))
    where = look(env)
    assert env.cr.where_lines(where)[:3] == [
        "Where to look:",
        # The first directory of each dependent's file; (root) is the top level.
        "  1. app/util.clean (app/util.py:1): 9 symbol(s) depend on it (2 directly) "
        "across 3 area(s): app 7, (root) 1, tests 1",
        "  2. app/util.reload (app/util.py:9): new finding [constraints]; new finding [dead-code]",
    ]
    assert where["impact"]["dependents_by"]["area"] == {"proj": 1, "proj/app": 6, "proj/tests": 1}


def test_more_areas_than_a_line_names_are_counted(env):
    report = env.cr._code_report
    grouping = {"area": {"proj/a": 5, "proj/b": 4, "proj/c": 3, "proj/d": 2, "proj/e": 1, "lib": 1}}
    assert report.area_text(grouping, "proj") == "across 6 area(s): a 5, b 4, c 3, d 2, +2 more"
    # Another repository's area keeps its full name; a server without the grouping adds nothing.
    assert report.area_text({"area": {"lib/core": 2, "proj": 1}}, "proj") == (
        "across 2 area(s): lib/core 2, (root) 1"
    )
    assert report.area_text(None, "proj") == "" and report.area_text({"area": {}}, "proj") == ""


def test_blind_spots_are_a_section_of_the_report(looking):
    env = looking
    env.where = drawn_where()
    env.answers["touched"] = (200, analysis_reply({"ranking": []}))
    lines = env.cr.where_lines(look(env))
    start = lines.index(
        "Blind spots (what the code graph did not see, so an empty answer is not proof):"
    )
    assert lines[start + 1 :] == [
        "  - proj: enola parsed 5 of 7 source file(s), 2 not (claimed by python, no facts "
        "emitted: 1; no extractor for .zig: 1)",
        "  - proj: relations to a target the graph has no fact for (a package outside the "
        "repository, or code that was not parsed): 5 imports, 1 calls",
        "  - native/fast.zig has no symbols in the graph because enola did not parse it: "
        "enola has no extractor for .zig files (1 in this repository).",
    ]


def test_a_repository_the_graph_saw_whole_has_no_blind_spot_section(looking):
    env = looking
    env.where["blind_spots"] = {"repositories": [], "files": []}
    assert not any(line.startswith("Blind spots") for line in env.cr.where_lines(look(env)))
    # Another repository's blind spots are not this one's.
    env.where["blind_spots"] = drawn_where("other")["blind_spots"]
    assert not any(line.startswith("Blind spots") for line in env.cr.where_lines(look(env)))
    assert env.cr._code_report.blind_spot_notice(look(env)["blind_spots"]) == ""


def test_every_kind_of_blind_spot_has_a_line(env):
    report = env.cr._code_report
    spots = {
        "repositories": [
            {
                "repo": "proj",
                "parse_errors": 2,
                "relations": {
                    "ambiguous": {"calls": 3},
                    "ambiguous_kept": {"calls": 1},
                    "malformed": 4,
                },
                "cross_repo": {"coverage_gaps": 1, "unresolved_edges": 5},
                "extraction": [
                    {"name": "ruby:calls", "unresolved_calls": 7, "parsed_with_errors": ["a.rb"]}
                ],
            },
            {"repo": "old", "not_recorded": ["quality", "relations"]},
        ],
        "files": [
            {"file": "f%d.zig" % index, "statement": "f%d.zig was not parsed." % index}
            for index in range(10)
        ],
    }
    assert report.blind_spot_lines(spots)[1:] == [
        "  - proj: 2 parse error(s)",
        "  - proj: relations left out because several facts carry the target's name: 3 calls",
        "  - proj: relations kept for each of several same-named symbols, marked ambiguous: "
        "1 calls",
        "  - proj: 4 relation(s) enola wrote that could not be read",
        "  - proj: across repositories: 1 coverage gap(s), 5 unresolved edge(s)",
        "  - proj: extractor ruby:calls: 7 unresolved_calls; 1 file(s) read only in part",
        "  - old: not recorded at the last index, so unknown (index again to have it): "
        "quality, relations",
        *["  - f%d.zig was not parsed." % index for index in range(8)],
        "  (2 more changed file(s) not parsed; --json lists all)",
    ]
    assert report.blind_spot_notice(spots) == (
        "Blind spots of the code graph: 10 changed file(s) not parsed (f0.zig, f1.zig, +8 "
        "more); 3 relation(s) not resolved; extraction quality not recorded for 1 "
        "repository(ies). The report lists them."
    )
    assert report.blind_spot_lines({}) == [] and report.blind_spot_lines(None) == []


@pytest.fixture
def drawing(looking, script, monkeypatch):
    """A server that draws: its ``capabilities`` list the views, its ``review``
    answers with the fixture's diagram for the view asked."""
    env = looking
    monkeypatch.setattr(script._code_review, "_refresh_graph", lambda *a, **k: "")
    env.answers["check"] = (200, check_reply(CLEAN, base_commit=env.review["base_commit"]))
    env.where = drawn_where()
    env.draws = True

    def recall(body):
        query = body["code_query"]
        if query["operation"] == "capabilities":
            views = DRAWN["capabilities"]["diagram_views"] if env.draws else None
            raw = {"operation": "capabilities", "operations": ["review"]}
            return 200, code_rows({**raw, "diagram_views": views} if views else raw)
        if "diagram" in query and not env.draws:
            return 422, {"detail": "no graph to draw", "code": "invalid_argument"}
        raw = dict(stored(CLEAN))
        if "diff" in query:
            raw["where_to_look"] = env.where
        if "diagram" in query:
            raw["diagram"] = DRAWN["rules" if query["view"] == "rules" else "review"]["diagram"]
        return 200, code_rows(raw)

    env.recall = recall
    return env


def test_report_writes_the_review_and_both_diagrams_outside_the_repository(drawing, script, capsys):
    env = drawing
    assert script.main(["main", "--report"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1].startswith("Report: ")
    path = Path(out[-1][len("Report: ") :])
    head = env.cg._run_git(["rev-parse", "HEAD"], str(env.repo)).strip()
    assert path == script._code_report.default_path("review", os.path.realpath(str(env.repo)))
    assert path.name.startswith("review-proj-") and path.name.endswith("-%s.md" % head[:12])
    assert os.path.realpath(str(env.repo)) not in os.path.realpath(str(path))
    assert asked(env) == ["check", "code:capabilities", "code:review", "touched", "code:review"]
    queries = [body["code_query"] for body in env.server.bodies(RECALL)]
    assert (queries[1]["diagram"], queries[1]["view"]) == ("mermaid", "change")
    assert queries[2] == {
        "operation": "review",
        "repo": "proj",
        "diagram": "mermaid",
        "view": "rules",
    }

    report = path.read_text(encoding="utf-8")
    # The text the terminal got, then the two pictures, then how to post it.
    printed = "\n".join(out[:-1])
    assert report.startswith(
        "# Cognee review: proj against main\n\n```text\n" + printed + "\n```\n"
    )
    assert report.index("## Change diagram") < report.index("## Rules diagram")
    for view in ("review", "rules"):
        assert "```mermaid\n" + DRAWN[view]["diagram"]["source"] + "```\n" in report
    assert (
        "10 node(s), 7 edge(s). Not drawn: 4 dependent(s) more than 1 hop(s) from the "
        "change (per package: shop/app 3, shop 1)." in report
    )
    assert "Legend: changed: a changed symbol that a test file references; " in report
    assert report.rstrip("\n").endswith("    gh pr comment <n> --body-file " + str(path))
    assert "nothing was posted anywhere" in report and len(report) < 65536
    assert not list(env.repo.glob("*.md"))

    # Asked again within the hour, the server is not asked what it draws.
    env.server.calls.clear()
    assert script.main(["main", "--report"]) == 0
    assert asked(env) == ["check", "code:review", "touched", "code:review"]
    capsys.readouterr()


def test_report_takes_a_path_and_keeps_json_alone_on_stdout(drawing, script, capsys, tmp_path):
    target = tmp_path / "out" / "review.md"
    assert script.main(["--report", str(target), "main", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["where_to_look"]["diagram"]["view"] == "change"
    assert captured.err.strip() == "Report: " + str(target)
    assert "gh pr comment <n> --body-file " + str(target) in target.read_text(encoding="utf-8")
    # A base ref after --report is the base, not a path.
    assert script.main(["--report", "main"]) == 0
    assert capsys.readouterr().out.splitlines()[0].startswith("Cognee review: proj against main")
    # It is a report of a review that just ran, with its places.
    for flags in (["--stored", "--report"], ["main", "--report", "--no-where"]):
        assert script.main(flags) == 2
        assert "--report writes a review" in capsys.readouterr().out


def test_an_older_server_gets_the_report_without_diagrams_and_one_line(drawing, script, capsys):
    env = drawing
    env.draws = False
    assert script.main(["main", "--report"]) == 0
    path = Path(capsys.readouterr().out.splitlines()[-1][len("Report: ") :])
    # It is asked what it draws, and then for nothing it cannot do.
    assert asked(env) == ["check", "code:capabilities", "code:review", "touched"]
    assert "diagram" not in env.server.bodies(RECALL)[1]["code_query"]
    report = path.read_text(encoding="utf-8")
    assert "```mermaid" not in report and "## " not in report
    assert report.count("Diagrams: this Cognee server draws none") == 1
    assert "Where to look:" in report and "gh pr comment <n> --body-file" in report

    # A server without the capabilities operation is the same, and remembered.
    env.ca.write_json(env.ca._capabilities_path(), {})
    env.recall = lambda body: (
        (422, {"detail": "Unsupported", "code": "unknown_operation"})
        if body["code_query"]["operation"] == "capabilities"
        else (200, code_rows({**stored(CLEAN), "where_to_look": env.where}))
    )
    assert env.ca.draws_changes(env.rt, env.state["dataset"]) is False
    env.server.calls.clear()
    assert env.ca.draws_changes(env.rt, env.state["dataset"]) is False
    assert env.server.calls == []


def test_a_server_that_cannot_be_asked_is_not_remembered_as_old(drawing):
    env = drawing
    env.recall = (500, {"detail": "boom"})
    assert env.ca.draws_changes(env.rt, env.state["dataset"]) is None
    env.recall = None
    env.server.on(
        "POST",
        RECALL,
        (200, code_rows({"operation": "capabilities", **DRAWN["capabilities"]})),
    )
    assert env.ca.draws_changes(env.rt, env.state["dataset"]) is True


def test_a_report_over_the_comment_limit_says_so(env, tmp_path):
    report = env.cr._code_report
    big = {"format": "mermaid", "view": "change", "source": "flowchart LR\n" + "x" * 70000}
    written = report.write_report(
        tmp_path / "big.md", "T", "text", [report.diagram_section("Change diagram", big)]
    )
    assert written["ok"] and written["chars"] > report.GITHUB_COMMENT_MAX_CHARS
    text = (tmp_path / "big.md").read_text(encoding="utf-8")
    assert "over GitHub's limit of 65536 for one comment" in text
    # A path that cannot be written is a message, never an exception.
    (tmp_path / "file").write_text("x", encoding="utf-8")
    failed = report.write_report(tmp_path / "file" / "r.md", "T", "text", [])
    assert not failed["ok"] and "could not write the report" in failed["message"]
    # A block the server could not fill gives its note; no block gives nothing.
    empty = {"format": "mermaid", "view": "rules", "source": None, "note": "No rules declared."}
    assert report.diagram_section("Rules diagram", empty) == [
        "## Rules diagram",
        "",
        "No rules declared.",
        "",
    ]
    assert report.diagram_section("Rules diagram", None) == []


def test_the_notice_names_blind_spots_and_the_report_in_one_line_each(looking):
    env = looking
    env.answers["check"] = (200, check_reply(CLEAN))
    assert run(env)["ok"]
    where = {
        "places": [
            {"symbol": "a.b", "file": "a.py", "line": 3, "reasons": ["new finding [cycles]"]}
        ],
        "blind_spots": drawn_where()["blind_spots"],
    }
    env.cr.note_where(str(env.repo), REVIEW, where, "/state/reports/review-proj.md")
    env.server.on("POST", RECALL, (200, code_rows(stored(CLEAN))))
    text, mark_shown = notice(env)
    assert text.splitlines()[-3:] == [
        "- a.b (a.py:3): new finding [cycles]",
        "Blind spots of the code graph: 1 changed file(s) not parsed (native/fast.zig); "
        "2 source file(s) not parsed; 6 relation(s) not resolved. The report lists them.",
        "Report with diagrams (Markdown, nothing was posted): /state/reports/review-proj.md",
    ]
    mark_shown()
    marker = env.ca.read_json(env.cr._marker_path(str(env.repo)))
    assert (marker["blind"], marker["report"], marker["where"]) == ("", "", [])
