"""The review of the whole change before Claude answers (SDK-2028), Claude Code only.

The hooks run as Claude Code runs them: ``turn-summary.py`` at Stop, and
``review-hook.py`` for a reviewer's tool calls, its start and its return, and for
the next prompt. They run with the plugin's real modules (the edits area of
SDK-2026a included) against a fake server that plays the code index. Only the
classification of an edit from its diff, which needs enola's answers, is replaced
(``fixtures/review_run_hook.py``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from utils.coding_memory import git, handback_transcript
from utils.hooklog import hook_events
from utils.isolation import build_env
from utils.suites import state_dir
from utils.venv_stub import install_venv_stub, read_starts

SESSION, PROMPT = "session-review-1", "prompt-0001"
BEHAVIOUR, CROSS, SECURITY = "ab11111111111111a", "ab22222222222222b", "ab33333333333333c"
RUNNER = Path(__file__).resolve().parents[2] / "fixtures" / "review_run_hook.py"
# Learning runs are off here: a turn in which a reviewer proved a problem would start one.
CODING = {"COGNEE_CODING_MEMORY": "true", "COGNEE_LEARNING_SIGNALS": "off"}
REFRESH, STATUS = "/api/v1/enola/refresh", "/api/v1/enola/refresh/status"

STARTED = "Cognee · reviewing 3 changed files before Claude finishes (behaviour, cross-system)"
NOT_NEEDED = "Cognee · no review needed: no edit changed code that other files used"
COULD_NOT = "Cognee · no review: couldn't check who uses the edits in sender.py"
NOT_IN_TIME = "Cognee · no review: the code index didn't catch up in time for sender.py"


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the review is a Claude Code feature")
    return suite


def _index(claude, isolated_modules, server, root: Path, scope: Path) -> None:
    """``scope`` indexed from this disk on the fake server; ``root`` is its git checkout."""
    for name in ("queue.py", "sender.py", "worker.py"):
        (root / "src" / name).write_text(f"def {name[:-3]}():\n    return 1\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "second")
    graph = isolated_modules(claude, "_code_graph")
    graph.save_repo_state(
        {
            "repo_root": str(scope),
            "spec": str(scope),
            "spec_kind": "path",
            "server": graph.server_identity(server.url),
        }
    )
    server.set_enola_answers({})  # the refresh route
    server.set_enola_index({})


@pytest.fixture
def checkout(claude, isolated_modules, repo, mock_server):
    """The repository, indexed from this disk on the local server."""
    root = repo.resolve()
    _index(claude, isolated_modules, mock_server, root, root)
    return root


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Turn:
    """One turn of a session, driven through the plugin's hooks."""

    def __init__(self, suite, home, root, server, records):
        self.suite, self.home, self.root, self.server = suite, home, root, server
        self.records, self.cwd = records, root
        self.session = state_dir(suite, home) / "sessions" / SESSION

    def edits(self, *edits, prompt=PROMPT):
        """Record the turn's edits as the edits area does: ``(file, verdict[, reason[,
        lines]])``, ``lines`` being how many lines the edit added and removed."""
        rows = []
        for name, verdict, *more in edits:
            path = str(self.root / "src" / name)
            row = {
                "path": path,
                "tool": "Edit",
                "verdict": verdict,
                "reason": "",
                **({"reason": more[0]} if more else {}),
            }
            if len(more) > 1:
                row["lines"] = more[1]
            rows.append(row)
        self.records.add_edits(SESSION, prompt, rows, [False] * len(rows))

    def replace(self, **config):
        """What the runner replaces: ``verdicts``, ``classify_seconds``, ``stop_seconds``."""
        (self.home / "review-test.json").write_text(json.dumps(config), encoding="utf-8")

    def index(self, *names, refreshing=False, last_error=None, stale=False):
        """The code index holds these files of ``src/``, as they are on disk (or older)."""
        held = {
            f"src/{name}": "0" * 64 if stale else _hash(self.root / "src" / name) for name in names
        }
        self.server.set_enola_index(held, refreshing=refreshing, last_error=last_error)

    def asked(self, path=REFRESH) -> list:
        return [call.get("json") or {} for call in self.server.calls if call["path"] == path]

    def _run(self, script, payload, env=None):
        payload = {"session_id": SESSION, "prompt_id": PROMPT, "cwd": str(self.cwd), **payload}
        result = subprocess.run(
            [sys.executable, str(RUNNER), str(self.suite.scripts_dir / script)],
            input=json.dumps(payload),
            env=build_env(
                self.suite,
                self.home,
                cwd=self.root,
                service_url=self.server.url,
                extra={**CODING, **(env or {})},
            ),
            cwd=str(self.root),
            capture_output=True,
            encoding="utf-8",
            timeout=40,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def stop(self, active=False, env=None, **extra) -> dict:
        payload = {"hook_event_name": "Stop", "stop_hook_active": active, **extra}
        return self._run("turn-summary.py", payload, env)

    def hook(self, event, env=None, **payload) -> dict:
        return self._run("review-hook.py", {"hook_event_name": event, **payload}, env)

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

    def tool(self, agent_id, name, tool, env=None, **tool_input) -> dict:
        return self.hook(
            "PreToolUse",
            env=env,
            agent_id=agent_id,
            agent_type=f"cognee-memory:cognee-review-{name}",
            tool_name=tool,
            tool_input=tool_input,
        )

    def review(self) -> dict:
        return json.loads((self.session / "review.json").read_text(encoding="utf-8"))

    def holds(self) -> dict:
        return json.loads((self.session / "hold.json").read_text(encoding="utf-8"))["holds"]

    def change_review(self, **fields):
        record = self.review()
        record["turns"][PROMPT].update(fields)
        (self.session / "review.json").write_text(json.dumps(record), encoding="utf-8")

    def events(self, name: str) -> list:
        return [detail for event, detail in hook_events(self.suite, self.home) if event == name]


@pytest.fixture
def records(claude, isolated_modules):
    return isolated_modules(claude, "_edit_record")


@pytest.fixture
def turn(claude, temp_home, checkout, mock_server, records):
    return Turn(claude, temp_home, checkout, mock_server, records)


@pytest.fixture
def review(claude, isolated_modules, checkout):
    """``_review`` in this process, for the parts that are plain functions."""
    return isolated_modules(claude, "_review")


def answer(*conclusions, command="cognee-adhoc check.py") -> str:
    """A reviewer's answer: prose, then the conclusion list ``(conclusion, verdict)``."""
    items = [
        {"conclusion": text, "command": command, "output": "ok", "verdict": verdict}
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
    assert "In one message" in reason and "Wait for all of them" in reason
    assert "foreground" not in reason  # Claude Code no longer reads that request (SDK-2158)
    assert "src/sender.py, src/queue.py, src/worker.py" in reason
    assert "fix each problem a reviewer proved with a test, or decide not to and say why" in reason
    assert "name every proved problem and say for each whether you fixed it" in reason
    state = turn.review()["turns"][PROMPT]
    assert state["reviewers"] == ["behaviour", "cross-system"]
    assert state["root"] == str(turn.root)
    assert 299 < state["deadline"] - state["started_at"] <= 300
    # The index is asked to refresh and not waited for; the hold is taken once.
    assert turn.asked() == [{"checkout": str(turn.root)}]
    assert turn.asked(STATUS) == []
    assert turn.holds() == {f"{PROMPT}:review": {"outcome": None, "note": ""}}
    assert turn.events("decided")[-1]["decision"] == "hold"
    assert turn.events("decided")[-1]["why"] == ["shared"] and state["why"] == ["shared"]
    assert "This turn changed code that other files use, so reviewers test" in reason


def test_a_turn_with_only_trivial_edits_is_not_held(turn):
    turn.edits(("queue.py", "trivial"), ("worker.py", "trivial"))

    assert turn.stop() == {"systemMessage": NOT_NEEDED}
    assert turn.asked() == []
    assert not (turn.session / "review.json").exists()


def test_a_turn_without_edits_shows_nothing(turn):
    assert turn.stop() == {}


def test_edits_that_could_not_be_checked_end_the_turn_with_a_line(turn):
    turn.edits(("sender.py", "unknown", "enola_no_answer"), ("queue.py", "trivial"))

    assert turn.stop() == {"systemMessage": COULD_NOT}
    assert turn.asked() == [], "only an index that was behind is waited for"
    assert turn.events("decided")[-1]["decision"] == "review_unknown"


# -- A large change (SDK-2161) ------------------------------------------------------------------


def test_an_edit_too_large_to_ask_about_holds_the_turn_for_a_review(turn):
    # More symbols changed than were asked about, and none of those asked has a user
    # elsewhere: before SDK-2161 this ended the turn with "couldn't check".
    turn.edits(("sender.py", "unknown", "too_many_symbols"), ("queue.py", "trivial"))

    output = turn.stop()

    assert output["decision"] == "block"
    assert output["systemMessage"] == (
        "Cognee · reviewing 2 changed files before Claude finishes (behaviour, cross-system)"
    )
    assert "This turn changed a lot of code, so reviewers test the whole change" in output["reason"]
    assert turn.review()["turns"][PROMPT]["why"] == ["large"]
    decided = turn.events("decided")[-1]
    assert (decided["decision"], decided["why"]) == ("hold", ["large"])
    assert turn.asked(STATUS) == [], "a change that is reviewed anyway waits for no index"


def test_a_code_file_changed_by_more_than_100_lines_in_a_turn_is_reviewed(turn):
    # Two trivial edits to one file, 60 and 41 lines added and removed.
    turn.edits(("sender.py", "trivial", "", 60), ("sender.py", "trivial", "", 41))

    output = turn.stop()

    assert output["decision"] == "block"
    assert turn.events("decided")[-1]["why"] == ["large"]


def test_what_makes_a_change_large(review, checkout):
    def why(*edits):
        """``(file, verdict, reason, lines[, lines_from])`` for each edit, in order."""
        rows = [
            {
                "path": str(checkout / name),
                "verdict": verdict,
                "reason": reason,
                "lines": lines,
                **({"lines_from": more[0]} if more else {}),
            }
            for name, verdict, reason, lines, *more in edits
        ]
        return review.why_review(rows)

    assert why(("a.py", "trivial", "", 100)) == []
    assert why(("a.py", "trivial", "", 70), ("b.py", "trivial", "", 70)) == [], "per file"
    assert why(("a.py", "trivial", "", 101)) == ["large"]
    assert why(("a.sql", "unknown", "not_indexed", 101)) == ["large"], "code enola does not read"
    assert why(("README.md", "trivial", "not_code", 500)) == [], "not code"
    assert why(("a.py", "unknown", "too_many_symbols", 3)) == ["large"]
    assert why(("a.py", "nontrivial", "", 101)) == ["shared", "large"]
    assert why(("a.py", "unknown", "index_behind", 0)) == []
    assert why(("a.py", "trivial", "", None)) == [], "an edit recorded without its lines"
    assert why(("a.py", "unknown", "index_behind", 300, "new_file")) == [], "a file it created"
    # A command counts its own change, added to the edits'; one that put the file back
    # as the last commit has it takes the place of what was counted before it.
    command = ("a.py", "unknown", "index_behind", 11, "command")
    assert why(("a.py", "trivial", "", 90, "edit"), command) == ["large"]
    assert why(("a.py", "trivial", "", 90, "edit"), ("a.py", "unknown", "", 0, "not_counted")) == []
    restored = ("a.py", "unknown", "restored", 0, "last_commit")
    assert why(("a.py", "trivial", "", 150, "edit"), restored) == []
    assert why(restored, ("a.py", "trivial", "", 101)) == ["large"]
    # A file these turns created never counts, whatever is done to it after; what was
    # counted before it was created, such as its removal, still does.
    created = ("a.py", "unknown", "not_indexed", 60, "new_file")
    assert why(created, ("a.py", "trivial", "", 120, "edit")) == []
    assert why(created, ("a.py", "unknown", "", 120, "command")) == []
    removed = ("a.py", "unknown", "deleted", 150, "command")
    assert why(removed, created) == ["large"]


def test_an_edit_the_index_was_behind_for_is_classified_once_the_index_holds_it(turn):
    turn.edits(("sender.py", "unknown", "index_behind"), ("queue.py", "trivial"))
    turn.index("sender.py")
    turn.replace(verdicts={"sender.py": "nontrivial"})

    output = turn.stop()

    assert output["decision"] == "block"
    assert "reviewing 2 changed files" in output["systemMessage"]
    # One refresh, for the reviewers: the index already held the file at the wait's first
    # look, so the wait asked for none, and the hold did.
    assert turn.asked() == [{"checkout": str(turn.root)}]
    assert turn.asked(STATUS)[0]["files"] == ["src/sender.py"]
    assert turn.events("index_waited")[-1]["current"] is True


def test_an_edit_the_index_was_behind_for_can_turn_out_trivial(turn):
    turn.edits(("sender.py", "unknown", "index_behind"))
    turn.index("sender.py")
    turn.replace(verdicts={"sender.py": "trivial"})

    assert turn.stop() == {"systemMessage": NOT_NEEDED}


def test_an_index_that_does_not_catch_up_is_waited_for_a_bounded_time(turn):
    turn.edits(("sender.py", "unknown", "index_behind"))
    turn.index("sender.py", stale=True, refreshing=True)
    turn.replace(verdicts={})

    started = time.monotonic()
    output = turn.stop(env={"COGNEE_REVIEW_INDEX_WAIT": "0.6"})

    assert time.monotonic() - started < 10
    assert output == {"systemMessage": NOT_IN_TIME}
    waited = turn.events("index_waited")[-1]
    assert waited["current"] is False and waited["waited_s"] >= 0.5
    assert turn.events("decided")[-1]["late"] is True


def test_an_index_that_cannot_be_asked_is_not_waited_for(turn):
    turn.edits(("sender.py", "unknown", "index_behind"))
    turn.index(last_error="snapshot failed")
    turn.replace(verdicts={})

    assert turn.stop(env={"COGNEE_REVIEW_INDEX_WAIT": "5"}) == {"systemMessage": COULD_NOT}
    assert turn.events("index_waited")[-1]["waited_s"] < 2


def test_the_review_keeps_to_its_budget_at_one_stop(turn):
    """The index catches up, and the classification has no time left: the Stop ends in
    its budget, says so, and the rest of the turn's end still runs."""
    turn.edits(("sender.py", "unknown", "index_behind"))
    turn.index("sender.py")
    turn.replace(verdicts={"sender.py": "nontrivial"}, classify_seconds=30, stop_seconds=1.5)

    started = time.monotonic()
    output = turn.stop(env={"COGNEE_REVIEW_INDEX_WAIT": "10"})

    assert time.monotonic() - started < 8
    assert output == {"systemMessage": NOT_IN_TIME}


def _test_file(turn, changed_ago: float = 60) -> str:
    """A test file of ``src/``, last changed ``changed_ago`` seconds ago: enola leaves
    such files out of its index (SDK-2155)."""
    path = turn.root / "src" / "test_sender.py"
    path.write_text("def test_sender():\n    assert True\n", encoding="utf-8")
    then = time.time() - changed_ago
    os.utime(path, (then, then))
    return path.name


def _reasons(turn) -> dict:
    edits = turn.records.read_turn_edits(SESSION, PROMPT)["edits"]
    return {Path(edit["path"]).name: (edit["verdict"], edit["reason"]) for edit in edits}


def test_a_turn_says_when_the_code_index_is_why_nothing_was_checked(turn):
    turn.edits(("sender.py", "unknown", "enola_unavailable"))
    assert turn.stop() == {"systemMessage": COULD_NOT + " (the code index is not working)"}


def test_a_file_the_index_leaves_out_is_not_waited_for(turn):
    # Seen with a real server: three Stops in a row waited 10 s for a test file and
    # ended with "the code index didn't catch up in time for tests/test_orders.py".
    name = _test_file(turn)
    turn.edits((name, "unknown", "index_behind"), ("queue.py", "trivial"))
    # The last build started after the file changed, is over, and has no code of it.
    # A second later: on Windows st_ctime is the file's creation time, and time.time()
    # ticks every 15.6 ms there, so "now" can equal the moment the file was written.
    turn.server.set_enola_index({}, indexed_at=time.time() + 1)
    turn.replace(verdicts={})

    started = time.monotonic()
    output = turn.stop(env={"COGNEE_REVIEW_INDEX_WAIT": "10"})

    assert time.monotonic() - started < 5
    assert output == {
        "systemMessage": "Cognee · no review: couldn't check who uses the edits in " + name
    }
    assert _reasons(turn)[name] == ("unknown", "not_indexed")
    waited = turn.events("index_waited")[-1]
    assert (waited["current"], waited["left_out"]) == (True, 1)
    assert turn.events("decided")[-1]["late"] is False
    # The first look settled every file: no build is asked for, since nothing would read it.
    assert turn.asked() == []


def test_an_edit_to_a_test_file_does_not_keep_a_shared_change_from_its_review(turn):
    name = _test_file(turn)
    turn.edits(("sender.py", "unknown", "index_behind"), (name, "unknown", "index_behind"))
    sender = turn.root / "src" / "sender.py"
    # A second later than the test file's creation (see the test above).
    turn.server.set_enola_index({"src/sender.py": _hash(sender)}, indexed_at=time.time() + 1)
    turn.replace(verdicts={"sender.py": "nontrivial"})

    output = turn.stop(env={"COGNEE_REVIEW_INDEX_WAIT": "10"})

    assert output["decision"] == "block"
    assert _reasons(turn) == {
        "sender.py": ("nontrivial", ""),
        name: ("unknown", "not_indexed"),
    }


def test_a_file_changed_after_the_last_build_is_still_waited_for(turn):
    name = _test_file(turn, changed_ago=0)
    turn.edits((name, "unknown", "index_behind"))
    # The build started before the change: a new one may still hold it.
    turn.server.set_enola_index({}, indexed_at=time.time() - 60)
    turn.replace(verdicts={})

    output = turn.stop(env={"COGNEE_REVIEW_INDEX_WAIT": "0.6"})

    assert output == {
        "systemMessage": "Cognee · no review: the code index didn't catch up in time for " + name
    }
    assert _reasons(turn)[name] == ("unknown", "index_behind")
    waited = turn.events("index_waited")[-1]
    assert (waited["current"], waited["left_out"]) == (False, 0)
    assert waited["waited_s"] >= 0.5


def test_a_build_that_ends_during_the_wait_shows_the_file_left_out(turn):
    # The ordinary case in a large checkout: a build runs at Stop's first look, and
    # while it runs the server cannot tell a file it leaves out from one it is behind on.
    name = _test_file(turn)
    turn.edits((name, "unknown", "index_behind"))
    turn.server.set_enola_index({}, refreshing=True, indexed_at=time.time() - 60)
    turn.replace(verdicts={})

    def end_the_build() -> None:
        # Once Stop has looked and asked for its build, the build ends: it started after
        # the file changed (a second later, see the test above), and has no code of it.
        give_up = time.monotonic() + 10
        while not turn.asked() and time.monotonic() < give_up:
            time.sleep(0.05)
        turn.server.set_enola_index({}, indexed_at=time.time() + 1)

    build = threading.Thread(target=end_the_build, daemon=True)
    build.start()
    started = time.monotonic()
    output = turn.stop(env={"COGNEE_REVIEW_INDEX_WAIT": "10"})
    build.join(timeout=10)

    assert time.monotonic() - started < 5
    assert output == {
        "systemMessage": "Cognee · no review: couldn't check who uses the edits in " + name
    }
    assert _reasons(turn)[name] == ("unknown", "not_indexed")
    waited = turn.events("index_waited")[-1]
    assert (waited["current"], waited["left_out"]) == (True, 1)
    assert len(turn.asked()) == 1


def test_the_line_names_only_the_files_still_behind(turn):
    # sender.py stays behind (the index holds an older version), and the wait runs out;
    # the test file the index leaves out still gets its reason, and is not named.
    name = _test_file(turn)
    turn.edits(("sender.py", "unknown", "index_behind"), (name, "unknown", "index_behind"))
    turn.server.set_enola_index({"src/sender.py": "0" * 64}, indexed_at=time.time() + 1)
    turn.replace(verdicts={})

    output = turn.stop(env={"COGNEE_REVIEW_INDEX_WAIT": "0.6"})

    assert output == {
        "systemMessage": "Cognee · no review: the code index didn't catch up in time for sender.py"
    }
    assert _reasons(turn) == {
        "sender.py": ("unknown", "index_behind"),
        name: ("unknown", "not_indexed"),
    }
    waited = turn.events("index_waited")[-1]
    assert (waited["current"], waited["left_out"]) == (False, 1)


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
        {"COGNEE_BASE_URL": "https://tenant.cognee.example"},  # Cognee Cloud
    ],
    ids=["area-off", "coding-memory-off", "cloud"],
)
def test_the_area_is_off_without_its_switches_or_a_local_index(turn, env):
    turn.edits(("sender.py", "nontrivial"))

    assert turn.stop(env=env) == {}
    assert not (turn.session / "review.json").exists()


