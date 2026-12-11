"""The review of the whole change before Claude answers (SDK-2028), Claude Code only.

The hooks run as Claude Code runs them: ``turn-summary.py`` at Stop, and
``review-hook.py`` for a reviewer's tool calls, its start and its return, and for
the next prompt. The edit foundation the review builds on (SDK-2026a) is not in the
plugin yet: ``fixtures/review_foundation`` stands in for its modules, and the tests
write the turn's edits as that foundation records them.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from utils.coding_memory import git
from utils.hooklog import hook_events
from utils.isolation import build_env
from utils.suites import state_dir

SESSION, PROMPT = "session-review-1", "prompt-0001"
BEHAVIOUR, CROSS, SECURITY = "ab11111111111111a", "ab22222222222222b", "ab33333333333333c"
FOUNDATION = Path(__file__).resolve().parents[2] / "fixtures" / "review_foundation"
# Learning runs are off here: a turn in which a reviewer proved a problem would start one.
CODING = {"COGNEE_CODING_MEMORY": "true", "COGNEE_LEARNING_SIGNALS": "off"}
#: An environment entry of the tests: run the hook as the plugin alone, without SDK-2026a.
NO_FOUNDATION = "REVIEW_TEST_NO_FOUNDATION"
LOCAL = "http://localhost:8011"

STARTED = "Cognee · reviewing 3 changed files before Claude finishes (behaviour, cross-system)"
NOT_NEEDED = "Cognee · no review needed: every edit stayed inside its file"


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the review is a Claude Code feature")
    return suite


@pytest.fixture
def checkout(claude, isolated_modules, repo, monkeypatch):
    """The repository, indexed from this disk on the local server."""
    monkeypatch.delenv("COGNEE_BASE_URL", raising=False)
    root = repo.resolve()
    for name in ("queue.py", "sender.py", "worker.py"):
        (root / "src" / name).write_text(f"def {name[:-3]}():\n    return 1\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "second")
    graph = isolated_modules(claude, "_code_graph")
    graph.save_repo_state(
        {
            "repo_root": str(root),
            "spec": str(root),
            "spec_kind": "path",
            "server": graph.server_identity(LOCAL),
        }
    )
    return root


class Turn:
    """One turn of a session, driven through the plugin's hooks."""

    def __init__(self, suite, run_hook, home, root):
        self.suite, self.run_hook, self.home, self.root = suite, run_hook, home, root
        self.session = state_dir(suite, home) / "sessions" / SESSION

    def edits(self, *edits, prompt=PROMPT):
        """Record the turn's edits as SDK-2026a does: ``(file, verdict[, reason])``."""
        rows = []
        for name, verdict, *reason in edits:
            path = str(self.root / "src" / name)
            rows.append(
                {"path": path, "tool": "Edit", "verdict": verdict, "reason": "".join(reason)}
            )
        self.session.mkdir(parents=True, exist_ok=True)
        record = {prompt: {"edits": rows, "changed_files": [row["path"] for row in rows]}}
        (self.session / "edits.json").write_text(json.dumps(record), encoding="utf-8")

    def foundation(self, **answers):
        (self.home / "fake-foundation.json").write_text(json.dumps(answers), encoding="utf-8")

    def calls(self) -> list:
        path = self.home / "fake-foundation-calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def _run(self, script, payload, env=None):
        payload = {"session_id": SESSION, "prompt_id": PROMPT, "cwd": str(self.root), **payload}
        env = {**CODING, **(env or {})}
        if env.pop(NO_FOUNDATION, ""):
            result = self.run_hook(self.suite, script, stdin=payload, env=env)
        else:
            result = subprocess.run(
                [
                    sys.executable,
                    str(FOUNDATION / "run_hook.py"),
                    str(self.suite.scripts_dir / script),
                ],
                input=json.dumps(payload),
                env=build_env(self.suite, self.home, cwd=self.root, extra=env),
                cwd=str(self.root),
                capture_output=True,
                encoding="utf-8",
                timeout=30,
            )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def stop(self, active=False, env=None, **extra) -> dict:
        payload = {"hook_event_name": "Stop", "stop_hook_active": active, **extra}
        return self._run("turn-summary.py", payload, env)

    def hook(self, event, **payload) -> dict:
        return self._run("review-hook.py", {"hook_event_name": event, **payload})

    def start(self, agent_id, name):
        self.hook(
            "SubagentStart", agent_id=agent_id, agent_type=f"cognee-memory:cognee-review-{name}"
        )

    def returns(self, agent_id, name, *conclusions, text=None):
        self.hook(
            "SubagentStop",
            agent_id=agent_id,
            agent_type=f"cognee-memory:cognee-review-{name}",
            last_assistant_message=text if text is not None else answer(*conclusions),
        )

    def tool(self, agent_id, name, tool, **tool_input) -> dict:
        return self.hook(
            "PreToolUse",
            agent_id=agent_id,
            agent_type=f"cognee-memory:cognee-review-{name}",
            tool_name=tool,
            tool_input=tool_input,
        )

    def review(self) -> dict:
        return json.loads((self.session / "review.json").read_text(encoding="utf-8"))

    def change_review(self, **fields):
        record = self.review()
        record["turns"][PROMPT].update(fields)
        (self.session / "review.json").write_text(json.dumps(record), encoding="utf-8")

    def events(self, name: str) -> list:
        return [detail for event, detail in hook_events(self.suite, self.home) if event == name]


