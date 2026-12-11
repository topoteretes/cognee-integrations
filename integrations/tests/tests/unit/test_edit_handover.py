"""The edit and check subagents seen from the main conversation (SDK-2026b).

The real hook script, ``edit-handover.py``, runs before and after an ``Agent`` call
as Claude Code runs it.
"""

from __future__ import annotations

import importlib
import json

import pytest
from utils.coding_memory import git
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, PROMPT = "session-handover-1", "prompt-0001"
EDITOR, CHECKER = "ab11111111111111a", "ab22222222222222b"
CODING = {"COGNEE_CODING_MEMORY": "true"}
ITEM = "make send_batch skip empty batches"


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the handover is a Claude Code feature")
    return suite


@pytest.fixture
def root(claude, isolated_modules, repo, closed_port_url):
    """A checkout indexed from this disk, with a changed file and two files that use it."""
    folder = repo.resolve()
    for name in ("queue.py", "cli.py", "worker.py"):
        (folder / "src" / name).write_text("x = 1\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "more")
    graph = isolated_modules(claude, "_code_graph")
    state = {"repo_root": str(folder), "spec": str(folder), "spec_kind": "path"}
    graph.save_repo_state({**state, "server": graph.server_identity(closed_port_url)})
    return folder


@pytest.fixture
def agent_call(claude, run_hook, root, closed_port_url):
    def call(event: str, agent: str, env=None, **more) -> dict:
        payload = {
            "hook_event_name": event,
            "session_id": SESSION,
            "prompt_id": PROMPT,
            "cwd": str(root),
            "tool_name": "Agent",
            "tool_input": {"subagent_type": agent, "prompt": ITEM, "description": "change"},
            **more,
        }
        result = run_hook(
            claude,
            "edit-handover.py",
            stdin=payload,
            env=env or CODING,
            service_url=closed_port_url,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else {}

    return call


def _answer(*conclusions) -> str:
    items = [
        {"conclusion": text, "command": "cognee-adhoc check.py", "output": "ok", "verdict": verdict}
        for text, verdict in conclusions
    ]
    block = json.dumps({"conclusions": items, "lessons": []})
    return "Done.\n\n```cognee-conclusions\n" + block + "\n```"


def _response(text: str, agent_id: str) -> dict:
    content = [{"type": "text", "text": text}]
    return {"content": content, "agentId": agent_id, "totalTokens": 5200, "totalDurationMs": 41000}


def _returned(claude, home) -> list:
    return [detail for event, detail in hook_events(claude, home) if event == "returned"]


def test_the_two_subagents_are_kept_in_the_foreground(agent_call):
    for agent in ("cognee-memory:cognee-edit", "cognee-memory:cognee-check"):
        output = agent_call("PreToolUse", agent)["hookSpecificOutput"]
        # No permission decision: the user's own rules still decide whether the call runs.
        assert output == {
            "hookEventName": "PreToolUse",
            "updatedInput": {
                "subagent_type": agent,
                "prompt": ITEM,
                "description": "change",
                "run_in_background": False,
            },
        }
    # Any other subagent, a reviewer of the whole change included, is not this hook's.
    for other in ("general-purpose", "cognee-memory:cognee-review-behaviour", "Explore"):
        assert agent_call("PreToolUse", other) == {}
    off = {**CODING, "COGNEE_CODING_EDITS": "false"}
    assert agent_call("PreToolUse", "cognee-memory:cognee-edit", env=off) == {}


def test_when_the_edit_subagent_returns_claude_is_asked_for_the_check(
    agent_call, claude, root, temp_home
):
    record = importlib.import_module("_edit_record")
    reads = importlib.import_module("_context_record")
    edit = {"path": str(root / "src" / "queue.py"), "agent_id": EDITOR, "verdict": "nontrivial"}
    edit["users"] = ["src/cli.py", "src/worker.py"]
    other = {"path": str(root / "README.md"), "agent_id": "", "verdict": "trivial", "users": []}
    record.add_edits(SESSION, PROMPT, [edit, other], [False, False])
    reads.record_lines_read(SESSION, "main", str(root / "src" / "cli.py"), 1, 1)
    response = _response(_answer(("empty batches are skipped", "passed")), EDITOR)
    output = agent_call("PostToolUse", "cognee-memory:cognee-edit", tool_response=response)
    request = output["hookSpecificOutput"]["additionalContext"]
    assert output["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "`cognee-check` subagent" in request and ITEM in request
    # The files that subagent changed, and of their users the one nobody opened.
    assert "the files that changed: src/queue.py." in request
    assert "nobody has opened in this session: src/worker.py." in request
    [logged] = _returned(claude, temp_home)
    assert (logged["agent"], logged["list"], logged["passed"]) == ("cognee-edit", True, 1)
    assert (logged["tokens"], logged["duration_ms"]) == (5200, 41000)
    # A subagent that changed nothing has nothing to check.
    idle = _response("I changed nothing.", "ab99999999999999z")
    assert agent_call("PostToolUse", "cognee-memory:cognee-edit", tool_response=idle) == {}


def test_the_check_subagents_list_becomes_the_users_line(agent_call, claude, temp_home):
    manifest = state_dir(claude, temp_home) / "sessions" / SESSION / "adhoc-runs.jsonl"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    runs = [{"script": f".cognee/adhoc/c{n}.py", "agent_id": CHECKER} for n in range(4)]
    runs.append({"script": ".cognee/adhoc/other.py", "agent_id": EDITOR})
    manifest.write_text("".join(json.dumps(run) + "\n" for run in runs), encoding="utf-8")

    def check(text: str) -> dict:
        response = _response(text, CHECKER)
        return agent_call("PostToolUse", "cognee-memory:cognee-check", tool_response=response)

    approved = check(_answer(("empty batches are skipped", "passed"), ("old callers", "unchecked")))
    assert approved == {"systemMessage": "Cognee · check approved (4 check scripts run)"}
    problems = check(_answer(("worker sends an empty batch twice", "problem"), ("ok", "passed")))
    assert problems == {
        "systemMessage": "Cognee · check found 1 problem: worker sends an empty batch twice "
        "(cognee-adhoc check.py)"
    }
    # A check that tested nothing, or ended without its list, did not approve anything.
    untested = check(_answer(("the dashboard reads the old field", "unchecked")))
    assert untested == {"systemMessage": "Cognee · check tested nothing (1 unchecked)"}
    assert check("All good!") == {
        "systemMessage": "Cognee · check gave no result (no conclusion list)"
    }
    logged = _returned(claude, temp_home)
    assert [(each["agent"], each["list"], each["problem"]) for each in logged] == [
        ("cognee-check", True, 0),
        ("cognee-check", True, 1),
        ("cognee-check", True, 0),
        ("cognee-check", False, 0),
    ]