def test_a_checkout_that_is_not_indexed_is_not_reviewed(turn, tmp_path):
    turn.edits(("sender.py", "nontrivial"))

    assert turn.stop(cwd=str(tmp_path)) == {}
    assert turn.events("decided")[-1]["decision"] == "off"


def test_a_subfolder_that_is_indexed_is_reviewed_in_its_git_checkout(
    claude, temp_home, repo, mock_server, records, isolated_modules
):
    """The edits area names the index, git and the check scripts' folder by the git
    checkout of the folder the user indexed: so does the review."""
    root = repo.resolve()
    _index(claude, isolated_modules, mock_server, root, root / "src")
    turn = Turn(claude, temp_home, root, mock_server, records)
    turn.cwd = root / "src"  # Claude works in the folder that was indexed

    assert held(turn)["decision"] == "block"

    assert turn.review()["turns"][PROMPT]["root"] == str(root)
    assert turn.asked() == [{"checkout": str(root)}]
    script = str(root / ".cognee" / "adhoc" / "check_sender.py")
    assert turn.tool(BEHAVIOUR, "behaviour", "Write", file_path=script, content="x") == {}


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
        monkeypatch.setattr(hook, "_review_at_stop", lambda payload, waiting=(): decision)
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
    assert turn.review()["turns"][PROMPT]["security"] == ["word permission in src/sender.py"]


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
        ("    return requests.get(url)", "api requests.get"),
        ("    cursor.execute('DELETE FROM jobs')", "api delete from"),
        ("    token = settings.API_KEY", "word api_key"),
        ("    with open(path) as stream:", "api open("),
        ("    client = httpx.AsyncClient(timeout=5)", "api httpx.asyncclient("),
        ("    pool.submit(shutil.rmtree, path)", "api shutil.rmtree"),
        ("    from urllib.request import urlopen", "api urllib"),
        ("    return role", "word role"),
        ("    raise Unauthorized", "word authoriz"),
        ("        tenant,", "word tenant"),
        ('    if user["role"] != "admin":', "word role"),
        ('    key = os.environ["API_KEY"]', "word api_key"),
        ('    token = request.headers.get("X-Api-Key")', "word api-key"),
        ('    post("https://example.com/a", key=secret)', "word secret"),
        ("    **auth_headers(tenant),", "word tenant"),
        ("    DELETE FROM sessions", "api delete from"),
        ('    db.one("SELECT * FROM docs WHERE tenant_id = %s", key)', "word tenant"),
    ],
)
def test_file_network_deletion_and_credentials_call_for_the_security_reviewer(
    turn, review, line, reason
):
    (turn.root / "src" / "sender.py").write_text("def sender():\n" + line + "\n", encoding="utf-8")

    assert review.security_reasons(str(turn.root), ["src/sender.py"]) == [
        reason + " in src/sender.py"
    ]