@pytest.fixture
def turn(claude, run_hook, temp_home, checkout):
    return Turn(claude, run_hook, temp_home, checkout)


@pytest.fixture
def review(claude, isolated_modules, checkout):
    """``_review`` in this process, for the parts that are plain functions."""
    return isolated_modules(claude, "_review")


def answer(*conclusions) -> str:
    """A reviewer's answer: prose, then the conclusion list ``(conclusion, verdict)``."""
    items = [
        {"conclusion": text, "command": "cognee-adhoc check.py", "output": "ok", "verdict": verdict}
        for text, verdict in conclusions
    ]
    block = json.dumps({"conclusions": items, "lessons": []})
    return "I tested the change.\n\n```cognee-conclusions\n" + block + "\n```"


def held(turn) -> dict:
    """A turn with one non-trivial edit among three, held at its first Stop."""
    turn.edits(("sender.py", "nontrivial"), ("queue.py", "trivial"), ("worker.py", "trivial"))
    return turn.stop()


# -- Stop: hold once, or say why not -----------------------------------------------------------


def test_a_nontrivial_edit_holds_the_turn_once_and_asks_for_both_reviewers(turn):
    output = held(turn)

    assert output["decision"] == "block"
    assert output["systemMessage"] == STARTED
    reason = output["reason"]
    assert reason.startswith("## Cognee · review of the whole change\n")
    assert (
        "cognee-memory:cognee-review-behaviour, cognee-memory:cognee-review-cross-system" in reason
    )
    assert "security" not in reason
    assert "In one message" in reason and "foreground" in reason
    assert "src/sender.py, src/queue.py, src/worker.py" in reason
    assert "fix each problem a reviewer proved with a test, or decide not to and say why" in reason
    assert "name every proved problem and say for each whether you fixed it" in reason
    state = turn.review()["turns"][PROMPT]
    assert state["reviewers"] == ["behaviour", "cross-system"]
    assert 299 < state["deadline"] - state["started_at"] <= 300
    # The index is asked to refresh and not waited for; the hold is taken once.
    assert [call["call"] for call in turn.calls()] == ["refresh", "hold"]
    assert turn.events("decided")[-1]["decision"] == "hold"


def test_a_turn_with_only_trivial_edits_is_not_held(turn):
    turn.edits(("queue.py", "trivial"), ("worker.py", "trivial"))

    assert turn.stop() == {"systemMessage": NOT_NEEDED}
    assert turn.calls() == []
    assert not (turn.session / "review.json").exists()


def test_a_turn_without_edits_shows_nothing(turn):
    assert turn.stop() == {}


