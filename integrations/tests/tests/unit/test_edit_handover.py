"""The edit and check subagents seen from the main conversation (SDK-2026b).

The real hook script, ``edit-handover.py``, runs before and after an ``Agent`` call
as Claude Code runs it.
"""

from __future__ import annotations

import importlib
import json
import threading
import time

import pytest
from utils.coding_memory import git, handback_transcript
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
    # The start of the edit subagent is when a change is really handed over: said then.
    again = agent_call("PreToolUse", "cognee-memory:cognee-edit", prompt_id="prompt-0002")
    assert again["systemMessage"] == "Cognee · handed a change to shared code to the edit subagent"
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
    assert approved == {
        "systemMessage": "Cognee · check approved (4 check scripts run, 1 unchecked)"
    }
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


def test_an_answer_the_subagent_handed_back_is_read(agent_call, claude, temp_home, tmp_path):
    """Newer Claude Code versions have a subagent hand its answer back with the
    ``SubagentHandback`` tool: the call's ``content`` then only says the answer was
    delivered as a message (seen in a real session, where every check gave no result)."""
    delivered = [{"type": "text", "text": "This agent's report was delivered to you as a message."}]

    def check(prompt_id: str, **response) -> dict:
        # One turn each: a turn shows a line it already showed once.
        response = {"content": delivered, "agentId": CHECKER, **response}
        session = str(tmp_path / "session-1.jsonl")
        call = {"tool_response": response, "transcript_path": session, "prompt_id": prompt_id}
        return agent_call("PostToolUse", "cognee-memory:cognee-check", **call)

    approved = {"systemMessage": "Cognee · check approved (0 check scripts run)"}
    # The answer in the call's result,
    handed = {"text": _answer(("skipped", "passed"))}
    assert check("prompt-0001", handbackReport=handed) == approved
    # or, when the result does not have it, in the subagent's transcript.
    nothing = {"systemMessage": "Cognee · check gave no result (no conclusion list)"}
    assert check("prompt-0002") == nothing
    transcript = tmp_path / "session-1" / "subagents" / f"agent-{CHECKER}.jsonl"
    handback_transcript(transcript, _answer(("skipped", "passed")))
    assert check("prompt-0003") == approved
    logged = _returned(claude, temp_home)
    assert [(each["list"], each["found_in"]) for each in logged] == [
        (True, "handback"),
        (False, "content"),
        (True, "transcript"),
    ]


# -- In the background (SDK-2158) --------------------------------------------------------------

LATER = "prompt-0002"
LAUNCHED = {"status": "async_launched", "isAsync": True, "description": "change"}
# Claude Code's words when the report comes, as the prompt of a turn of its own.
REPORT = '<agent-message from="{}">\n[Subagent hand-back] The text below is the final report'
WAITING = (
    "Cognee · the edit subagent is still working in the background "
    "(the review of the whole change waits for it)"
)
# The review of the whole change is left out here: test_review.py has it with a handover.
NO_REVIEW = {**CODING, "COGNEE_CODING_REVIEW": "false"}