@pytest.mark.parametrize(
    "line",
    [
        "    # the caller needs the read permission",
        "    raise ValueError('no read permission')",
        '    """Checks the permission of the user."""',
        "    A credential that never synced has no entry. Like the others, only",
        "    cannot read raises ``PermissionDeniedError`` rather than matching nothing.",
        "import httpx",
        "    def handler(request: httpx.Request) -> None:",
        "    except httpx.HTTPError:",
        "    return 1  # uses httpx. Sends nothing",
    ],
)
def test_a_word_or_a_module_that_decides_nothing_does_not_call_for_the_security_reviewer(
    turn, review, line
):
    """A comment, what a string says, a docstring's sentence, a plain import and a
    type are not code that decides who may do what, or that reaches a file or the
    network: each of these lines called for the security reviewer before."""
    (turn.root / "src" / "sender.py").write_text("def sender():\n" + line + "\n", encoding="utf-8")

    assert review.security_reasons(str(turn.root), ["src/sender.py"]) == []


@pytest.mark.parametrize(
    ("name", "line", "reason"),
    [
        ("db/drop.sql", "DROP TABLE users;", "api drop table"),
        ("db/drop.sql", "DELETE FROM sessions;", "api delete from"),
        ("db/drop.sql", "TRUNCATE accounts;", "api truncate"),
        ("web/a.ts", "if (session['permissions'].includes('write')) {", "word permission"),
        ("web/a.ts", 'post("https://example.com/a", secret)', "word secret"),
    ],
)
def test_a_migration_and_a_name_in_quotes_call_for_the_security_reviewer(
    turn, review, name, line, reason
):
    (turn.root / name).parent.mkdir(parents=True, exist_ok=True)
    (turn.root / name).write_text(line + "\n", encoding="utf-8")

    assert review.security_reasons(str(turn.root), [name]) == [reason + " in " + name]


def test_tests_and_documents_never_call_for_the_security_reviewer(turn, review):
    risky = "def clean(user, path):\n    if user.has_permission('rm'):\n        os.remove(path)\n"
    names = [
        "tests/test_clean.py",
        "src/tests/helpers.py",
        "src/clean_test.go",
        "web/clean.spec.ts",
        "tests/auth/conftest.py",
        "docs/security/permissions.md",
    ]
    for name in names:
        (turn.root / name).parent.mkdir(parents=True, exist_ok=True)
        (turn.root / name).write_text(risky, encoding="utf-8")

    assert review.security_reasons(str(turn.root), names) == []
    # The same lines in the product's code, and a role in a configuration file, do.
    (turn.root / "src" / "sender.py").write_text(risky, encoding="utf-8")
    (turn.root / "roles.yaml").write_text("admin:\n  roles: [owner]\n", encoding="utf-8")
    assert review.security_reasons(str(turn.root), ["roles.yaml"]) == ["word roles in roles.yaml"]
    assert review.security_reasons(str(turn.root), [*names, "src/sender.py"]) == [
        "word permission in src/sender.py",
        "api os.remove in src/sender.py",
    ]


#: The session this was narrowed for (2026-12-20, cognee SDK): both of its reviews
#: logged ``"security": ["word permission", "api httpx."]``. Lines of that change: the
#: router lost its own permission call (it moved to another module), and a new test
#: mocked the HTTP client.
ROUTER_BEFORE = """\
from cognee.modules.users.permissions.methods.get_specific_user_permission_datasets import (
    get_specific_user_permission_datasets,
)


async def runs(user_id, dataset_id):
    permitted_datasets = await get_specific_user_permission_datasets(
        user_id, "read", [dataset_id]
    )
    return permitted_datasets
"""
ROUTER_AFTER = """\
from cognee.modules.operations.run_visibility import visible_dataset_ids


async def runs(user_id, dataset_id):
    return await visible_dataset_ids(user_id, dataset_id)
"""
MOCKED_CLIENT_TEST = """\
import httpx


def test_reports(monkeypatch, client):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"since": "s", "until": "u"})

    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"detail": "no read permission"})

    monkeypatch.setattr(client, "client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
"""


def test_the_trigger_lists_of_the_session_this_was_narrowed_for(turn, review):
    router, test = "cognee/api/get_activity_router.py", "cognee-mcp/tests/test_memory_reports.py"
    for name in (router, test):
        (turn.root / name).parent.mkdir(parents=True, exist_ok=True)
    (turn.root / router).write_text(ROUTER_BEFORE, encoding="utf-8")
    git(turn.root, "add", "-A")
    git(turn.root, "commit", "-q", "-m", "the router asks for the permission itself")
    (turn.root / test).write_text(MOCKED_CLIENT_TEST, encoding="utf-8")

    # The new test alone. Before: ["word permission", "api httpx."], for a message a
    # mocked answer holds and for the type of a mocked request.
    assert review.security_reasons(str(turn.root), [test]) == []

    # With the router's change, as in the session. Before: ["word permission",
    # "api httpx."] again. The reviewer is still asked for, since the change moved a
    # permission check, and the reason names the file that holds it.
    (turn.root / router).write_text(ROUTER_AFTER, encoding="utf-8")
    assert review.security_reasons(str(turn.root), [router, test]) == [
        "word permission in " + router
    ]


def test_a_new_file_under_an_auth_path_calls_for_the_security_reviewer(turn, review):
    (turn.root / "src" / "auth").mkdir()
    (turn.root / "src" / "auth" / "rules.py").write_text("LIMIT = 3\n", encoding="utf-8")

    assert review.security_reasons(str(turn.root), ["src/auth/rules.py"]) == [
        "path src/auth/rules.py"
    ]
    # LIMIT = 3 names no permission and reaches nothing: the path is the only reason.


# -- The review's inputs: one record of the turn, written once -----------------------------------


def _inputs(turn, prompt=PROMPT) -> dict:
    path = Path(turn.review()["turns"][prompt]["inputs"])
    return json.loads(path.read_text(encoding="utf-8"))


def _inputs_path(turn, prompt: str) -> Path:
    return turn.session / "review-inputs" / (hashlib.sha256(prompt.encode()).hexdigest() + ".json")


def _begin(claude, isolated_modules, root, prompt=PROMPT):
    """The prompt hook's record of the turn's start (``_coding_memory.begin_turn``)."""
    memory = isolated_modules(claude, "_coding_memory")
    memory.begin_turn(SESSION, "clean up temp files", str(root), prompt_id=prompt)
    return memory


def test_a_commit_in_the_turn_still_calls_for_the_security_reviewer(turn, claude, isolated_modules):
    start = git(turn.root, "rev-parse", "HEAD")
    _begin(claude, isolated_modules, turn.root)
    (turn.root / "src" / "sender.py").write_text("def sender(path):\n    os.remove(path)\n")
    git(turn.root, "commit", "-q", "-am", "the turn commits its edit")
    turn.edits(("sender.py", "nontrivial"))

    output = turn.stop()

    # Diffed from HEAD, the committed edit would be invisible: no security reviewer.
    assert "cognee-memory:cognee-review-security" in output["reason"]
    inputs = _inputs(turn)
    assert inputs["base_commit"] == start and inputs["base"] == "start"
    assert inputs["files"] == ["src/sender.py"]
    assert inputs["root"] == str(turn.root) and inputs["prompt_id"] == PROMPT
    decided = turn.events("decided")[-1]
    assert decided["base"] == "start"
    assert decided["security"] == ["api os.remove in src/sender.py"]


def test_without_its_own_start_record_the_base_is_head_not_another_prompts_commit(
    turn, claude, isolated_modules
):
    _begin(claude, isolated_modules, turn.root, prompt="prompt-0000")
    (turn.root / "src" / "worker.py").write_text("def worker():\n    return 2\n")
    git(turn.root, "commit", "-q", "-am", "the earlier prompt's work")

    held(turn)

    inputs = _inputs(turn)
    assert inputs["base"] == "head"
    assert inputs["base_commit"] == git(turn.root, "rev-parse", "HEAD")