def test_edits_that_could_not_be_checked_end_the_turn_with_a_line(turn):
    turn.edits(("sender.py", "unknown", "enola_no_answer"), ("queue.py", "trivial"))

    assert turn.stop() == {
        "systemMessage": "Cognee · no review: couldn't check who uses the edits in sender.py"
    }
    assert turn.calls() == [], "only an index that was behind is waited for"
    assert turn.events("decided")[-1]["decision"] == "review_unknown"


def test_an_edit_the_index_was_behind_for_is_classified_once_the_index_holds_it(turn):
    turn.edits(("sender.py", "unknown", "index_behind"), ("queue.py", "trivial"))
    turn.foundation(index="current", verdicts={"sender.py": "nontrivial"})

    output = turn.stop()

    assert output["decision"] == "block"
    assert "reviewing 2 changed files" in output["systemMessage"]
    assert [call["call"] for call in turn.calls()] == [
        "refresh",
        "index_state",
        "classify_from_diff",
        "refresh",
        "hold",
    ]
    assert turn.events("index_waited")[-1]["current"] is True


def test_an_edit_the_index_was_behind_for_can_turn_out_trivial(turn):
    turn.edits(("sender.py", "unknown", "index_behind"))
    turn.foundation(index="current", verdicts={"sender.py": "trivial"})

    assert turn.stop() == {"systemMessage": NOT_NEEDED}


@pytest.mark.parametrize("index", ["behind", "error"])
def test_an_index_that_does_not_catch_up_is_waited_for_a_bounded_time(turn, index):
    turn.edits(("sender.py", "unknown", "index_behind"))
    turn.foundation(index=index)

    started = time.monotonic()
    output = turn.stop(env={"COGNEE_REVIEW_INDEX_WAIT": "0.6"})

    assert time.monotonic() - started < 10
    assert output == {
        "systemMessage": "Cognee · no review: couldn't check who uses the edits in sender.py"
    }
    waited = turn.events("index_waited")[-1]
    assert waited["current"] is False
    assert waited["waited_s"] < 0.5 if index == "error" else waited["waited_s"] >= 0.6
    assert "classify_from_diff" not in [call["call"] for call in turn.calls()]


def test_a_turn_a_stop_hook_already_continued_is_never_held(turn):
    turn.edits(("sender.py", "nontrivial"))

    assert turn.stop(active=True) == {}
    assert turn.events("decided")[-1] == {
        "prompt_id": PROMPT,
        "decision": "not_held",
        "reason": "stop_hook_active",
    }


@pytest.mark.parametrize(
    "env",
    [
        {"COGNEE_CODING_REVIEW": "false"},
        {"COGNEE_CODING_MEMORY": "false"},
        {NO_FOUNDATION: "1"},  # the plugin without the edit foundation
        {"COGNEE_BASE_URL": "https://tenant.cognee.example"},  # Cognee Cloud
    ],
    ids=["area-off", "coding-memory-off", "no-foundation", "cloud"],
)
def test_the_area_is_off_without_its_switches_its_foundation_or_a_local_index(turn, env):
    turn.edits(("sender.py", "nontrivial"))

    assert turn.stop(env=env) == {}
    assert not (turn.session / "review.json").exists()


def test_a_checkout_that_is_not_indexed_is_not_reviewed(turn, tmp_path):
    turn.edits(("sender.py", "nontrivial"))

    assert turn.stop(cwd=str(tmp_path)) == {}
    assert turn.events("decided")[-1]["decision"] == "off"


def test_the_lessons_of_a_held_turn_are_counted_when_its_review_ends(
    claude, hook_module, monkeypatch, capsys
):
    """SDK-2027 counts a turn's lessons once, when the turn really ends: not at the
    hold, and at the Stop after it although that Stop follows a hook's "continue"."""
    import io
    from types import SimpleNamespace

    hook = hook_module(claude, "turn-summary.py")
    counted = []
    monkeypatch.setattr(
        hook,
        "_coding_lines",
        lambda payload, session, prompt, after_review=False: counted.append(after_review) or [],
    )

    def stop(decision, active):
        monkeypatch.setattr(hook, "_review_at_stop", lambda payload: decision)
        payload = {"session_id": SESSION, "prompt_id": PROMPT, "stop_hook_active": active}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        hook.main()
        out = capsys.readouterr().out
        return json.loads(out) if out.strip() else {}

    held_turn = SimpleNamespace(
        block="start the reviewers", lines=("Cognee · reviewing",), closed=False
    )
    assert stop(held_turn, False) == {
        "decision": "block",
        "reason": "start the reviewers",
        "systemMessage": "Cognee · reviewing",
    }
    assert counted == [], "a held turn is not over"
    ended = SimpleNamespace(block="", lines=("Cognee · review passed",), closed=True)
    assert stop(ended, True) == {"systemMessage": "Cognee · review passed"}
    assert counted == [True]
    assert stop(None, False) == {}  # the review failed: the turn ends as without it
    assert counted == [True, False]


