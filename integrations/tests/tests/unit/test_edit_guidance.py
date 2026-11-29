"""PreToolUse(Edit|Write|MultiEdit) rules for the file (``edit-guidance.py``, Claude Code only).

The hook asks the server for enola's ``plan`` of the one path and prints the
rules that govern it. The server is a fake opener
(``utils.code_analysis.FakeServer``); the ``plan`` outputs are the shapes the
enola 0.5.4 binary printed for ``plan -json -no-radius -paths=<file>`` on a
small repository with ``enola/constraints/layers.yaml``.

The tests pin three contracts:

* silence: no request and no output when there is nothing to say or nobody to
  ask, and never a permission decision;
* once: a file is asked about once per session, a refusal of the analysis once
  per session, a timeout or an outage not at all;
* the rendering: every governing rule with its reason, then what uses the file.
"""

from __future__ import annotations

import json
import time

import pytest
from utils.code_analysis import (
    ANALYZE,
    OPENAPI,
    SPEC_WITHOUT_ROUTE,
    FakeServer,
    index_by_path,
    make_repo,
)

_SESSION = "host-session-1"

LEAF = {
    "rule": "util-stays-leaf",
    "statement": "util must not reach store via imports",
    "because": "helpers must not know about persistence",
    "mode": "ratchet",
    "source": "enola/constraints/layers.yaml",
}
BELOW = {
    "rule": "store-never-calls-api",
    "statement": "store must not reach api via imports",
    "because": "storage is below the API",
    "mode": "ratchet",
    "source": "enola/constraints/layers.yaml",
}


def plan_output(rel, components=None, radius=None, declared=True, staleness=""):
    target = {"target": rel, "kind": "path", "measured": radius is not None}
    if components:
        target["components"] = [
            {"component": name, "source": "enola/constraints/layers.yaml", "rules": rules}
            for name, rules in components
        ]
    target["no_rule_governs"] = not components
    if radius is not None:
        target["blast_radius"] = radius
    snapshot = {"generated_at": "2026-11-29T10:18:31Z"}
    if staleness:
        snapshot["staleness"] = staleness
    return {
        "repo": "proj",
        "snapshot": snapshot,
        "constraints_declared": declared,
        "targets": [target],
    }


def reply(output, exit_code=0):
    return (
        200,
        {
            "analysis": "plan",
            "dataset_id": "10d70858-43cf-5f39-919b-5aa182eda938",
            "data_ids": ["d20a90fe-e1cd-5bf6-b1b2-06b6bfcb5895"],
            "enola_version": "0.5.4",
            "exit_code": exit_code,
            "output": output,
        },
    )


STORE = plan_output(
    "store/db.py",
    [("store", [BELOW, LEAF])],
    {
        "fan_in": 3,
        "fan_out": 0,
        "in": ["api/routes.get_item", "api/routes.put_item", "util/fmt.peek"],
    },
)


class _Env:
    def __init__(self, eg, cg, server, repo, state, monkeypatch):
        self.eg, self.cg, self.server, self.repo, self.state = eg, cg, server, repo, state
        self._monkeypatch = monkeypatch

    def payload(self, rel="store/db.py", tool="Edit", session=_SESSION):
        return {
            "session_id": session,
            "cwd": str(self.repo),
            "hook_event_name": "PreToolUse",
            "tool_name": tool,
            "tool_input": {"file_path": str(self.repo / rel), "old_string": "a", "new_string": "b"},
        }

    def run(self, rel="store/db.py", **kw):
        return self.eg.run(self.payload(rel, **kw), opener=self.server)

    def plans(self):
        return self.server.bodies(ANALYZE)