def test_a_start_commit_that_is_not_in_the_checkout_is_not_used(turn, claude, isolated_modules):
    memory = _begin(claude, isolated_modules, turn.root)
    # The prompt's folder was another repository: its commit is unknown here.
    state = json.loads(memory.state_path(SESSION).read_text(encoding="utf-8"))
    state["turns"][-1]["start_commit"] = "f" * 40
    memory.state_path(SESSION).write_text(json.dumps(state), encoding="utf-8")

    held(turn)

    assert _inputs(turn)["base"] == "head"


def test_a_repository_without_a_commit_has_no_base_and_reads_the_files_whole(review, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    (empty / "job.py").write_text("def job(path):\n    os.remove(path)\n", encoding="utf-8")

    assert review._base_commit({}, PROMPT, str(empty), 5.0) == (None, "none")
    assert review.security_reasons(str(empty), ["job.py", "gone.py"], 5.0, None) == [
        "api os.remove in job.py"
    ]


def test_the_inputs_list_every_file_and_the_hold_previews_twenty(turn):
    names = [f"f{number:02}.py" for number in range(21)]
    turn.edits(*[(name, "nontrivial") for name in names])

    output = turn.stop()

    assert _inputs(turn)["files"] == [f"src/{name}" for name in names]
    reason = output["reason"]
    assert "src/f19.py and 1 more" in reason and "src/f20.py" not in reason
    assert str(_inputs_path(turn, PROMPT)) in reason
    assert "adhoc-runs.jsonl" not in reason


def test_the_inputs_keep_this_turns_finished_runs_and_never_change(turn):
    turn.session.mkdir(parents=True, exist_ok=True)

    def run(script, prompt=PROMPT, session=SESSION, exit_code=0, agent_id=""):
        row = {"script": script, "args": ["-q"], "exit_code": exit_code, "duration": 0.1}
        return json.dumps({**row, "session_id": session, "prompt_id": prompt, "agent_id": agent_id})

    manifest = turn.session / "adhoc-runs.jsonl"
    rows = [
        run(".cognee/adhoc/old_retry.py", prompt="prompt-0000"),
        run(".cognee/adhoc/empty_batch.py"),
        run(".cognee/adhoc/killed.py", exit_code=None),
        "{not json",
        run(".cognee/adhoc/elsewhere.py", session="another-session"),
        run(".cognee/adhoc/slow.py", exit_code=124, agent_id="a-sub"),
    ]
    manifest.write_text("\n".join(rows) + "\n", encoding="utf-8")

    held(turn)

    path = _inputs_path(turn, PROMPT)
    # Recorded without the hashes of the changed files, as before they were kept: stale.
    kept = {"args": ["-q"], "stale": True}
    assert _inputs(turn)["runs"] == [
        {"script": ".cognee/adhoc/empty_batch.py", "exit_code": 0, "agent_id": "", **kept},
        {"script": ".cognee/adhoc/slow.py", "exit_code": 124, "agent_id": "a-sub", **kept},
    ]
    assert _inputs(turn)["runs_dropped"] == 0
    written = path.read_bytes()
    # A reviewer's own run and the Stop after the hold change nothing in the inputs.
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write(run(".cognee/adhoc/reviewer.py", agent_id=BEHAVIOUR) + "\n")
    turn.stop()
    assert path.read_bytes() == written


def test_a_run_made_before_a_changed_file_was_edited_again_is_stale(turn):
    """The session this is for: a reviewer ran a recorded script again that asserted
    what the code did before a later edit of the same turn changed it on purpose,
    and reported its failure as a problem."""
    turn.session.mkdir(parents=True, exist_ok=True)
    paths = {name: str(turn.root / "src" / name) for name in ("sender.py", "queue.py", "worker.py")}
    now = {path: _hash(Path(path)) for path in paths.values()}

    def run(script, files):
        row = {"script": script, "args": [], "exit_code": 0, "duration": 0.1, "files": files}
        return json.dumps({**row, "session_id": SESSION, "prompt_id": PROMPT, "agent_id": ""})

    rows = [
        # sender.py was edited after this run.
        run(".cognee/adhoc/before_the_edit.py", {**now, paths["sender.py"]: "0" * 64}),
        # worker.py had not been changed yet when this one ran.
        run(".cognee/adhoc/before_worker.py", {paths["sender.py"]: now[paths["sender.py"]]}),
        run(".cognee/adhoc/after_all.py", now),
    ]
    (turn.session / "adhoc-runs.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")

    held(turn)

    inputs = _inputs(turn)
    assert [(run["script"], run["stale"]) for run in inputs["runs"]] == [
        (".cognee/adhoc/before_the_edit.py", True),
        (".cognee/adhoc/before_worker.py", True),
        (".cognee/adhoc/after_all.py", False),
    ]
    assert all("files" not in run for run in inputs["runs"])
    [about_runs] = [note for note in inputs["notes"] if note.startswith("runs:")]
    assert "stale true ran against code that has changed since" in about_runs
    assert "A recorded script that fails now is never a problem by itself" in about_runs
    decided = turn.events("decided")[-1]
    assert decided["runs"] == 3 and decided["stale_runs"] == 2


@pytest.mark.parametrize("name", ["behaviour", "cross-system", "security"])
def test_each_reviewer_is_told_what_a_stale_run_and_a_passed_check_mean(claude, name):
    text = (claude.scripts_dir.parent / "agents" / f"cognee-review-{name}.md").read_text(
        encoding="utf-8"
    )

    assert "`stale`" in text and "`checks`" in text and "`notes`" in text
    assert "not a problem by itself" in text or "never a problem by itself" in text
    assert "judge" in text and "the code as it is now" in text
    assert "whose `unchanged` is true" in text and "do not test it again" in text
    # A problem the check proved on the code as it is now is Claude's to answer, once.
    assert "A conclusion with the verdict `problem`, in such an entry, was already reported" in text
    assert "do not list it, even when a test of your own shows the same thing" in text
    assert "what an entry with `unchanged` false concluded" in text
    if name == "behaviour":
        assert "A script that passed before and fails now is a problem" not in text
        assert "Report a `problem` only when a test of your own shows" in text


# -- What the check subagent already tested ------------------------------------------------------


def _checked(turn, request: str, *conclusions, prompt=PROMPT, agent="cognee-check") -> None:
    """The check subagent returns in the foreground: the ``Agent`` call's PostToolUse."""
    content = [{"type": "text", "text": answer(*conclusions)}]
    _handover(
        turn,
        "PostToolUse",
        prompt,
        tool_name="Agent",
        tool_input={"subagent_type": "cognee-memory:" + agent, "prompt": request},
        tool_response={
            "content": content,
            "agentId": CHECKER,
            "totalTokens": 1,
            "totalDurationMs": 1,
        },
    )


SKIPPED = ("empty batches are skipped", "passed")
NO_BEHAVIOUR = "Cognee · reviewing 3 changed files before Claude finishes (cross-system)"


def test_shared_code_a_check_passed_on_is_not_given_to_the_behaviour_reviewer(turn):
    """The session this is for: the check subagent had tested the shared edits of the
    turns, and the behaviour reviewer then tested the same change again."""
    turn.edits(("sender.py", "nontrivial"), ("queue.py", "trivial"), ("worker.py", "trivial"))
    _checked(turn, "skip empty batches. Changed: src/sender.py, src/queue.py.", SKIPPED)

    output = turn.stop()

    assert NO_BEHAVIOUR in output["systemMessage"]
    assert "cognee-review-behaviour" not in output["reason"]
    assert "cognee-memory:cognee-review-cross-system" in output["reason"]
    state = turn.review()["turns"][PROMPT]
    assert state["reviewers"] == ["cross-system"] and state["shared_checked"] is True
    decided = turn.events("decided")[-1]
    assert decided["shared_checked"] is True and decided["checks"] == 1
    # The reviewers that do run are given what the check concluded.
    [check] = _inputs(turn)["checks"]
    assert check == {
        "agent": "cognee-check",
        "files": ["src/sender.py", "src/queue.py"],
        "unchanged": True,
        "conclusions": [
            {
                "conclusion": "empty batches are skipped",
                "command": "cognee-adhoc check.py",
                "output": "ok",
                "verdict": "passed",
            }
        ],
        "conclusions_dropped": 0,
    }
    [about_checks] = [note for note in _inputs(turn)["notes"] if note.startswith("checks:")]
    assert "unchanged true" in about_checks and "do not test it again" in about_checks


def _edit_sender_again(turn) -> None:
    (turn.root / "src" / "sender.py").write_text("def sender():\n    return 2\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("request_", "conclusions", "after"),
    [
        # An edit to the shared file after the check passed on it.
        ("Changed: src/sender.py", [SKIPPED], _edit_sender_again),
        # The check was not given the shared file.
        ("Changed: src/queue.py", [SKIPPED], None),
        # A longer path that ends like it is another file.
        ("Changed: vendor/src/sender.py and src/sender.py.bak", [SKIPPED], None),
        # A check that left something untested, found a problem, or tested nothing.
        ("Changed: src/sender.py", [SKIPPED, ("the retry still works", "unchecked")], None),
        ("Changed: src/sender.py", [SKIPPED, ("worker.py breaks", "problem")], None),
        ("Changed: src/sender.py", [], None),
    ],
)
def test_the_behaviour_reviewer_is_asked_for_unless_all_shared_code_was_checked_as_it_is(
    turn, request_, conclusions, after
):
    turn.edits(("sender.py", "nontrivial"), ("queue.py", "trivial"), ("worker.py", "trivial"))
    _checked(turn, request_, *conclusions)
    if after:
        after(turn)

    output = turn.stop()

    assert STARTED in output["systemMessage"]
    state = turn.review()["turns"][PROMPT]
    assert state["reviewers"] == ["behaviour", "cross-system"]
    assert state["shared_checked"] is False
    if after:
        assert [check["unchanged"] for check in _inputs(turn)["checks"]] == [False]


@pytest.mark.parametrize("fixed", [False, True])
def test_a_problem_the_check_proved_reaches_the_reviewers_with_whether_the_code_changed(
    turn, fixed
):
    """The session this is for: the check proved a problem, Claude answered it without
    an edit, and a reviewer then reported the same problem a second time."""
    turn.edits(("sender.py", "nontrivial"), ("queue.py", "trivial"), ("worker.py", "trivial"))
    _checked(turn, "Changed: src/sender.py", SKIPPED, ("a row without get fails", "problem"))
    if fixed:
        _edit_sender_again(turn)

    turn.stop()

    inputs = _inputs(turn)
    [check] = inputs["checks"]
    # Not edited since: the problem stands as the check reported it, and is not
    # reported again. Edited since: a reviewer tests whether it is still there.
    assert check["unchanged"] is not fixed
    assert [(each["conclusion"], each["verdict"]) for each in check["conclusions"]] == [
        ("a row without get fails", "problem"),
        SKIPPED,
    ]
    [about_checks] = [note for note in inputs["notes"] if note.startswith("checks:")]
    assert "A conclusion with the verdict problem, in such an entry, was already" in about_checks
    assert "do not test it again and do not list it" in about_checks


def test_an_input_nothing_produces_reported_as_unchecked_is_not_counted_as_a_problem(turn):
    """What the rules now ask of a subagent that found such an input, as the plugin
    counts it: the check approves, and the review finds no problem."""
    made_up = ("a row without get fails; nothing in the repository produces one", "unchecked")
    turn.edits(("sender.py", "nontrivial"), ("queue.py", "trivial"), ("worker.py", "trivial"))
    _checked(turn, "Changed: src/sender.py", SKIPPED, made_up)

    turn.stop()

    [returned] = [each for each in turn.events("returned") if each.get("agent") == "cognee-check"]
    assert (returned["problem"], returned["passed"], returned["unchecked"]) == (0, 1, 1)
    [check] = _inputs(turn)["checks"]
    assert [each["verdict"] for each in check["conclusions"]] == ["unchecked", "passed"]


@pytest.mark.parametrize(
    "name", ["check", "review-behaviour", "review-cross-system", "review-security"]
)
def test_each_subagent_that_tests_ties_a_problem_to_an_input_something_produces(claude, name):
    text = (claude.scripts_dir.parent / "agents" / f"cognee-{name}.md").read_text(encoding="utf-8")

    assert "A `problem` also needs an input that something real gives the code" in text
    for producer in ("a caller in the repository", "one of its tests", "documented to accept"):
        assert producer in text
    assert "the user's request" in text
    assert "A failure that needs an input nothing produces is not a `problem`" in text


def test_the_inputs_keep_a_limited_number_of_conclusions_the_problems_first(turn):
    """Every reviewer reads all of them."""
    turn.edits(("sender.py", "nontrivial"))
    for n in range(21):
        _checked(turn, "Changed: src/sender.py", (f"return {n}", "passed"))
    passed = [(f"passed {n}", "passed") for n in range(20)]
    late = [("left open", "unchecked"), ("it breaks", "problem")]
    _checked(turn, "Changed: src/sender.py", *passed, *late)

    turn.stop()

    inputs = _inputs(turn)
    assert (len(inputs["checks"]), inputs["checks_dropped"]) == (20, 2)
    assert inputs["checks"][0]["conclusions"][0]["conclusion"] == "return 2"
    last = inputs["checks"][-1]
    names = [each["conclusion"] for each in last["conclusions"]]
    assert names == ["it breaks", "left open", *(f"passed {n}" for n in range(18))]
    assert last["conclusions_dropped"] == 2


def test_a_large_change_keeps_its_behaviour_reviewer_whatever_the_check_said(turn):
    turn.edits(("sender.py", "nontrivial", "", 101), ("queue.py", "trivial"))
    _checked(turn, "Changed: src/sender.py", SKIPPED)

    turn.stop()

    state = turn.review()["turns"][PROMPT]
    assert state["why"] == ["shared", "large"]
    assert state["reviewers"] == ["behaviour", "cross-system"]


def test_the_edit_subagents_own_tests_do_not_stand_for_a_check(turn):
    turn.edits(("sender.py", "nontrivial"))
    _checked(turn, "Change src/sender.py", SKIPPED, agent="cognee-edit")

    turn.stop()

    assert turn.review()["turns"][PROMPT]["reviewers"] == ["behaviour", "cross-system"]


def test_a_check_started_in_the_background_counts_the_code_it_started_from(turn):
    """A file edited while the check worked was not what it tested."""
    turn.edits(("sender.py", "nontrivial"))
    _handover(
        turn,
        "PostToolUse",
        PROMPT,
        tool_name="Agent",
        tool_input={"subagent_type": "cognee-memory:cognee-check", "prompt": "src/sender.py"},
        tool_response={"status": "async_launched", "isAsync": True, "agentId": CHECKER},
    )
    _edit_sender_again(turn)
    _ends(turn, "cognee-check", CHECKER, PROMPT)

    turn.stop(background_tasks=[])

    state = turn.review()["turns"][PROMPT]
    assert state["reviewers"] == ["behaviour", "cross-system"]
    [check] = _inputs(turn)["checks"]
    assert check["files"] == ["src/sender.py"] and check["unchanged"] is False


def test_inputs_that_cannot_be_written_leave_no_hold(turn):
    turn.session.mkdir(parents=True, exist_ok=True)
    (turn.session / "review-inputs").write_text("a file where the folder goes", encoding="utf-8")

    output = held(turn)

    assert "decision" not in output
    assert turn.holds()[f"{PROMPT}:review"] == {"outcome": "no_review"}
    assert not (turn.session / "review.json").exists() or PROMPT not in turn.review()["turns"]
    assert turn.events("failed")[-1]["step"] == "inputs"


def test_the_inputs_of_a_turn_no_longer_kept_are_removed(turn):
    prompts = [f"prompt-{number:04}" for number in range(9)]
    for prompt in prompts:
        turn.edits(("sender.py", "nontrivial"), prompt=prompt)
        assert turn.stop(prompt_id=prompt)["decision"] == "block"

    assert not _inputs_path(turn, prompts[0]).exists()
    assert all(_inputs_path(turn, prompt).exists() for prompt in prompts[1:])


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
    assert turn.holds()[f"{PROMPT}:review"] == {"outcome": "reviewed"}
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


@pytest.mark.skipif(os.name == "nt", reason="os.execv starts a new process on Windows (SDK-1010)")
def test_the_review_line_reaches_the_user_with_the_plugin_venv_installed(turn):
    # Seen on a real machine (SDK-2156): with the plugin venv installed, the Stop that
    # closed the review re-execed into it after reading its payload, and the new
    # process, with nothing to read, printed nothing.
    received = install_venv_stub(turn.home, run=True)
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
    turn.returns(BEHAVIOUR, "behaviour", ("retries stop after the first failure", "problem"))
    turn.returns(CROSS, "cross-system", ("worker.py accepts it", "passed"))

    into_venv = {"COGNEE_PLUGIN_IN_VENV": "0", "COGNEE_LEARNING_SIGNALS": "log"}
    output = turn.stop(active=True, env=into_venv)

    assert output["systemMessage"].startswith("Cognee · review found 1 problem · ")
    assert read_starts(received) == [], "the hook stays where it read its payload"
    # The rest of the turn's end ran too: the proved problem is its learning signal.
    assert [d["signal"] for d in turn.events("coding_learning_signal")] == ["review_problem"]


@pytest.mark.parametrize(
    "conclusions",
    [(("the batch is sent in order", "unchecked"),), ()],
    ids=["every-conclusion-unchecked", "empty-lists"],
)
def test_a_review_that_tested_nothing_does_not_pass(turn, conclusions):
    # Every reviewer returned a list the parser reads, with no problem in it, and not one
    # conclusion was tested: an unchecked conclusion is never a pass.
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
        turn.returns(agent_id, name, *conclusions)

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review incomplete · no conclusions tested"
    }
    assert turn.events("result")[-1]["outcome"] == "incomplete"
    assert turn.holds()[f"{PROMPT}:review"] == {"outcome": "incomplete"}