# -- The security reviewer ----------------------------------------------------------------------


def test_the_security_reviewer_is_asked_for_a_changed_permission_check(turn):
    (turn.root / "src" / "sender.py").write_text(
        "def sender(user):\n    if not user.has_permission('send'):\n"
        "        return 0\n    return 1\n",
        encoding="utf-8",
    )
    turn.edits(("sender.py", "nontrivial"))

    output = turn.stop()

    assert output["systemMessage"] == (
        "Cognee · reviewing 1 changed file before Claude finishes "
        "(behaviour, cross-system, security)"
    )
    assert "cognee-memory:cognee-review-security" in output["reason"]
    assert turn.review()["turns"][PROMPT]["security"] == ["word permission"]


def test_the_security_reviewer_is_not_asked_for_a_renamed_function(turn):
    (turn.root / "src" / "sender.py").write_text(
        "def send_all():\n    return 1\n", encoding="utf-8"
    )
    turn.edits(("sender.py", "nontrivial"))

    output = turn.stop()

    assert output["systemMessage"].endswith("(behaviour, cross-system)")
    assert turn.review()["turns"][PROMPT]["security"] == []


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("    os.remove(path)", "api os.remove"),
        ("    return requests.get(url)", "api requests."),
        ("    cursor.execute('DELETE FROM jobs')", "api delete from"),
        ("    token = settings.API_KEY", "word api_key"),
        ("    with open(path) as stream:", "api open("),
    ],
)
def test_file_network_deletion_and_credentials_call_for_the_security_reviewer(
    turn, review, line, reason
):
    (turn.root / "src" / "sender.py").write_text("def sender():\n" + line + "\n", encoding="utf-8")

    assert review.security_reasons(str(turn.root), ["src/sender.py"]) == [reason]


def test_a_new_file_under_an_auth_path_calls_for_the_security_reviewer(turn, review):
    (turn.root / "src" / "auth").mkdir()
    (turn.root / "src" / "auth" / "rules.py").write_text("LIMIT = 3\n", encoding="utf-8")

    assert review.security_reasons(str(turn.root), ["src/auth/rules.py"]) == [
        "path src/auth/rules.py"
    ]


# -- The Stop after the hold --------------------------------------------------------------------


def test_two_problems_show_one_line_with_the_count_and_the_first_problem(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(
        BEHAVIOUR,
        "behaviour",
        ("retries stop after the first failure", "problem"),
        ("the batch is sent in order", "passed"),
    )
    turn.returns(CROSS, "cross-system", ("worker.py reads a field that is gone", "problem"))

    assert turn.stop(active=True) == {
        "systemMessage": 'Cognee · review found 2 problems · "retries stop after the first '
        'failure" (behaviour, cross-system)'
    }
    result = turn.events("result")[-1]
    assert (result["outcome"], result["problem"], result["passed"]) == ("reviewed", 2, 1)
    assert turn.calls()[-1] == {
        "call": "release",
        "prompt_id": PROMPT,
        "key": "review",
        "outcome": "reviewed",
    }
    returned = turn.events("reviewer_returned")
    assert returned[0]["problems"] == ["retries stop after the first failure"]
    assert returned[0]["took_s"] >= 0
    problems = turn.events("problem")
    assert [problem["reviewer"] for problem in problems] == ["behaviour", "cross-system"]
    assert problems[0]["command"] == "cognee-adhoc check.py"
    # Never held a second time, and the result is shown once.
    assert turn.stop(active=True) == {}
    assert turn.stop() == {}


def test_a_proved_problem_is_the_turns_learning_signal_when_the_review_ends(turn):
    """The Stop after the hold is the turn's real end: the learning step of SDK-2027
    runs there, although that Stop follows a hook's "continue"."""
    held(turn)
    assert turn.events("coding_learning_signal") == [], "a held turn is not over"
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(BEHAVIOUR, "behaviour", ("retries stop after the first failure", "problem"))
    turn.returns(CROSS, "cross-system", ("worker.py accepts it", "passed"))

    output = turn.stop(active=True, env={"COGNEE_LEARNING_SIGNALS": "log"})

    assert output["systemMessage"].startswith("Cognee · review found 1 problem · ")
    assert turn.events("coding_learning_signal") == [
        {"signal": "review_problem", "reviewer": "behaviour", "problems": 1, "log_only": True}
    ]


def test_a_review_without_problems_passes(turn):
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))
    turn.returns(CROSS, "cross-system", ("worker.py accepts it", "passed"), ("api", "unchecked"))

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review passed · 2 conclusions tested · 1 unchecked "
        "(behaviour, cross-system)"
    }