@pytest.fixture
def env(suite, hook_module, isolated_modules, monkeypatch, tmp_path):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: edit-guidance.py is a Claude Code hook")
    eg = hook_module(suite, "edit-guidance.py")
    # Loaded last: the hook imports _code_graph when it runs, and each isolated
    # load pops the modules loaded before it.
    cg = isolated_modules(suite, "_code_graph")
    server = FakeServer()
    repo = make_repo(tmp_path / "proj")
    for rel in ("store/db.py", "util/fmt.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("def load(key):\n    return key\n", encoding="utf-8")
    (repo / "enola" / "constraints").mkdir(parents=True)
    (repo / "enola" / "constraints" / "layers.yaml").write_text("rules: []\n", encoding="utf-8")
    state = index_by_path(cg, repo)
    repo = type(repo)(state["repo_root"])
    monkeypatch.setattr(eg, "_runtime", lambda: server.rt)
    monkeypatch.setattr(eg, "read_connection_state", lambda: {})
    # The findings section has its own tests (test_file_findings.py).
    monkeypatch.setenv("COGNEE_FILE_FINDINGS", "off")
    server.on("POST", ANALYZE, reply(STORE))
    return _Env(eg, cg, server, repo, state, monkeypatch)


def _events(eg) -> list:
    import _plugin_common

    lines = _plugin_common._HOOK_LOG.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if "edit_guidance" in line]


# -- What is asked and printed ---------------------------------------------------


def test_the_rules_of_the_file_are_printed_with_their_reasons(env):
    context = env.run()
    assert env.plans() == [
        {
            "analysis": "plan",
            "params": {"paths": ["store/db.py"], "no_radius": True},
            "dataset": env.state["dataset"],
        }
    ]
    assert context.splitlines() == [
        "## Cognee: rules for db.py",
        "",
        "Declared architecture rules that govern store/db.py (component store). "
        "Keep this edit inside them:",
        "  - store-never-calls-api (ratchet): store must not reach api via imports. "
        "Why: storage is below the API",
        "  - util-stays-leaf (ratchet): util must not reach store via imports. "
        "Why: helpers must not know about persistence",
        "",
        "Used from 3 place(s) outside this file: api/routes.get_item, api/routes.put_item, "
        "util/fmt.peek",
        "(From the code graph's last index.)",
    ]
    event = _events(env.eg)[-1]
    assert event["event"] == "edit_guidance_injected"
    assert event["detail"]["rules"] == 2 and event["detail"]["users"] == 3


def test_the_hook_prints_context_and_never_a_permission_decision(env, monkeypatch, capsys):
    monkeypatch.setattr(env.eg, "run", lambda payload: "the rules")
    _main(env.eg, monkeypatch, env.payload())
    assert json.loads(capsys.readouterr().out) == {
        "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "the rules"}
    }


def test_a_rule_without_a_reason_and_a_rule_of_two_components(env):
    bare = {"rule": "names", "statement": "", "because": "", "mode": ""}
    output = plan_output("store/db.py", [("store", [bare, LEAF]), ("data", [LEAF, bare])])
    context, stats = env.eg.build_context("store/db.py", output)
    assert stats == {"rules": 2, "shown": 2, "users": 0}
    assert "(component store, data)" in context
    assert "  - names: applies to store, data." in context
    assert context.count("util-stays-leaf") == 1
    assert "Used from" not in context


def test_users_enola_left_out_are_counted_and_a_changed_tree_is_named(env):
    output = plan_output(
        "store/db.py",
        [("store", [LEAF])],
        {"fan_in": 12, "fan_out": 0, "in": ["a.one", "a.two"], "truncated": True},
        staleness="2 modified, 1 added (e.g. store/db.py)",
    )
    context, stats = env.eg.build_context("store/db.py", output)
    assert "Used from 12 place(s) outside this file: a.one, a.two (+10 more)" in context
    assert context.endswith(
        "(From the code graph's last index; changed since: 2 modified, 1 added (e.g. store/db.py).)"
    )
    assert stats["users"] == 12