def test_claude_ending_the_turn_without_reviewers_says_the_review_did_not_run(turn):
    held(turn)

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review didn't run: Claude started no reviewer"
    }
    result = turn.events("result")[-1]
    assert (result["outcome"], result["reviewers_started"]) == ("no_review", 0)
    assert turn.holds()[f"{PROMPT}:review"] == {"outcome": "no_review"}


def test_a_reviewer_still_running_at_the_next_stop_ends_the_turn_as_unfinished(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review incomplete · behaviour passed, cross-system still working"
    }
    assert turn.events("result")[-1]["outcome"] == "incomplete"
    assert turn.holds()[f"{PROMPT}:review"] == {"outcome": "incomplete"}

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


def test_a_reviewer_claude_did_not_start_is_named_as_not_run(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review incomplete · behaviour passed, cross-system didn't run"
    }


def test_a_reviewer_started_twice_does_not_stand_for_one_never_started(turn):
    held(turn)
    for agent_id in (BEHAVIOUR, SECURITY):  # two runs of the behaviour reviewer
        turn.start(agent_id, "behaviour")
        turn.returns(agent_id, "behaviour", ("the batch is sent in order", "passed"))

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review incomplete · behaviour passed, cross-system didn't run"
    }
    assert turn.events("result")[-1]["outcome"] == "incomplete"


def test_reviewers_that_return_no_list_give_no_result(turn):
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
        turn.returns(agent_id, name, text="All good, I think.")

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review incomplete · behaviour gave no readable list, "
        "cross-system gave no readable list"
    }
    assert [event["list"] for event in turn.events("reviewer_returned")] == [False, False]


def test_a_reviewer_that_handed_its_answer_back_is_read(turn, tmp_path):
    """Newer Claude Code versions have a subagent hand its answer back with the
    ``SubagentHandback`` tool, so its last message is that call and SubagentStop's
    ``last_assistant_message`` is empty (seen in a real session, where every reviewer
    "gave no readable list"). The answer is in the reviewer's transcript. A reviewer
    that ends on its own text is read from that text, as before."""
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))
    verdicts = (("worker.py accepts it", "passed"), ("api", "unchecked"))
    turn.start(CROSS, "cross-system")
    transcript = handback_transcript(tmp_path / f"agent-{CROSS}.jsonl", answer(*verdicts))
    turn.hook(
        "SubagentStop",
        agent_id=CROSS,
        agent_type="cognee-memory:cognee-review-cross-system",
        last_assistant_message="",
        agent_transcript_path=str(transcript),
    )

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review passed · 2 conclusions tested · 1 unchecked "
        "(behaviour, cross-system)"
    }
    returned = turn.events("reviewer_returned")
    assert [(each["list"], each["found_in"]) for each in returned] == [
        (True, "last_message"),
        (True, "transcript"),
    ]