def test_claude_ending_the_turn_without_reviewers_is_logged_as_no_review(turn):
    held(turn)

    assert turn.stop(active=True) == {}
    result = turn.events("result")[-1]
    assert (result["outcome"], result["reviewers_started"]) == ("no_review", 0)
    assert turn.calls()[-1]["outcome"] == "no_review"


def test_a_reviewer_still_running_at_the_next_stop_ends_the_turn_as_unfinished(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review didn't finish: 1 of 2 reviewers returned"
    }
    assert turn.events("result")[-1]["outcome"] == "incomplete"
    assert turn.calls()[-1]["outcome"] == "incomplete"

    # The late reviewer is kept with its turn, and its problem goes to the next prompt, once.
    turn.returns(CROSS, "cross-system", ("worker.py reads a field that is gone", "problem"))
    assert turn.review()["turns"][PROMPT]["agents"][CROSS]["counts"]["problem"] == 1
    late = turn.hook("UserPromptSubmit", prompt_id="prompt-0002", prompt="thanks")
    context = late["hookSpecificOutput"]["additionalContext"]
    assert late["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert context.startswith("## Cognee · review finished after the turn ended")
    assert '- cross-system reviewer: "worker.py reads a field that is gone"' in context
    assert "src/sender.py" in context
    assert turn.hook("UserPromptSubmit", prompt_id="prompt-0003", prompt="more") == {}


def test_a_reviewer_claude_did_not_start_counts_as_not_returned(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review didn't finish: 1 of 2 reviewers returned"
    }


def test_reviewers_that_return_no_list_give_no_result(turn):
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
        turn.returns(agent_id, name, text="All good, I think.")

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review gave no result: no reviewer returned a conclusion "
        "list (behaviour, cross-system)"
    }
    assert [event["list"] for event in turn.events("reviewer_returned")] == [False, False]


# -- The time limit, and what a reviewer may do -----------------------------------------------


def test_after_the_limit_every_call_is_refused_and_the_result_says_so(turn):
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
    turn.returns(CROSS, "cross-system", ("worker.py accepts it", "passed"))
    assert turn.tool(BEHAVIOUR, "behaviour", "Read", file_path="src/sender.py") == {}

    turn.change_review(deadline=time.time() - 1)
    refused = turn.tool(BEHAVIOUR, "behaviour", "Read", file_path="src/sender.py")

    decision = refused["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert decision["permissionDecisionReason"].startswith("Cognee · the review's time is over")
    assert (
        "mark every conclusion you did not test as unchecked"
        in decision["permissionDecisionReason"]
    )
    assert turn.events("refused")[-1]["reason"] == "deadline"

    turn.returns(
        BEHAVIOUR,
        "behaviour",
        ("retries stop after the first failure", "problem"),
        ("the batch is sent in order", "unchecked"),
        ("empty batches are skipped", "unchecked"),
    )
    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review reached its 5 min limit · "
        "1 problem, 1 passed, 2 unchecked"
    }
    assert turn.events("result")[-1]["limit_hit"] is True