@pytest.fixture
def hook(claude, run_hook, root, closed_port_url):
    """Run one of the plugin's hooks on a payload of this session."""

    def call(script: str, event: str, env=None, **more) -> dict:
        payload = {"hook_event_name": event, "session_id": SESSION, "cwd": str(root), **more}
        result = run_hook(
            claude, script, stdin=payload, env=env or NO_REVIEW, service_url=closed_port_url
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else {}

    return call


def _launch(agent_call, agent: str, agent_id: str, prompt_id=PROMPT) -> dict:
    response = {**LAUNCHED, "agentId": agent_id}
    return agent_call(
        "PostToolUse", "cognee-memory:" + agent, tool_response=response, prompt_id=prompt_id
    )


def _ends(hook, agent: str, agent_id: str, text: str, prompt_id=LATER, **more) -> dict:
    """The subagent's SubagentStop: in the background, with the turn that brings its report."""
    return hook(
        "edit-handover.py",
        "SubagentStop",
        agent_id=agent_id,
        agent_type="cognee-memory:" + agent,
        last_assistant_message=text,
        prompt_id=prompt_id,
        **more,
    )


def _report(hook, agent_id: str, prompt_id=LATER) -> dict:
    """The prompt that brings the subagent's report."""
    prompt = REPORT.format(agent_id)
    return hook("edit-handover.py", "UserPromptSubmit", prompt=prompt, prompt_id=prompt_id)


def _edited_by(root, agent_id: str) -> None:
    record = importlib.import_module("_edit_record")
    edit = {"path": str(root / "src" / "queue.py"), "agent_id": agent_id, "verdict": "nontrivial"}
    edit["users"] = ["src/cli.py", "src/worker.py"]
    record.add_edits(SESSION, PROMPT, [edit], [False])


def _events(claude, home, name: str) -> list:
    return [detail for event, detail in hook_events(claude, home) if event == name]


def test_a_subagent_started_in_the_background_is_launched_not_returned(
    agent_call, claude, temp_home
):
    """Claude Code 2.1.198 and later start a subagent in the background: the ``Agent``
    call returns at once, before the subagent has done anything (seen in a real
    session, where its "return" was logged at its launch, with no list)."""
    assert _launch(agent_call, "cognee-edit", EDITOR) == {}
    assert _returned(claude, temp_home) == []
    [launched] = _events(claude, temp_home, "launched")
    assert (launched["agent"], launched["agent_id"], launched["prompt_id"]) == (
        "cognee-edit",
        EDITOR,
        PROMPT,
    )


def test_the_edit_subagents_report_brings_the_request_for_the_check(
    agent_call, hook, claude, root, temp_home
):
    """The edit subagent ends after the turn that started it: its SubagentStop reads
    the answer, and the prompt that brings its report asks Claude for the check of
    what it changed, recorded under the turn that started it."""
    _launch(agent_call, "cognee-edit", EDITOR)
    _edited_by(root, EDITOR)
    assert (
        _ends(hook, "cognee-edit", EDITOR, _answer(("empty batches are skipped", "passed"))) == {}
    )

    output = _report(hook, EDITOR)

    request = output["hookSpecificOutput"]["additionalContext"]
    assert output["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "`cognee-check` subagent" in request and ITEM in request
    assert "the files that changed: src/queue.py." in request
    [logged] = _returned(claude, temp_home)
    assert (logged["background"], logged["list"], logged["found_in"]) == (
        True,
        True,
        "last_message",
    )
    assert (logged["prompt_id"], logged["returned_in"]) == (PROMPT, LATER)
    [told] = _events(claude, temp_home, "delivered")
    assert (told["hook"], told["prompt_id"]) == ("UserPromptSubmit", LATER)
    # Told once.
    assert _report(hook, EDITOR, prompt_id="prompt-0003") == {}


def test_the_prompt_waits_for_the_subagentstop_that_runs_at_the_same_moment(
    agent_call, hook, claude, root, temp_home
):
    """Claude Code runs the SubagentStop and the prompt that brings the report at once
    (same millisecond in a real session): the prompt waits a moment for the return."""
    _launch(agent_call, "cognee-edit", EDITOR)
    _edited_by(root, EDITOR)
    told = []
    prompt = threading.Thread(target=lambda: told.append(_report(hook, EDITOR)))
    prompt.start()
    time.sleep(0.3)
    _ends(hook, "cognee-edit", EDITOR, _answer(("empty batches are skipped", "passed")))
    prompt.join()
    assert "`cognee-check` subagent" in told[0]["hookSpecificOutput"]["additionalContext"]


def test_the_check_subagents_report_shows_its_line(agent_call, hook, claude, temp_home):
    _launch(agent_call, "cognee-check", CHECKER)
    _ends(hook, "cognee-check", CHECKER, _answer(("worker sends an empty batch", "problem")))

    assert _report(hook, CHECKER) == {
        "systemMessage": "Cognee · check found 1 problem: worker sends an empty batch "
        "(cognee-adhoc check.py)"
    }


def test_a_report_the_prompt_did_not_get_is_told_at_stop_once(
    agent_call, hook, claude, root, temp_home
):
    """A return that came after the prompt hook is told at the turn's Stop: the turn is
    held once, so that Claude starts the check."""
    _launch(agent_call, "cognee-edit", EDITOR)
    _edited_by(root, EDITOR)
    _ends(hook, "cognee-edit", EDITOR, _answer(("empty batches are skipped", "passed")))

    held = hook("turn-summary.py", "Stop", prompt_id=LATER, stop_hook_active=False)

    assert held["decision"] == "block"
    assert "`cognee-check` subagent" in held["reason"] and "src/queue.py" in held["reason"]
    assert hook("turn-summary.py", "Stop", prompt_id=LATER, stop_hook_active=True) == {}
    [told] = _events(claude, temp_home, "delivered")
    assert told["hook"] == "Stop"


def test_a_stop_while_a_subagent_works_in_the_background_says_so(
    agent_call, hook, claude, temp_home
):
    _launch(agent_call, "cognee-edit", EDITOR)
    task = {"id": EDITOR, "type": "subagent", "status": "running", "description": "change"}
    working = [{**task, "agent_type": "cognee-memory:cognee-edit"}]

    def stop(prompt_id: str, **more) -> dict:
        return hook("turn-summary.py", "Stop", prompt_id=prompt_id, **more)

    assert stop(PROMPT, background_tasks=working) == {"systemMessage": WAITING}
    # Without Claude Code's list, a subagent launched minutes ago still counts.
    assert stop(LATER) == {"systemMessage": WAITING}
    # Claude Code lists it no longer: it ended without a report (stopped), nothing to say.
    assert stop("prompt-0003", background_tasks=[]) == {}
    [first, *_] = _events(claude, temp_home, "waiting")
    assert first["agents"] == ["cognee-edit"]


def test_a_subagent_asked_to_hand_its_answer_back_is_read_at_its_second_stop(
    agent_call, hook, claude, temp_home, tmp_path
):
    """In auto mode a subagent that ends without handing its answer back is asked to,
    and stops a second time (seen in a real session): its first stop, without a
    list, is not its answer."""
    _launch(agent_call, "cognee-check", CHECKER)
    _ends(hook, "cognee-check", CHECKER, "I checked the change: one problem.")
    # Between its two stops it still works: a Stop says so and tells nothing else.
    working = [{"id": CHECKER, "status": "running", "agent_type": "cognee-memory:cognee-check"}]
    assert hook("turn-summary.py", "Stop", prompt_id=LATER, background_tasks=working) == {
        "systemMessage": WAITING.replace("edit", "check")
    }
    transcript = tmp_path / "session-1.jsonl"
    subagent = tmp_path / "session-1" / "subagents" / f"agent-{CHECKER}.jsonl"
    handback_transcript(subagent, _answer(("worker sends an empty batch", "problem")))
    _ends(hook, "cognee-check", CHECKER, "", "prompt-0003", transcript_path=str(transcript))

    assert _report(hook, CHECKER, prompt_id="prompt-0003") == {
        "systemMessage": "Cognee · check found 1 problem: worker sends an empty batch "
        "(cognee-adhoc check.py)"
    }
    logged = _returned(claude, temp_home)
    assert [(each["list"], each["found_in"], each["final"]) for each in logged] == [
        (False, "last_message", False),
        (True, "transcript", True),
    ]
    # A later stop of a subagent that has returned changes nothing.
    _ends(hook, "cognee-check", CHECKER, "Report delivered.", "prompt-0004")
    assert len(_returned(claude, temp_home)) == 2


def test_a_stop_without_a_list_is_the_answer_when_no_other_comes(
    agent_call, hook, claude, root, temp_home
):
    """Outside auto mode nothing asks the subagent again: the answer it stopped with is
    told once it no longer works, at the prompt that brings its report or at Stop."""
    _launch(agent_call, "cognee-check", CHECKER)
    _ends(hook, "cognee-check", CHECKER, "I could not run the checks.")
    started = time.monotonic()

    told = _report(hook, CHECKER)

    # The prompt waited for another stop that did not come.
    assert time.monotonic() - started >= 2
    assert told == {"systemMessage": "Cognee · check gave no result (no conclusion list)"}

    _launch(agent_call, "cognee-edit", EDITOR)
    _edited_by(root, EDITOR)
    _ends(hook, "cognee-edit", EDITOR, "Done, the batches are skipped.", "prompt-0003")
    held = hook("turn-summary.py", "Stop", prompt_id="prompt-0003", background_tasks=[])
    assert held["decision"] == "block" and "`cognee-check` subagent" in held["reason"]
    [told_at_stop] = [e for e in _events(claude, temp_home, "delivered") if e["hook"] == "Stop"]
    assert told_at_stop["agent_id"] == EDITOR


def test_a_subagent_in_the_foreground_is_left_to_its_agent_call(hook, claude, temp_home):
    """Its SubagentStop comes before the ``Agent`` call's PostToolUse, which acts on it."""
    assert _ends(hook, "cognee-check", CHECKER, _answer(("ok", "passed")), prompt_id=PROMPT) == {}
    assert _returned(claude, temp_home) == []
    # A session that never started one in the background has nothing to tell a prompt.
    assert _report(hook, CHECKER) == {}
    assert not (state_dir(claude, temp_home) / "sessions" / SESSION / "handover.json").exists()


def test_the_end_of_a_turn_logs_what_its_stopped_edits_cost(
    agent_call, claude, run_hook, root, temp_home, closed_port_url
):
    hold = importlib.import_module("_hold")
    record = importlib.import_module("_edit_record")
    # Four edits were stopped. Two to queue.py, which went to the edit subagent: a
    # file has one hold, and each of its stopped edits counts (seen in a real session,
    # where two stops of one file were logged as one). Two to cli.py: Claude sent one
    # of them again, and the other was neither handed nor repeated.
    for name, outcome in (("queue.py", "handed"), ("cli.py", "repeated")):
        path = str(root / "src" / name)
        assert hold.hold(SESSION, PROMPT, "edit:" + path)
        hold.release(SESSION, PROMPT, "edit:" + path, outcome)
        record.add_stopped_edit(SESSION, PROMPT, path)
        record.add_stopped_edit(SESSION, PROMPT, path)
    hold.hold(SESSION, PROMPT, "review")  # another hold of the turn: not an edit
    edit = {"path": str(root / "src" / "queue.py"), "agent_id": EDITOR, "users": ["src/cli.py"]}
    record.add_edits(SESSION, PROMPT, [edit], [False])
    check = "cognee-memory:cognee-check"
    done = _response(_answer(("skipped", "passed")), EDITOR)
    agent_call("PostToolUse", "cognee-memory:cognee-edit", tool_response=done)
    agent_call("PostToolUse", check, tool_response=_response(_answer(("ok", "passed")), CHECKER))
    broken = _response(_answer(("sent twice", "problem")), CHECKER)
    agent_call("PostToolUse", check, tool_response=broken)

    def stop(prompt=PROMPT) -> list:
        payload = {"hook_event_name": "Stop", "session_id": SESSION, "prompt_id": prompt}
        result = run_hook(
            claude,
            "turn-summary.py",
            stdin={**payload, "cwd": str(root)},
            env=CODING,
            service_url=closed_port_url,
        )
        assert result.returncode == 0, result.stderr
        return [d for event, d in hook_events(claude, temp_home) if event == "turn_numbers"]

    [numbers] = stop()
    assert numbers == {
        "prompt_id": PROMPT,
        "stopped": 4,
        "handed": 2,
        "repeated": 1,
        "edit_runs": 1,
        "check_runs": 2,
        "checks_approved": 1,
        "checks_with_problems": 1,
        "checks_without_result": 0,
        "agent_tokens": 3 * 5200,
        "agent_ms": 3 * 41000,
    }
    # A turn that ends again with the same numbers is not logged twice, and a turn
    # without a stopped edit or a subagent has no numbers.
    assert len(stop()) == 1
    assert len(stop("prompt-0002")) == 1


def test_what_a_subagents_edits_did_to_the_structure_is_told_when_it_returns(
    agent_call, claude, temp_home
):
    # The edit subagent's hooks compared its edits and kept what they found: the
    # main conversation is told by its next hook, and that is this one.
    structure = importlib.import_module("_edit_structure")
    cycle = structure.Regression(
        "Cyclic dependency detected (2 modules)",
        "The following modules form a dependency cycle: app -> tools -> app. More.",
    )
    structure._keep_finding_for_main_conversation(SESSION, ["/work/app/queue.py"], [cycle])
    done = _response(_answer(("changed", "passed")), EDITOR)
    returned = agent_call("PostToolUse", "cognee-memory:cognee-edit", tool_response=done)
    assert returned["systemMessage"] == (
        "Cognee · the edit to queue.py added a dependency cycle: app → tools → app (sent to Claude)"
    )
    context = returned["hookSpecificOutput"]["additionalContext"]
    assert "this change added a problem to the structure of the code" in context
    # Given once: the check subagent's return says nothing of it.
    checked = _response(_answer(("ok", "passed")), CHECKER)
    after = agent_call("PostToolUse", "cognee-memory:cognee-check", tool_response=checked)
    assert "dependency cycle" not in after["systemMessage"]


def test_only_the_plugins_own_agents_are_the_two_subagents(agent_call, claude):
    stop = importlib.import_module("_edit_stop")
    find = stop.find_handover_agent_name
    # Claude Code names a plugin's agent "<plugin>:<agent>"; the plugin's own
    # messages write the name alone.
    assert find("cognee-memory:cognee-edit") == find("cognee-edit") == "cognee-edit"
    assert find("cognee-memory:cognee-check") == "cognee-check"
    manifest = claude.scripts_dir.parent / ".claude-plugin" / "plugin.json"
    plugin = json.loads(manifest.read_text(encoding="utf-8"))
    assert stop.PLUGIN == plugin["name"]
    # Another plugin's agent of the same name is not ours.
    assert find("other-plugin:cognee-edit") == find("x:y:cognee-check") == ""
    assert find("cognee-memory:general-purpose") == find(None) == find("") == ""
    # It is not put in the foreground, and nothing is asked when it returns.
    foreign = "other-plugin:cognee-edit"
    assert agent_call("PreToolUse", foreign) == {}
    done = _response(_answer(("changed", "passed")), EDITOR)
    assert agent_call("PostToolUse", foreign, tool_response=done) == {}