def test_a_list_the_parser_refuses_is_not_a_passed_review(turn):
    """The conclusion parser refuses a whole list when one problem has no command: that
    reviewer gave no result, and the review does not pass on the other one alone."""
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
    turn.returns(BEHAVIOUR, "behaviour", text=answer(("retries never stop", "problem"), command=""))
    turn.returns(CROSS, "cross-system", ("worker.py accepts it", "passed"))

    assert turn.stop(active=True) == {
        "systemMessage": "Cognee · review incomplete · behaviour gave no readable list, "
        "cross-system passed"
    }
    assert turn.events("result")[-1]["outcome"] == "incomplete"


def test_a_proved_problem_leads_the_line_and_a_missing_list_follows(turn):
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
    turn.returns(BEHAVIOUR, "behaviour", ("retries never stop", "problem"))
    turn.returns(CROSS, "cross-system", text="All good, I think.")

    assert turn.stop(active=True) == {
        "systemMessage": 'Cognee · review found 1 problem · "retries never stop" · '
        "cross-system gave no readable list (behaviour, cross-system)"
    }


def test_the_review_lines_are_shown_whatever_the_turn_showed_before(turn, claude, isolated_modules):
    lines = isolated_modules(claude, "_turn_lines")
    for kind in ("lessons_given", "search_answered", "map_sent", "change_handed"):
        lines.admit_chat_line(SESSION, PROMPT, kind, "Cognee · " + kind)

    assert held(turn)["systemMessage"] == STARTED
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(BEHAVIOUR, "behaviour", ("retries never stop", "problem"))
    turn.returns(CROSS, "cross-system", ("worker.py accepts it", "passed"))
    output = turn.stop(active=True)

    assert output["systemMessage"].startswith("Cognee · review found 1 problem · ")


def test_a_record_that_cannot_be_written_still_ends_the_turn(turn, claude, isolated_modules):
    """The Stop after the hold cannot mark the review done: it still shows the result,
    releases the hold and lets the turn's end run."""
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
    turn.returns(BEHAVIOUR, "behaviour", ("retries never stop", "problem"))
    turn.returns(CROSS, "cross-system", ("worker.py accepts it", "passed"))
    locks = isolated_modules(claude, "_file_lock")

    with locks.file_lock(turn.session / "review.json.lock", timeout=1) as acquired:
        assert acquired
        output = turn.stop(active=True, env={"COGNEE_LEARNING_SIGNALS": "log"})

    assert output["systemMessage"].startswith("Cognee · review found 1 problem · ")
    assert turn.holds()[f"{PROMPT}:review"] == {"outcome": "reviewed"}
    assert turn.events("failed")[-1]["step"] == "close"
    assert turn.events("coding_learning_signal")[-1]["signal"] == "review_problem"


def test_a_review_the_user_interrupted_is_closed_at_the_next_prompt(turn, statusline):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    assert statusline._review(SESSION).startswith("review: behaviour working")

    # Esc: Claude Code runs no Stop, and the user types the next prompt.
    turn.hook("UserPromptSubmit", prompt_id="prompt-0002", prompt="skip that")

    assert statusline._review(SESSION) == ""
    assert turn.review()["turns"][PROMPT]["outcome"] == "interrupted"
    assert turn.holds()[f"{PROMPT}:review"] == {"outcome": "interrupted"}
    assert turn.events("result")[-1]["outcome"] == "interrupted"
    # The held turn's own next Stop, had it come, would not show anything again.
    assert turn.stop(active=True) == {}


# -- In the background (SDK-2158) --------------------------------------------------------------

EDITOR, CHECKER = "ab44444444444444d", "ab55555555555555e"
RUNNING = "Cognee · review running in the background (behaviour, cross-system)"


def _at_work(*agents) -> list:
    """Claude Code's ``background_tasks`` at Stop: these subagents still at work."""
    return [
        {
            "id": agent_id,
            "type": "subagent",
            "status": "running",
            "description": "work",
            "agent_type": "cognee-memory:" + agent,
        }
        for agent_id, agent in agents
    ]


def _report(turn, agent_id: str, name: str, prompt_id: str, *conclusions) -> None:
    """A reviewer's SubagentStop in the background: with the turn that brings its report."""
    turn.hook("UserPromptSubmit", prompt_id=prompt_id, prompt=f'<agent-message from="{agent_id}">')
    turn.hook(
        "SubagentStop",
        prompt_id=prompt_id,
        agent_id=agent_id,
        agent_type=f"cognee-memory:cognee-review-{name}",
        last_assistant_message=answer(*conclusions),
    )


def test_reviewers_in_the_background_keep_the_review_open_until_they_return(turn):
    """Claude Code runs the reviewers in the background: the turn ends while they work,
    and each report comes as a message in a turn of its own, whose prompt_id its
    SubagentStop carries. A real session ended the review "incomplete" 2 s after the
    reviewers started, and lost both returns."""
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    both = _at_work((BEHAVIOUR, "cognee-review-behaviour"), (CROSS, "cognee-review-cross-system"))

    assert turn.stop(active=True, background_tasks=both) == {"systemMessage": RUNNING}
    assert turn.events("result") == []
    assert turn.review()["turns"][PROMPT]["waiting"] is True

    # The prompt that brings the first report is not an interruption.
    _report(turn, BEHAVIOUR, "behaviour", "prompt-0002", ("the batch is sent in order", "passed"))
    assert "outcome" not in turn.review()["turns"][PROMPT]
    [returned] = turn.events("reviewer_returned")
    assert (returned["prompt_id"], returned["returned_in"], returned["held"]) == (
        PROMPT,
        "prompt-0002",
        True,
    )
    # That turn ends while the other reviewer works: nothing more is said.
    one = _at_work((CROSS, "cognee-review-cross-system"))
    assert turn.stop(prompt_id="prompt-0002", background_tasks=one) == {}

    _report(turn, CROSS, "cross-system", "prompt-0003", ("worker.py reads a gone field", "problem"))
    signals = {"COGNEE_LEARNING_SIGNALS": "log"}
    output = turn.stop(prompt_id="prompt-0003", background_tasks=[], env=signals)

    assert output["systemMessage"].startswith("Cognee · review found 1 problem · ")
    result = turn.events("result")[-1]
    assert (result["outcome"], result["stop_of"], result["problem"]) == (
        "reviewed",
        "prompt-0003",
        1,
    )
    assert turn.holds()[f"{PROMPT}:review"] == {"outcome": "reviewed"}
    # The problem is the signal of the turn whose Stop ended the review.
    assert [s["signal"] for s in turn.events("coding_learning_signal")] == ["review_problem"]
    assert turn.hook("UserPromptSubmit", prompt_id="prompt-0004", prompt="thanks") == {}


def test_a_review_whose_reviewers_are_no_longer_at_work_ends_at_that_stop(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))
    # Claude Code lists no reviewer at work: the other one was stopped, and the line says
    # so (not "still working", which it said while the plugin could not know better).
    assert turn.stop(active=True, background_tasks=[]) == {
        "systemMessage": "Cognee · review incomplete · behaviour passed, cross-system didn't return"
    }


def test_a_review_waits_for_its_reviewers_no_longer_than_its_time(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    working = _at_work((BEHAVIOUR, "cognee-review-behaviour"))
    assert turn.stop(active=True, background_tasks=working) == {
        "systemMessage": "Cognee · review running in the background (behaviour)"
    }
    turn.change_review(deadline=time.time() - 121)

    output = turn.stop(prompt_id="prompt-0002", background_tasks=working)

    assert output["systemMessage"].startswith(
        "Cognee · review incomplete · behaviour still working"
    )
    assert turn.events("result")[-1]["stop_of"] == "prompt-0002"


def test_a_turn_that_ends_while_the_review_waits_is_reviewed_after_it(turn):
    """While the reviewers work in the background the user can go on: a new request that
    changes shared code ends before the review does. Its edits were reviewed by
    nothing. Now its turn is deferred, and the Stop that ends the review starts the
    next one. A turn that brings a reviewer's report is not: what Claude fixes there
    handles the review's results, as in a turn the review held."""
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    both = _at_work((BEHAVIOUR, "cognee-review-behaviour"), (CROSS, "cognee-review-cross-system"))
    one = _at_work((CROSS, "cognee-review-cross-system"))
    assert turn.stop(active=True, background_tasks=both) == {"systemMessage": RUNNING}

    # A new request, whose turn ends while both reviewers work.
    turn.edits(("worker.py", "nontrivial"), prompt="prompt-0002")
    assert turn.stop(prompt_id="prompt-0002", background_tasks=both) == {}
    deferred = turn.events("decided")[-1]
    assert (deferred["decision"], deferred["reason"]) == ("deferred", "review_running")

    # The first report, and a fix Claude makes in that turn.
    _report(turn, BEHAVIOUR, "behaviour", "prompt-0003", ("the batch is sent in order", "passed"))
    turn.edits(("cli.py", "nontrivial"), prompt="prompt-0003")
    assert turn.stop(prompt_id="prompt-0003", background_tasks=one) == {}
    not_held = turn.events("decided")[-1]
    assert (not_held["decision"], not_held["reason"]) == ("not_held", "review_running")

    # The last report: its Stop ends the review and starts the next, of the request.
    _report(turn, CROSS, "cross-system", "prompt-0004", ("cli.py still parses", "passed"))
    output = turn.stop(prompt_id="prompt-0004", background_tasks=[])

    assert output["decision"] == "block"
    assert output["systemMessage"] == (
        "Cognee · review passed · 2 conclusions tested (behaviour, cross-system)\n"
        "Cognee · reviewing 1 changed file before Claude finishes (behaviour, cross-system)"
    )
    assert output["reason"].splitlines()[1].startswith("The last turns changed code")
    assert turn.events("result")[-1]["stop_of"] == "prompt-0004"
    decided = turn.events("decided")[-1]
    assert (decided["prompt_id"], decided["covered"]) == ("prompt-0004", ["prompt-0002"])
    inputs = json.loads(Path(turn.review()["turns"]["prompt-0004"]["inputs"]).read_text())
    assert (inputs["prompts"], inputs["files"]) == (["prompt-0002"], ["src/worker.py"])
    assert turn.review().get("deferred") == []


def test_the_turn_whose_stop_ends_the_review_is_reviewed_at_that_stop(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    both = _at_work((BEHAVIOUR, "cognee-review-behaviour"), (CROSS, "cognee-review-cross-system"))
    assert turn.stop(active=True, background_tasks=both) == {"systemMessage": RUNNING}
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))
    turn.returns(CROSS, "cross-system", ("cli.py still parses", "passed"))
    turn.edits(("worker.py", "nontrivial"), prompt="prompt-0002")

    output = turn.stop(prompt_id="prompt-0002", background_tasks=[])

    assert output["decision"] == "block"
    assert output["systemMessage"].splitlines()[0].startswith("Cognee · review passed")
    assert output["reason"].splitlines()[1].startswith("This turn changed code")
    assert "covered" not in turn.events("decided")[-1]