def test_rules_over_the_injection_limit_are_counted(env, monkeypatch):
    monkeypatch.setenv("COGNEE_INJECT_MAX_CHARS", "1024")
    rules = [{**LEAF, "rule": "rule-%02d" % i} for i in range(40)]
    context, stats = env.eg.build_context("store/db.py", plan_output("s.py", [("s", rules)]))
    assert context == "" and stats["rules"] == 0  # another file's target is not this file's
    context, stats = env.eg.build_context(
        "store/db.py", plan_output("store/db.py", [("store", rules)])
    )
    assert 0 < stats["shown"] < 40
    assert context.endswith("… %d more rule(s) not shown (injection limit)" % (40 - stats["shown"]))
    assert len(json.dumps(env.eg._output(context))) <= 1024


def test_users_over_the_injection_limit_are_said_to_be_left_out(env, monkeypatch):
    monkeypatch.setenv("COGNEE_INJECT_MAX_CHARS", "1024")
    radius = {
        "fan_in": 20,
        "fan_out": 0,
        "in": ["pkg/module_%02d.caller_name" % i for i in range(20)],
    }
    rules = [{**LEAF, "rule": "rule-%02d" % i} for i in range(3)]
    context, stats = env.eg.build_context(
        "store/db.py", plan_output("store/db.py", [("store", rules)], radius)
    )
    assert stats == {"rules": 3, "shown": 3, "users": 0}
    assert "Used from" not in context
    assert context.endswith("… what uses this file is not shown (injection limit)")
    assert len(json.dumps(env.eg._output(context))) <= 1024


def test_a_file_a_write_is_about_to_create_is_asked_about(env):
    env.server.on("POST", ANALYZE, reply(plan_output("util/new_helper.py", [("util", [LEAF])])))
    context = env.run("util/new_helper.py", tool="Write")
    assert env.plans()[0]["params"]["paths"] == ["util/new_helper.py"]
    assert "util-stays-leaf (ratchet)" in context


# -- Once ------------------------------------------------------------------------


def test_a_file_is_asked_about_once_per_session(env):
    assert env.run()
    assert env.run() == ""
    assert len(env.plans()) == 1
    assert _events(env.eg)[-1]["detail"]["reason"] == "seen"
    assert env.run(session="host-session-2")
    assert len(env.plans()) == 2


def test_a_file_no_rule_governs_is_silent_and_not_asked_about_again(env):
    env.server.on(
        "POST",
        ANALYZE,
        reply(plan_output("store/db.py", None, {"fan_in": 3, "fan_out": 0, "in": ["a.b"]})),
    )
    assert env.run() == ""
    assert _events(env.eg)[-1]["detail"]["reason"] == "no_rule_governs"
    assert env.run() == ""
    assert len(env.plans()) == 1


def test_a_server_without_the_route_is_asked_once_per_session(env):
    env.server.on("GET", OPENAPI, (200, SPEC_WITHOUT_ROUTE))
    assert env.run() == ""
    assert _events(env.eg)[-1]["detail"] == {
        "reason": "request_failed",
        "code": "unsupported",
        "elapsed_ms": _events(env.eg)[-1]["detail"]["elapsed_ms"],
    }
    calls = len(env.server.calls)
    assert env.run("util/fmt.py") == ""
    assert len(env.server.calls) == calls
    assert _events(env.eg)[-1]["detail"] == {"reason": "unavailable", "code": "unsupported"}
    assert env.plans() == []


def test_a_server_without_the_plan_analysis_is_asked_once_per_session(env):
    env.server.on(
        "POST",
        ANALYZE,
        (422, {"detail": "Unsupported code analysis 'plan'", "code": "unknown_analysis"}),
    )
    assert env.run() == ""
    assert env.run("util/fmt.py") == ""
    assert len(env.plans()) == 1


def test_an_outage_is_silent_and_the_file_is_asked_about_again(env):
    env.server.on("POST", ANALYZE, ConnectionRefusedError(61, "refused"))
    assert env.run() == ""
    assert _events(env.eg)[-1]["detail"]["code"] == "unreachable"
    env.server.on("POST", ANALYZE, reply(STORE))
    assert env.run()