def test_a_reviewer_writes_only_check_scripts(turn):
    held(turn)
    inside = str(turn.root / ".cognee" / "adhoc" / "check_sender.py")

    assert turn.tool(BEHAVIOUR, "behaviour", "Write", file_path=inside, content="x") == {}
    for path in (str(turn.root / "src" / "sender.py"), "../outside.py", ""):
        refused = turn.tool(BEHAVIOUR, "behaviour", "Write", file_path=path, content="x")
        decision = refused["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny"
        assert ".cognee/adhoc/" in decision["permissionDecisionReason"]
    assert {event["reason"] for event in turn.events("refused")} == {"write_path"}


def test_a_check_script_gets_the_time_that_is_left(turn):
    held(turn)
    turn.change_review(deadline=time.time() + 40)
    launcher = "/Users/dev/.cognee-plugin/claude-code/bin/cognee-adhoc"

    rewritten = turn.tool(
        BEHAVIOUR, "behaviour", "Bash", command=f"{launcher} check.py --fast", description="check"
    )

    updated = rewritten["hookSpecificOutput"]["updatedInput"]
    seconds = int(updated["command"].split("--timeout ")[1].split()[0])
    assert 37 <= seconds <= 40
    assert updated["command"] == f"{launcher} --timeout {seconds} check.py --fast"
    assert updated["description"] == "check"
    # The input is rewritten and nothing decided: the user's own rules still apply.
    assert "permissionDecision" not in rewritten["hookSpecificOutput"]
    assert turn.tool(BEHAVIOUR, "behaviour", "Bash", command="pytest tests/test_sender.py") == {}


@pytest.mark.parametrize(
    ("command", "left", "expected"),
    [
        ("cognee-adhoc a.py", 250, "cognee-adhoc --timeout 100 a.py"),
        ("cognee-adhoc --timeout 30 a.py", 250, "cognee-adhoc --timeout 30 a.py"),
        ("cognee-adhoc --timeout=90 a.py", 12.9, "cognee-adhoc --timeout 12 a.py"),
        ('"/my home/bin/cognee-adhoc" a.py', 50, '"/my home/bin/cognee-adhoc" --timeout 50 a.py'),
        ("cd src && /bin/cognee-adhoc a.py; /bin/cognee-adhoc b.sh", 7, None),
        ("cognee-adhoc a.py", 0.2, "cognee-adhoc --timeout 1 a.py"),
        ("cognee-adhoc --allow", 50, "cognee-adhoc --allow"),
        ("python cognee-adhoc.py a.py", 50, "python cognee-adhoc.py a.py"),
        ("pytest -k adhoc", 50, "pytest -k adhoc"),
    ],
)
def test_the_time_left_is_put_on_each_cognee_adhoc_run(review, command, left, expected):
    expected = expected or (
        "cd src && /bin/cognee-adhoc --timeout 7 a.py; /bin/cognee-adhoc --timeout 7 b.sh"
    )

    assert review.adhoc_with_time_left(command, left) == expected


def test_a_reviewer_claude_starts_runs_in_the_foreground(turn):
    def start(subagent_type, **extra):
        tool_input = {"description": "review", "prompt": "…", "subagent_type": subagent_type}
        return turn.hook("PreToolUse", tool_name="Agent", tool_input={**tool_input, **extra})

    # Claude Code runs an Agent call in the background unless the call says otherwise.
    for extra in ({}, {"run_in_background": True}):
        output = start("cognee-memory:cognee-review-behaviour", **extra)["hookSpecificOutput"]
        assert output["updatedInput"]["run_in_background"] is False
        assert output["updatedInput"]["prompt"] == "…"
        assert "permissionDecision" not in output
    assert start("cognee-memory:cognee-review-behaviour", run_in_background=False) == {}
    assert start("general-purpose", run_in_background=True) == {}
    assert start("cognee-memory:cognee-recall") == {}


def test_other_tool_calls_pass_untouched(turn):
    held(turn)
    turn.change_review(deadline=time.time() - 1)

    # The main conversation and other subagents are never refused, also after the limit.
    assert turn.hook("PreToolUse", tool_name="Write", tool_input={"file_path": "/etc/x"}) == {}
    assert (
        turn.hook(
            "PreToolUse",
            agent_id="ab99",
            agent_type="general-purpose",
            tool_name="Bash",
            tool_input={"command": "cognee-adhoc a.py"},
        )
        == {}
    )
    assert turn.events("refused") == []


def test_an_earlier_reviews_limit_does_not_reach_a_reviewer_of_a_later_turn(turn):
    held(turn)
    turn.change_review(deadline=time.time() - 1)

    later = turn.hook(
        "PreToolUse",
        prompt_id="prompt-0002",
        agent_id=BEHAVIOUR,
        agent_type="cognee-memory:cognee-review-behaviour",
        tool_name="Read",
        tool_input={"file_path": "src/sender.py"},
    )

    assert later == {}


def test_a_reviewer_started_by_hand_has_no_limit_and_still_writes_only_check_scripts(turn):
    assert turn.tool(BEHAVIOUR, "behaviour", "Read", file_path="src/sender.py") == {}
    refused = turn.tool(BEHAVIOUR, "behaviour", "Write", file_path="src/sender.py", content="x")
    assert refused["hookSpecificOutput"]["permissionDecision"] == "deny"
    turn.start(BEHAVIOUR, "behaviour")
    turn.returns(BEHAVIOUR, "behaviour", ("fine", "passed"))
    assert turn.events("reviewer_returned")[-1]["held"] is False
    assert turn.stop() == {}


# -- The status row and the learning signal ----------------------------------------------------


def test_the_status_row_says_which_reviewer_is_working_and_which_has_returned(turn, statusline):
    assert statusline._review(SESSION) == ""
    held(turn)
    assert statusline._review(SESSION) == "review: behaviour not started, cross-system not started"
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(CROSS, "cross-system", ("worker.py accepts it", "passed"))
    assert statusline._review(SESSION) == "review: behaviour working, cross-system returned"
    assert statusline._snapshot(SESSION, True)["review"] == (
        "review: behaviour working, cross-system returned"
    )
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))
    turn.stop(active=True)
    assert statusline._review(SESSION) == ""
    assert statusline._snapshot(SESSION, True)["review"] == ""