def test_the_result_is_decided_from_the_record_as_it_is_under_its_lock(turn, review):
    """A reviewer leaves Claude Code's list a moment before its SubagentStop writes its
    return. A Stop that read the record before that write decides under the record's
    lock, from the record as it is then: the return is in the result, not lost as
    "didn't return" with problems never given (SDK-2158 review)."""
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))
    read_before = turn.review()["turns"][PROMPT]
    turn.returns(CROSS, "cross-system", ("worker.py reads a gone field", "problem"))

    stop = review._after_hold(SESSION, PROMPT, read_before, {"background_tasks": []})

    assert stop.closed and stop.lines[0].startswith("Cognee · review found 1 problem · ")
    result = turn.events("result")[-1]
    assert (result["outcome"], result["reviewers_returned"], result["problem"]) == (
        "reviewed",
        2,
        1,
    )
    # The record holds the outcome decided with it.
    assert turn.review()["turns"][PROMPT]["outcome"] == "reviewed"


def test_a_return_written_after_the_result_is_late(turn, review):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))
    state = turn.review()["turns"][PROMPT]

    stop = review._after_hold(SESSION, PROMPT, state, {"background_tasks": []})
    turn.returns(CROSS, "cross-system", ("worker.py reads a gone field", "problem"))

    assert "cross-system didn't return" in stop.lines[0]
    [late] = turn.review()["late"]
    assert late["conclusion"] == "worker.py reads a gone field"
    # The same Stop again, from its old copy, does not end the review a second time.
    assert review._after_hold(SESSION, PROMPT, state, {"background_tasks": []}).lines == ()
    assert len(turn.events("result")) == 1


def _stops(turn, agent_id: str, name: str, prompt_id: str, text: str) -> None:
    """A reviewer's SubagentStop with ``text`` as its last message."""
    turn.hook(
        "SubagentStop",
        prompt_id=prompt_id,
        agent_id=agent_id,
        agent_type=f"cognee-memory:cognee-review-{name}",
        last_assistant_message=text,
    )


def test_a_reviewer_asked_to_hand_its_answer_back_counts_once(turn):
    """In auto mode a reviewer that ends without handing its answer back is asked to,
    and stops a second time: a real session logged its return twice (SDK-2158). The
    later stop replaces the earlier one, unless it lost the earlier one's list."""
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    both = _at_work((BEHAVIOUR, "cognee-review-behaviour"), (CROSS, "cognee-review-cross-system"))
    assert turn.stop(active=True, background_tasks=both) == {"systemMessage": RUNNING}
    # A list at its first stop; its hand-back stop ends on the tool call, with no text.
    listed = answer(("worker.py reads a gone field", "problem"))
    _stops(turn, BEHAVIOUR, "behaviour", "prompt-0002", listed)
    _stops(turn, BEHAVIOUR, "behaviour", "prompt-0002", "")
    # No list at its first stop; the list comes with the second.
    _stops(turn, CROSS, "cross-system", "prompt-0003", "Nothing breaks outside sender.py.")
    _stops(turn, CROSS, "cross-system", "prompt-0003", answer(("cli.py still parses", "passed")))

    output = turn.stop(prompt_id="prompt-0003", background_tasks=[])

    assert output["systemMessage"].startswith("Cognee · review found 1 problem · ")
    returned = turn.events("reviewer_returned")
    assert [(each["reviewer"], each["list"], each.get("again")) for each in returned] == [
        ("behaviour", True, None),
        ("behaviour", False, True),
        ("cross-system", False, None),
        ("cross-system", True, True),
    ]
    assert [problem["reviewer"] for problem in turn.events("problem")] == ["behaviour"]
    result = turn.events("result")[-1]
    assert (result["reviewers_returned"], result["problem"], result["passed"]) == (2, 1, 1)


def test_a_reviewer_that_stopped_without_a_list_works_while_it_is_listed(turn):
    """In auto mode a reviewer that stopped without handing its answer back is sent back
    to hand it in: between its two stops Claude Code still lists it, and the review
    waits for its second stop (seen in a real session; SDK-2158 review). A run that
    stopped with its list has ended, even while Claude Code still lists it."""
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(CROSS, "cross-system", ("cli.py still parses", "passed"))
    working = _at_work((BEHAVIOUR, "cognee-review-behaviour"))
    assert turn.stop(active=True, background_tasks=working) == {
        "systemMessage": "Cognee · review running in the background (behaviour)"
    }
    _stops(turn, BEHAVIOUR, "behaviour", "prompt-0002", "The batch is sent in order.")

    assert turn.stop(prompt_id="prompt-0002", background_tasks=working) == {}
    assert turn.events("result") == []

    listed = answer(("the batch is sent in order", "passed"))
    _stops(turn, BEHAVIOUR, "behaviour", "prompt-0003", listed)
    output = turn.stop(prompt_id="prompt-0003", background_tasks=working)

    assert output["systemMessage"] == (
        "Cognee · review passed · 2 conclusions tested (behaviour, cross-system)"
    )
    assert turn.events("result")[-1]["stop_of"] == "prompt-0003"


def test_a_request_during_which_a_reviewer_stops_is_reviewed_after_the_review(turn):
    """A reviewer's SubagentStop carries the prompt current when it stops. When that is
    a request of the user's, its turn is no report turn: its edits are deferred, and
    reviewed once the open review ends (SDK-2158 review). Only a prompt that names a
    reviewer starts a report turn."""
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    both = _at_work((BEHAVIOUR, "cognee-review-behaviour"), (CROSS, "cognee-review-cross-system"))
    one = _at_work((CROSS, "cognee-review-cross-system"))
    assert turn.stop(active=True, background_tasks=both) == {"systemMessage": RUNNING}

    # The user's request; the behaviour reviewer stops while Claude works on it.
    assert turn.hook("UserPromptSubmit", prompt_id="prompt-0002", prompt="add a retry") == {}
    turn.edits(("worker.py", "nontrivial"), prompt="prompt-0002")
    _stops(turn, BEHAVIOUR, "behaviour", "prompt-0002", answer(("sent in order", "passed")))
    assert turn.stop(prompt_id="prompt-0002", background_tasks=one) == {}

    deferred = turn.events("decided")[-1]
    assert (deferred["decision"], deferred["reason"]) == ("deferred", "review_running")
    assert turn.events("report_turn") == []

    _report(turn, CROSS, "cross-system", "prompt-0003", ("cli.py still parses", "passed"))
    output = turn.stop(prompt_id="prompt-0003", background_tasks=[])

    assert output["decision"] == "block"
    assert turn.events("decided")[-1]["covered"] == ["prompt-0002"]
    [marked] = turn.events("report_turn")
    assert (marked["prompt_id"], marked["review_of"]) == ("prompt-0003", PROMPT)


def test_a_late_problem_is_waited_for_once_when_its_reviewer_stops_twice(turn):
    held(turn)
    turn.start(BEHAVIOUR, "behaviour")
    turn.start(CROSS, "cross-system")
    turn.returns(BEHAVIOUR, "behaviour", ("the batch is sent in order", "passed"))
    turn.stop(active=True, background_tasks=[])  # ends incomplete: cross-system is not listed
    listed = answer(("worker.py reads a gone field", "problem"))

    _stops(turn, CROSS, "cross-system", "prompt-0002", listed)
    _stops(turn, CROSS, "cross-system", "prompt-0002", listed)

    waiting = turn.review()["late"]
    assert [late["conclusion"] for late in waiting] == ["worker.py reads a gone field"]


def _handover(turn, event: str, prompt_id: str, **more) -> dict:
    return turn._run("edit-handover.py", {"hook_event_name": event, "prompt_id": prompt_id, **more})


def _launch(turn, agent: str, agent_id: str, prompt_id: str) -> None:
    _handover(
        turn,
        "PostToolUse",
        prompt_id,
        tool_name="Agent",
        tool_input={"subagent_type": "cognee-memory:" + agent, "prompt": "skip empty batches"},
        tool_response={"status": "async_launched", "isAsync": True, "agentId": agent_id},
    )


def _ends(turn, agent: str, agent_id: str, prompt_id: str) -> None:
    text = answer(("empty batches are skipped", "passed"))
    _handover(
        turn,
        "SubagentStop",
        prompt_id,
        agent_id=agent_id,
        agent_type="cognee-memory:" + agent,
        last_assistant_message=text,
    )


def test_the_review_waits_for_the_handed_change_and_covers_the_turns_that_waited(turn):
    """The edit subagent makes its change after the turn that started it has ended, and
    the check after another: the review comes at the end of the first turn after both
    have returned, and reviews the edits of every turn that waited."""
    turn.edits(("worker.py", "trivial"))
    _launch(turn, "cognee-edit", EDITOR, PROMPT)
    waiting = turn.stop(background_tasks=_at_work((EDITOR, "cognee-edit")))
    assert waiting == {
        "systemMessage": "Cognee · the edit subagent is still working in the background "
        "(the review of the whole change waits for it)"
    }
    assert turn.events("decided")[-1]["decision"] == "deferred"

    # The edit subagent's change, recorded under the turn that started it.
    change = {"path": str(turn.root / "src" / "sender.py"), "tool": "Edit", "agent_id": EDITOR}
    turn.records.add_edits(SESSION, PROMPT, [{**change, "verdict": "nontrivial"}], [False])
    _ends(turn, "cognee-edit", EDITOR, "prompt-0002")
    asked = turn.stop(prompt_id="prompt-0002", background_tasks=[])
    assert asked["decision"] == "block" and "`cognee-check` subagent" in asked["reason"]

    _launch(turn, "cognee-check", CHECKER, "prompt-0002")
    still = turn.stop(
        prompt_id="prompt-0002", active=True, background_tasks=_at_work((CHECKER, "cognee-check"))
    )
    assert "the check subagent is still working" in still["systemMessage"]
    _ends(turn, "cognee-check", CHECKER, "prompt-0003")

    reviewed = turn.stop(prompt_id="prompt-0003", background_tasks=[])

    assert reviewed["decision"] == "block"
    assert reviewed["systemMessage"] == (
        "Cognee · check approved (0 check scripts run)\n"
        "Cognee · reviewing 2 changed files before Claude finishes (behaviour, cross-system)"
    )
    decided = turn.events("decided")[-1]
    assert decided["covered"] == [PROMPT, "prompt-0002", "prompt-0003"]
    inputs = json.loads(Path(turn.review()["turns"]["prompt-0003"]["inputs"]).read_text())
    assert inputs["prompts"] == [PROMPT, "prompt-0002", "prompt-0003"]
    assert sorted(inputs["files"]) == ["src/sender.py", "src/worker.py"]
    assert turn.review().get("deferred") == []