def test_a_slow_server_costs_the_budget_and_no_more(env, monkeypatch):
    monkeypatch.setenv("COGNEE_EDIT_GUIDANCE_BUDGET", "0.2")

    def slow(body):
        time.sleep(1.5)
        return reply(STORE)

    env.server.on("POST", ANALYZE, slow)
    started = time.monotonic()
    assert env.run() == ""
    assert time.monotonic() - started < 1.0
    assert _events(env.eg)[-1]["detail"]["code"] == "timeout"
    env.server.on("POST", ANALYZE, reply(STORE))
    monkeypatch.setenv("COGNEE_EDIT_GUIDANCE_BUDGET", "5")
    assert env.run()


def test_a_report_enola_could_not_produce_is_silent(env):
    env.server.on("POST", ANALYZE, (500, {"detail": "the working tree's declaration is invalid"}))
    assert env.run() == ""
    assert _events(env.eg)[-1]["detail"]["code"] == "http_500"
    assert env.run() == ""
    assert len(env.plans()) == 2


# -- Silence without a request ---------------------------------------------------


def _silent(env, reason, **kw):
    assert env.run(**kw) == ""
    assert env.server.calls == []
    assert _events(env.eg)[-1]["detail"]["reason"] == reason


def test_off_switch(env, monkeypatch):
    monkeypatch.setenv("COGNEE_EDIT_GUIDANCE", "false")
    _silent(env, "disabled")


def test_a_repository_without_rule_files_costs_no_request(env):
    (env.repo / "enola" / "constraints" / "layers.yaml").unlink()
    _silent(env, "no_rules")
    (env.repo / "enola-intent.yaml").write_text("rules: []\n", encoding="utf-8")
    assert env.run()


def test_a_file_that_is_not_source_code_costs_no_request(env):
    _silent(env, "not_indexed", rel="README.md")


def test_a_file_outside_an_indexed_repository_costs_no_request(env, tmp_path):
    payload = env.payload()
    payload["tool_input"]["file_path"] = str(tmp_path / "elsewhere" / "mod.py")
    assert env.eg.run(payload, opener=env.server) == ""
    assert env.server.calls == []


def test_a_repository_indexed_from_a_url_costs_no_request(env):
    env.cg.save_repo_state({**env.state, "spec_kind": "url"})
    _silent(env, "not_indexed")


def test_a_sensitive_path_costs_no_request(env):
    _silent(env, "sensitive_path", rel=".env")


def test_a_server_known_to_be_down_costs_no_request(env, monkeypatch):
    monkeypatch.setattr(env.eg, "read_connection_state", lambda: {"state": "unreachable"})
    _silent(env, "unreachable")


def test_other_tools_and_bad_payloads_print_nothing(env, monkeypatch, capsys):
    monkeypatch.setattr(env.eg, "run", lambda payload: "the rules")
    for payload in (env.payload(tool="Read"), env.payload(tool="Bash"), "not json", "[]", ""):
        _main(env.eg, monkeypatch, payload)
    assert capsys.readouterr().out == ""


def test_a_failure_inside_the_hook_prints_nothing(env, monkeypatch, capsys):
    def boom(payload):
        raise RuntimeError("boom")

    monkeypatch.setattr(env.eg, "run", boom)
    _main(env.eg, monkeypatch, env.payload())
    assert capsys.readouterr().out == ""
    assert _events(env.eg)[-1]["event"] == "edit_guidance_error"


def _main(eg, monkeypatch, payload) -> None:
    monkeypatch.setattr(eg.sys, "stdin", _Stdin(payload))
    eg.main()


class _Stdin:
    def __init__(self, payload):
        self._text = payload if isinstance(payload, str) else json.dumps(payload)

    def read(self):
        return self._text