def test_a_proved_problem_is_a_signal_for_a_learning_run(turn, review):
    held(turn)
    assert review.learning_signal(SESSION, PROMPT) is None
    turn.start(BEHAVIOUR, "behaviour")
    turn.returns(BEHAVIOUR, "behaviour", ("retries stop", "problem"), ("order kept", "passed"))

    assert review.learning_signal(SESSION, PROMPT) == {
        "signal": "review_problem",
        "reason": "a review proved a problem",
        "reviewer": "behaviour",
        "problems": 1,
    }


def test_a_secret_in_a_reviewers_words_is_not_stored(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.returns(
        BEHAVIOUR,
        "behaviour",
        ("the key AKIAIOSFODNN7EXAMPLE is logged <private>x</private>", "problem"),
    )

    stored = json.dumps(turn.review()) + json.dumps(turn.events("problem"))
    assert "AKIAIOSFODNN7EXAMPLE" not in stored and "<private>" not in stored


# -- The reviewers' definitions -----------------------------------------------------------------


@pytest.mark.parametrize("name", ["behaviour", "cross-system", "security"])
def test_each_reviewer_is_defined_with_its_limits(claude, name):
    text = (claude.scripts_dir.parent / "agents" / f"cognee-review-{name}.md").read_text(
        encoding="utf-8"
    )
    head = text.split("---")[1]

    assert f"name: cognee-review-{name}\n" in head
    assert "model: inherit\n" in head
    assert "maxTurns: 30\n" in head
    assert "tools: Read, Grep, Glob, Bash, Write\n" in head
    assert "skills:\n  - cognee-subagent-rules\n" in head
    # A subagent takes a refused call's message for untrusted text unless it was told
    # beforehand whose instruction it is (experiment R0).
    assert "starts with `Cognee ·` and says the review's time is over" in text
    assert "unchecked" in text