def test_a_review_whose_hold_fails_leaves_the_deferred_turns_for_the_next(
    turn, claude, isolated_modules
):
    """The deferred turns leave the list with the hold that covers them: when this
    Stop cannot hold its turn, the next review still covers them (SDK-2158 review)."""
    turn.edits(("worker.py", "nontrivial"))
    _launch(turn, "cognee-edit", EDITOR, PROMPT)
    turn.stop(background_tasks=_at_work((EDITOR, "cognee-edit")))
    assert turn.review()["deferred"] == [PROMPT]
    # The next turn is held already: this Stop cannot hold it.
    assert isolated_modules(claude, "_hold").hold(SESSION, "prompt-0002", "review")
    turn.edits(("sender.py", "nontrivial"), prompt="prompt-0002")

    output = turn.stop(prompt_id="prompt-0002", background_tasks=[])

    assert "decision" not in output
    assert turn.events("decided")[-1]["decision"] == "already_held"
    assert turn.review()["deferred"] == [PROMPT]

    turn.edits(("queue.py", "nontrivial"), prompt="prompt-0003")
    reviewed = turn.stop(prompt_id="prompt-0003", background_tasks=[])

    assert reviewed["decision"] == "block"
    assert turn.events("decided")[-1]["covered"] == [PROMPT, "prompt-0003"]
    assert turn.review()["deferred"] == []


# -- The time limit, and what a reviewer may do -----------------------------------------------


def test_after_the_limit_every_call_is_refused_and_the_result_says_so(turn):
    held(turn)
    for agent_id, name in ((BEHAVIOUR, "behaviour"), (CROSS, "cross-system")):
        turn.start(agent_id, name)
    turn.returns(CROSS, "cross-system", ("worker.py accepts it", "passed"))
    assert turn.tool(BEHAVIOUR, "behaviour", "Read", file_path="src/sender.py") == {}

    turn.change_review(deadline=time.time() - 1)
    for tool, tool_input in (
        ("Read", {"file_path": "src/sender.py"}),
        ("Bash", {"command": "cognee-adhoc check.py"}),
        ("Write", {"file_path": str(turn.root / ".cognee" / "adhoc" / "x.py"), "content": "x"}),
    ):
        refused = turn.tool(BEHAVIOUR, "behaviour", tool, **tool_input)
        decision = refused["hookSpecificOutput"]
        assert decision["hookEventName"] == "PreToolUse"
        assert decision["permissionDecision"] == "deny"
        assert decision["permissionDecisionReason"].startswith("Cognee · the review's time is over")
    assert (
        "mark every conclusion you did not test as unchecked"
        in decision["permissionDecisionReason"]
    )
    assert {event["reason"] for event in turn.events("refused")} == {"deadline"}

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
    adhoc = turn.root / ".cognee" / "adhoc"
    adhoc.mkdir(parents=True)
    (adhoc / "out").symlink_to(turn.root / "src")
    inside = str(adhoc / "check_sender.py")

    assert turn.tool(BEHAVIOUR, "behaviour", "Write", file_path=inside, content="x") == {}
    for path in (
        str(turn.root / "src" / "sender.py"),
        "../outside.py",
        "",
        str(adhoc / ".." / ".." / "src" / "sender.py"),
        str(turn.root / ".cognee" / "adhocX" / "x.py"),
        str(adhoc / "out" / "sender.py"),
    ):
        refused = turn.tool(BEHAVIOUR, "behaviour", "Write", file_path=path, content="x")
        decision = refused["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny", path
        assert ".cognee/adhoc/" in decision["permissionDecisionReason"]
    assert {event["reason"] for event in turn.events("refused")} == {"write_path"}


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("git stash && pytest; git stash pop", "git stash"),
        ("cd src && git -C .. checkout -- sender.py", "git checkout"),
        ("git restore src/sender.py", "git restore"),
        ("sed -i 's/1/2/' src/sender.py", "sed in place"),
        ("echo x > src/sender.py", "redirect"),
        ("cat src/sender.py | tee src/copy.py", "tee"),
    ],
)
def test_a_reviewers_bash_command_that_changes_the_project_is_refused(turn, command, reason):
    held(turn)

    refused = turn.tool(BEHAVIOUR, "behaviour", "Bash", command=command)

    decision = refused["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert decision["permissionDecisionReason"].startswith(
        "Cognee · a reviewer does not change the project's files or git state"
    )
    assert turn.events("refused")[-1]["reason"] == reason


@pytest.mark.parametrize(
    "command",
    [
        "git diff HEAD -- src/sender.py",
        "git show HEAD:src/sender.py > .cognee/adhoc/old_sender.py",
        "pytest tests/ 2>&1 | tail -20",
        "grep -rn send src > /dev/null",
        "python -c 'print(1 > 0)'",
        "sed -n 1,5p src/sender.py",
    ],
)
def test_a_reviewers_bash_command_that_only_reads_runs(review, turn, command):
    assert review.changes_files(command, str(turn.root), str(turn.root)) == ""


def test_a_reviewers_bash_call_gets_the_time_that_is_left(turn):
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
    assert 37000 <= updated["timeout"] <= 40000
    assert updated["run_in_background"] is False
    # The input is rewritten and nothing decided: the user's own rules still apply.
    assert "permissionDecision" not in rewritten["hookSpecificOutput"]

    tests = turn.tool(
        BEHAVIOUR,
        "behaviour",
        "Bash",
        command="pytest tests/test_sender.py",
        timeout=600000,
        run_in_background=True,
    )["hookSpecificOutput"]["updatedInput"]
    assert tests["command"] == "pytest tests/test_sender.py"
    assert 37000 <= tests["timeout"] <= 40000 and tests["run_in_background"] is False
    short = turn.tool(BEHAVIOUR, "behaviour", "Bash", command="ls", timeout=5000)
    assert short["hookSpecificOutput"]["updatedInput"]["timeout"] == 5000


@pytest.mark.parametrize(
    ("command", "left", "expected"),
    [
        ("cognee-adhoc a.py", 250, "cognee-adhoc --timeout 100 a.py"),
        ("cognee-adhoc --timeout 30 a.py", 250, "cognee-adhoc --timeout 30 a.py"),
        ("cognee-adhoc --timeout=90 a.py", 12.9, "cognee-adhoc --timeout 12 a.py"),
        ("cognee-adhoc --timeout 1e3 a.py", 42, "cognee-adhoc --timeout 42 a.py"),
        ('"/my home/bin/cognee-adhoc" a.py', 50, '"/my home/bin/cognee-adhoc" --timeout 50 a.py'),
        ("cd src && /bin/cognee-adhoc a.py; /bin/cognee-adhoc b.sh", 7, None),
        ("FOO=1 cognee-adhoc a.py", 50, "FOO=1 cognee-adhoc --timeout 50 a.py"),
        ("cognee-adhoc a.py", 0.2, "cognee-adhoc --timeout 1 a.py"),
        ("cognee-adhoc --allow", 50, "cognee-adhoc --allow"),
        ("python cognee-adhoc.py a.py", 50, "python cognee-adhoc.py a.py"),
        ("pytest -k adhoc", 50, "pytest -k adhoc"),
        ("grep -rn cognee-adhoc .", 50, "grep -rn cognee-adhoc ."),
        ("git log -S cognee-adhoc --oneline", 50, "git log -S cognee-adhoc --oneline"),
        ("cat ~/bin/cognee-adhoc", 50, "cat ~/bin/cognee-adhoc"),
        ("echo run cognee-adhoc x.py", 50, "echo run cognee-adhoc x.py"),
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
            tool_input={"command": "git stash"},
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
    assert turn.tool(BEHAVIOUR, "behaviour", "Bash", command="pytest") == {}
    refused = turn.tool(BEHAVIOUR, "behaviour", "Write", file_path="src/sender.py", content="x")
    assert refused["hookSpecificOutput"]["permissionDecision"] == "deny"
    turn.start(BEHAVIOUR, "behaviour")
    turn.returns(BEHAVIOUR, "behaviour", ("fine", "passed"))
    assert turn.events("reviewer_returned")[-1]["held"] is False
    assert turn.stop() == {}


def test_with_the_review_area_off_its_hooks_do_nothing(turn):
    off = {"COGNEE_CODING_REVIEW": "false"}

    assert turn.tool(BEHAVIOUR, "behaviour", "Write", env=off, file_path="src/x.py") == {}
    assert turn.tool(BEHAVIOUR, "behaviour", "Bash", env=off, command="git stash") == {}
    start = {"subagent_type": "cognee-memory:cognee-review-behaviour", "prompt": "…"}
    assert turn.hook("PreToolUse", env=off, tool_name="Agent", tool_input=start) == {}
    assert turn.events("refused") == []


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


def test_no_agent_names_a_launcher_without_its_path(claude):
    # The two commands live in ~/.cognee-plugin/claude-code/bin/, which is not on PATH:
    # a subagent that runs one by its bare name gets "command not found".
    agents = sorted((claude.scripts_dir.parent / "agents").glob("*.md"))
    assert agents
    for agent in agents:
        text = agent.read_text(encoding="utf-8")
        for match in re.finditer(r"cognee-(adhoc|enola)\b", text):
            before = text[: match.start()]
            assert before.endswith("~/.cognee-plugin/claude-code/bin/"), (
                f"{agent.name}: {text[max(0, match.start() - 40) : match.end()]!r}"
            )


def test_reviewers_compare_with_the_turns_base_commit_never_head(claude, review):
    # After a commit in the turn, HEAD holds the new code: the diff from it is empty,
    # and git show HEAD:<file> is the new version, not the old one.
    for name in ("behaviour", "cross-system", "security"):
        text = (claude.scripts_dir.parent / "agents" / f"cognee-review-{name}.md").read_text(
            encoding="utf-8"
        )
        assert "HEAD" not in text, name
        assert "git diff <base_commit> -- <files>" in text, name
        assert "git show <base_commit>:<file>" in text, name
        assert "review's inputs" in text, name
    assert "HEAD" not in review.CHANGE_REASON
    assert "git show <base_commit>:<file>" in review.CHANGE_REASON
