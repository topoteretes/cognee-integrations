"""The signals that start a learning run at the end of a turn (SDK-2027), and the
reader of the turn's transcript. Claude Code only."""

from __future__ import annotations

import json
import time

import pytest
from utils.coding_memory import said, tool, user, write_records
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, PROMPT = "session-learning-1", "prompt-0001"


@pytest.fixture
def learning(suite, isolated_modules, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: learning signals are a Claude Code feature")
    module = isolated_modules(suite, "_coding_learning")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.delenv("COGNEE_LEARNING_SIGNALS", raising=False)
    monkeypatch.delenv("COGNEE_LEARNING_GAP", raising=False)
    return module


def bash(command: str, *, exit_code: int = 0, call_id: str = "", output: str = "") -> dict:
    return {
        "id": call_id or command,
        "name": "Bash",
        "input": {"command": command},
        "output": output,
        "is_error": exit_code != 0,
        "exit_code": exit_code,
    }


def edit(path, name: str = "Edit") -> dict:
    return {"id": str(path), "name": name, "input": {"file_path": str(path)}, "is_error": False}


def _events(suite, home, name) -> list:
    return [detail for event, detail in hook_events(suite, home) if event == name]


# -- A command failed, then the same program passed --------------------------------------


def test_a_failed_command_and_a_later_pass_of_the_same_program_is_a_signal(learning):
    calls = [bash("pytest", exit_code=1), bash("ls"), bash("ENV=test pytest")]
    assert learning.command_fixed(calls) == {
        "signal": "command_fixed",
        "reason": "a command failed, then passed",
        "program": "pytest",
    }


@pytest.mark.parametrize(
    "calls",
    [
        [bash("pytest", exit_code=1)],  # never passed
        [bash("pytest"), bash("pytest", exit_code=1)],  # passed before it failed
        [bash("pytest", exit_code=1), bash("ruff check .")],  # another program passed
        [bash("grep -q needle file", exit_code=1), bash("grep needle other")],  # an answer
        [bash("test -f x", exit_code=1), bash("test -f y")],
        [bash("pytest | grep FAILED", exit_code=1), bash("pytest | grep FAILED")],
        [bash("cd src && pytest", exit_code=1), bash("cd src && ls")],  # only cd repeats
        # A call that never ran (denied or blocked) has no exit code: not a failure.
        [{**bash("git push --force", exit_code=1), "exit_code": None}, bash("git status")],
    ],
)
def test_what_is_not_a_fixed_command(learning, calls):
    assert learning.command_fixed(calls) is None


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("pytest -q", ["pytest"]),
        ("ENV=test CI=1 pytest tests/", ["pytest"]),
        ("uv run pytest", ["pytest"]),
        ("uv run --with rich pytest", ["rich"]),  # a flag's value is taken for the program
        ("python -m pytest -x", ["pytest"]),
        ("npx tsc --noEmit", ["tsc"]),
        ("bash -c 'pytest -q'", ["pytest"]),
        ("cd integrations/tests && ./run.sh; echo done", ["cd", "run.sh", "echo"]),
        ("/usr/bin/env FOO=1 make test", ["make"]),
        ("", []),
        # An interpreter with a version or held in a variable, and a flag that takes a value.
        ('MODE=lab "$PY" -m pytest -q', ["pytest"]),
        ("${PY} -m pytest", ["pytest"]),
        ("/opt/venv/bin/python3.13 -m pytest -q", ["pytest"]),
        ('env -u MODE CI=1 "$PY" -m pytest -q 2>&1 | tail -5', ["pytest", "tail"]),
        ("sudo -u app make install", ["make"]),
        ("PY=$(find ~/venvs -name python3 | head -1)", ["find", "head"]),
        ("PY=/opt/venv/bin/python", []),
        ("N=$((1+2))", []),
    ],
)
def test_the_program_of_a_command_line(learning, command, expected):
    assert learning.programs(command) == expected


PYTEST_FAILED = (
    "F..\nFAILED test_shop.py::test_mode - AssertionError\n1 failed, 2 passed in 0.02s\n"
)
PYTEST_PASSED = "...\n3 passed in 0.01s\n"
FIXED = {"signal": "command_fixed", "reason": "a command failed, then passed", "program": "pytest"}


@pytest.mark.parametrize(
    "calls",
    [
        # The pipe's last program ends the call with exit code 0; the summary says it failed.
        [
            bash('cd shop\nenv -u MODE "$PY" -m pytest -q 2>&1 | tail -14', output=PYTEST_FAILED),
            bash(
                "cd shop\nMODE=lab /opt/venv/bin/python -m pytest -q 2>&1 | tail -6\ngit status",
                output=PYTEST_PASSED,
            ),
        ],
        [
            bash("pytest | tee run.log", output="==== 1 passed, 2 errors in 1.20s ===="),
            bash("pytest", call_id="second"),
        ],
        [
            bash("python -m pytest | tail -3", output="Ran 3 tests\n\nFAILED (failures=1)\n"),
            bash("python -m pytest | tail -3", call_id="second", output="Ran 3 tests\n\nOK\n"),
        ],
    ],
)
def test_a_failed_run_behind_a_pipe_and_a_later_pass_is_a_signal(learning, calls):
    assert learning.command_fixed(calls) == FIXED


@pytest.mark.parametrize(
    ("output", "failed"),
    [
        ("1 failed, 13 passed in 0.02s", True),
        ("===== 2 failed, 1 passed, 3 warnings in 1.50s (0:00:01) =====", True),
        ("1 error in 0.10s", True),
        ("FAILED (errors=2)", True),
        ("Tests:       1 failed, 2 passed, 3 total", True),
        (" Tests  1 failed | 3 passed (4)", True),
        ("test result: FAILED. 1 passed; 1 failed; 0 ignored", True),
        ("FAIL\texample.com/shop\t0.012s", True),
        ("14 passed in 0.01s", False),
        ("2 passed, 1 warning in 0.30s", False),
        ("test result: ok. 2 passed; 0 failed", False),
        ("the import failed in 3 places", False),
        ("", False),
    ],
)
def test_the_summary_of_a_failed_test_run(learning, output, failed):
    call = bash("pytest | tail", output=output)
    assert learning._failed_unseen(call) == ({"pytest"} if failed else set())


@pytest.mark.parametrize(
    "calls",
    [
        # Still failing behind the pipe: never passed.
        [
            bash("pytest | tail", output=PYTEST_FAILED),
            bash("pytest | tail -3", output=PYTEST_FAILED),
        ],
        # Nothing was piped: the exit code is the program's own, and it was 0.
        [bash("cat run.log", output=PYTEST_FAILED), bash("cat run.log", call_id="second")],
        # Only the program before the pipe failed, not the one after it.
        [bash("pytest | tail", output=PYTEST_FAILED), bash("tail notes.txt")],
        # A program that answers with 1, and one that sets the scene, fail no run.
        [bash("grep -c x run.log | cat", output=PYTEST_FAILED), bash("grep -c x run.log")],
        [bash("echo done | cat", output=PYTEST_FAILED), bash("echo done")],
        # A program in the middle of a pipe is not the one that ran the tests.
        [bash("pytest | cut -c1-80 | tail", output=PYTEST_FAILED), bash("cut -c1-9 notes.txt")],
    ],
)
def test_what_is_not_a_failed_run_behind_a_pipe(learning, calls):
    assert learning.command_fixed(calls) is None


# -- A change reached a file that imports the changed one -----------------------------------


def test_editing_a_file_and_a_file_that_imports_it_is_a_signal(learning, tmp_path):
    messages = tmp_path / "_messages.py"
    start = tmp_path / "session-start.py"
    other = tmp_path / "config.py"
    messages.write_text("def line(): ...\n")
    start.write_text("import os\nimport _messages\nfrom config import load\n")
    other.write_text("import os\n")
    assert learning.change_reached([edit(messages), edit(start, "Write")]) == {
        "signal": "change_reached",
        "reason": "a change in _messages.py reached session-start.py",
        "changed": "_messages.py",
        "user": "session-start.py",
    }
    # One of them alone, or two unrelated files, is no signal.
    assert learning.change_reached([edit(messages)]) is None
    assert learning.change_reached([edit(messages), edit(other)]) is None


def test_a_test_that_changes_with_its_code_is_no_signal(learning, tmp_path):
    code = tmp_path / "queue.py"
    code.write_text("def retry(): ...\n")
    test = tmp_path / "test_queue.py"
    test.write_text("from queue import retry\n")
    folder = tmp_path / "tests"
    folder.mkdir()
    inside = folder / "checks.py"
    inside.write_text("import queue\n")
    assert learning.change_reached([edit(code), edit(test), edit(inside)]) is None


def test_script_imports_count_by_the_last_part_of_their_path(learning, tmp_path):
    lib = tmp_path / "messages.ts"
    lib.write_text("export const line = 1\n")
    page = tmp_path / "register.ts"
    page.write_text("import { line } from './lib/messages'\nconst x = require(\"./other.js\")\n")
    assert learning.imports(page) == {"messages", "other"}
    assert learning.change_reached([edit(lib), edit(page)])["user"] == "register.ts"


def test_python_imports_name_modules_and_what_is_imported_from_them(learning, tmp_path):
    source = tmp_path / "a.py"
    source.write_text(
        "import os.path, json as j\n"
        "from . import queue\n"
        "from pkg.worker import run, stop as halt  # comment\n"
        "x = 'import fake'\n"
    )
    assert learning.imports(source) == {"path", "json", "queue", "worker", "run", "stop"}


# -- One run per project at a time, one per gap ------------------------------------------------


def _end(learning, calls, spawned, prompt=PROMPT, cwd="/work/shop"):
    return learning.end_of_turn(
        SESSION, prompt, {"calls": calls}, cwd, lambda: spawned.append(prompt) or True
    )


def test_a_signal_starts_one_run_and_a_second_within_the_gap_starts_none(
    suite, learning, temp_home
):
    calls = [bash("pytest", exit_code=1), bash("ENV=test pytest")]
    spawned: list = []

    line = _end(learning, calls, spawned)
    assert line == "Cognee · learning from this turn (a command failed, then passed)"
    assert spawned == [PROMPT]

    assert _end(learning, calls, spawned, prompt="prompt-0002") == ""
    assert spawned == [PROMPT]
    skipped = _events(suite, temp_home, "coding_learning_skipped")
    assert [detail["reason"] for detail in skipped] == ["gap"]
    assert len(_events(suite, temp_home, "coding_learning_signal")) == 2
    assert _events(suite, temp_home, "coding_learning_started") == [
        {"signal": "command_fixed", "program": "pytest"}
    ]


def test_another_project_has_its_own_gap_and_a_running_run_is_busy(learning, monkeypatch):
    assert learning.claim("github.com/acme/shop") == ""
    assert learning.claim("github.com/acme/shop") == "gap"
    assert learning.claim("github.com/acme/other") == ""
    monkeypatch.setenv("COGNEE_LEARNING_GAP", "0")
    with learning.run_lock("github.com/acme/shop") as acquired:
        assert acquired
        assert learning.claim("github.com/acme/shop") == "busy"
    assert learning.claim("github.com/acme/shop") == ""


def test_a_problem_a_reviewer_proved_is_a_signal(suite, learning, temp_home, monkeypatch):
    """SDK-2028: the review keeps what its reviewers returned, per turn."""
    import _review

    proved = {
        "signal": "review_problem",
        "reason": "a review proved a problem",
        "reviewer": "behaviour",
        "problems": 2,
    }
    asked = []
    monkeypatch.setattr(
        _review,
        "learning_signal",
        lambda session, prompt: asked.append((session, prompt)) or proved,
    )
    assert learning.review_problem(SESSION, PROMPT) == proved
    spawned: list = []
    line = _end(learning, [], spawned)

    assert line == "Cognee · learning from this turn (a review proved a problem)"
    assert spawned == [PROMPT] and asked[-1] == (SESSION, PROMPT)
    signal = [d for e, d in hook_events(suite, temp_home) if e == "coding_learning_signal"][-1]
    assert (signal["signal"], signal["reviewer"], signal["problems"]) == (
        "review_problem",
        "behaviour",
        2,
    )
    # A fixed command comes first: it is read from the turn itself.
    monkeypatch.setattr(_review, "learning_signal", lambda session, prompt: None)
    assert learning.review_problem(SESSION, PROMPT) is None


def test_a_turn_without_a_signal_starts_nothing_and_logs_nothing(suite, learning, temp_home):
    spawned: list = []
    assert _end(learning, [bash("pytest"), bash("ls")], spawned) == ""
    assert spawned == [] and hook_events(suite, temp_home) == []


@pytest.mark.parametrize(("setting", "logged"), [("log", 1), ("off", 0)])
def test_signals_can_be_logged_only_or_switched_off(
    suite, learning, temp_home, monkeypatch, setting, logged
):
    monkeypatch.setenv("COGNEE_LEARNING_SIGNALS", setting)
    spawned: list = []
    assert _end(learning, [bash("pytest", exit_code=1), bash("pytest")], spawned) == ""
    assert spawned == []
    assert len(_events(suite, temp_home, "coding_learning_signal")) == logged


# -- What the run stored ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not hasattr(time, "tzset"), reason="time.tzset() switches the time zone on POSIX only"
)
@pytest.mark.parametrize("zone", ["Europe/Belgrade", "America/Los_Angeles", "UTC"])
def test_a_run_time_without_an_offset_is_read_as_utc(learning, monkeypatch, zone):
    # A local server on SQLite sends ``started_at`` in UTC without an offset.
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        now = time.time()
        fresh = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now))
        stale = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 3 * 3600))
        stored = {"stored": [{"data_id": "d1", "statement": "A lesson."}], "rejected": []}
        assert learning._stored([{"started_at": fresh, "lessons": stored}], now - 5) == [
            {"data_id": "d1", "statement": "A lesson."}
        ]
        assert learning._stored([{"started_at": stale, "lessons": stored}], now - 5) is None
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_the_lesson_a_run_stored_is_shown_once_and_an_empty_run_is_silent(
    suite, learning, temp_home, monkeypatch
):
    import _coding_memory
    import _plugin_common

    monkeypatch.setattr(_coding_memory, "_session", lambda: ("claude_s1", "agent_sessions"))
    rows: list = []
    asked: list = []

    def request(path, payload=None, **kwargs):
        asked.append(path)
        return rows

    monkeypatch.setattr(_plugin_common, "_json_http_request", request)
    assert learning.learned(SESSION, PROMPT) == ""  # no run was started
    assert asked == []

    learning.note_run(SESSION)
    rows.append({"operation_name": "search", "started_at": "2026-12-10T10:00:00Z"})
    assert learning.learned(SESSION, PROMPT) == ""  # the run has not reported yet
    assert asked == ["/api/v1/activity/pipeline-runs?session_id=claude_s1&limit=20"]

    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    stored = [
        {"data_id": "d1", "statement": "Run the plugin tests with `ENV=test pytest`."},
        {"data_id": "d2", "statement": "Second lesson."},
    ]
    rows.append({"started_at": started, "lessons": {"stored": stored, "rejected": []}})
    assert learning.learned(SESSION, PROMPT) == (
        'Cognee · learned "Run the plugin tests with `ENV=test pytest`." and 1 more'
    )
    assert learning.learned(SESSION, "prompt-0002") == ""  # shown once
    assert _events(suite, temp_home, "coding_lesson_learned") == [{"lessons": ["d1", "d2"]}]

    learning.note_run(SESSION)
    rows[:] = [{"started_at": started, "lessons": {"stored": [], "rejected": [{"reason": "x"}]}}]
    assert learning.learned(SESSION, "prompt-0003") == ""
    asked.clear()
    assert learning.learned(SESSION, "prompt-0004") == "" and asked == []  # no longer pending


# -- The turn's transcript ------------------------------------------------------------------------


@pytest.fixture
def reader(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the turn reader is a Claude Code module")
    return isolated_modules(suite, "_turn_reader")


def _transcript(path):
    records = [user("u1", "First request", "2026-12-10T10:00:00.000Z")]
    records += tool("t0", "c0", "Bash", {"command": "old"}, "ok", "2026-12-10T10:00:05.000Z")
    records.append(said("a1", "First answer [L-aaaaaa].", "2026-12-10T10:00:09.000Z"))
    records.append(user("u2", "Fix the tests", "2026-12-10T10:05:00.000Z"))
    records += tool(
        "t1",
        "c1",
        "Bash",
        {"command": "pytest"},
        "Exit code 1\nE   KeyError: 'ENV'",
        "2026-12-10T10:05:10.000Z",
        error=True,
    )
    records.append(said("m", "The env is missing [L-bbbbbb].", "2026-12-10T10:05:12.000Z"))
    records += tool(
        "t2", "c2", "Bash", {"command": "ENV=test pytest"}, "3 passed", "2026-12-10T10:05:20.000Z"
    )
    records.append(said("a2", "Done.", "2026-12-10T10:05:30.000Z"))
    return write_records(path, records)


def test_only_the_last_turn_is_read_with_exit_codes(reader, tmp_path):
    turn = reader.read_turn(str(_transcript(tmp_path / "session.jsonl")))
    assert turn["request_time"] == "2026-12-10T10:05:00.000Z"
    assert turn["texts"] == ["The env is missing [L-bbbbbb].", "Done."]
    assert [(c["input"]["command"], c["is_error"], c["exit_code"]) for c in turn["calls"]] == [
        ("pytest", True, 1),
        ("ENV=test pytest", False, 0),
    ]
    assert turn["calls"][0]["output"] == "E   KeyError: 'ENV'"


def test_a_long_transcript_is_read_from_its_end(reader, tmp_path, monkeypatch):
    path = _transcript(tmp_path / "session.jsonl")
    filler = json.dumps(said("f", "x" * 400, "2026-12-10T09:00:00.000Z")) + "\n"
    path.write_text(filler * 50 + path.read_text())
    # A window too small for the last turn grows until it holds the request.
    monkeypatch.setattr(reader, "WINDOW_BYTES", 300)
    turn = reader.read_turn(str(path))
    assert [call["id"] for call in turn["calls"]] == ["c1", "c2"]


def test_subagents_of_the_turn_are_read_and_older_ones_are_not(reader, tmp_path):
    path = _transcript(tmp_path / "session.jsonl")
    folder = tmp_path / "session" / "subagents"
    folder.mkdir(parents=True)
    records = tool(
        "s1", "sub1", "Edit", {"file_path": "/repo/queue.py"}, "ok", "2026-12-10T10:05:15.000Z"
    )
    records.append(said("sa", "Lessons used: L-cccccc", "2026-12-10T10:05:16.000Z"))
    records += tool("s0", "sub0", "Bash", {"command": "old"}, "ok", "2026-12-10T10:00:03.000Z")
    write_records(folder / "agent-new.jsonl", records)
    turn = reader.read_turn(str(path))
    assert [call["id"] for call in turn["calls"]] == ["c1", "sub1", "c2"]
    assert "Lessons used: L-cccccc" in turn["texts"]


@pytest.mark.parametrize(
    "start",
    [
        {"text": "<task-notification>background tests finished</task-notification>"},
        {"text": "a message from another session", "isMeta": True},
    ],
)
def test_a_turn_without_a_request_of_its_own_reads_only_what_came_after(reader, tmp_path, start):
    path = _transcript(tmp_path / "session.jsonl")
    first = reader.read_turn(str(path))
    assert first["last_record"] == "a2"
    records = [json.loads(line) for line in path.read_text().splitlines()]
    extra = {"isMeta": True} if start.get("isMeta") else {}
    records.append(user("n1", start["text"], "2026-12-10T10:06:00.000Z", **extra))
    records.append(said("a3", "Noted, the tests passed.", "2026-12-10T10:06:05.000Z"))
    write_records(path, records)
    second = reader.read_turn(str(path), after=first["last_record"])
    assert second["texts"] == ["Noted, the tests passed."]
    assert second["calls"] == []
    assert second["last_record"] == "a3"
    # Without the mark, the earlier turn is read again (the defect this guards).
    assert "The env is missing [L-bbbbbb]." in reader.read_turn(str(path))["texts"]


def test_a_subagents_work_counts_once_when_its_reports_start_turns(reader, tmp_path):
    """SDK-2158: Claude Code writes records without a time (``api-request-blob``,
    ``last-prompt``…), and the turn a subagent's report starts often begins with one.
    Such a turn read every subagent transcript of the session again: one edit an edit
    subagent made in the background started a learning run at each later Stop."""
    path = _transcript(tmp_path / "session.jsonl")
    folder = tmp_path / "session" / "subagents"
    folder.mkdir(parents=True)
    no_time = [{"type": "api-request-blob", "message": {"content": [{"type": "text"}]}}]
    no_time += [{"type": "last-prompt"}, {"type": "mode"}]
    stop = {"type": "system", "subtype": "stop_hook_summary", "uuid": "stop1"}

    def report(uid, agent, stamp):
        text = f'Another Claude session sent a message:\n<agent-message from="{agent}">'
        return user(uid, text, stamp, isMeta=True)

    first = reader.read_turn(str(path))
    # The turn has ended; in the background a subagent edits a file, then reports.
    records = [json.loads(line) for line in path.read_text().splitlines()]
    records.append({**stop, "timestamp": "2026-12-10T10:05:31.000Z"})
    records += no_time + [report("r1", "edit", "2026-12-10T10:07:00.000Z")]
    records.append(said("a3", "The edit subagent is done.", "2026-12-10T10:07:05.000Z"))
    write_records(path, records)
    write_records(
        folder / "agent-edit.jsonl",
        tool("e1", "edit1", "Edit", {"file_path": "/repo/a.py"}, "ok", "2026-12-10T10:06:00.000Z"),
    )
    second = reader.read_turn(str(path), after=first["last_record"])
    assert [call["id"] for call in second["calls"]] == ["edit1"]
    # The next report: a turn that begins with records without a time.
    records += no_time + [report("r2", "check", "2026-12-10T10:09:00.000Z")]
    records.append(said("a4", "The check approved it.", "2026-12-10T10:09:05.000Z"))
    write_records(path, records)
    third = reader.read_turn(str(path), after=second["last_record"])
    assert third["request_time"] == "2026-12-10T10:09:00.000Z"
    assert third["calls"] == []
    assert third["texts"] == ["The check approved it."]
    # A turn whose records carry no time: the subagents' work counts from the mark, and
    # none came after it.
    write_records(path, records + no_time + [{"type": "attachment", "uuid": "x1"}])
    assert reader.read_turn(str(path), after="a4")["calls"] == []


@pytest.mark.parametrize("mark", ["a2", "stop1"])
def test_a_subagents_work_between_two_turns_counts_in_the_turn_its_report_starts(
    reader, tmp_path, mark
):
    """SDK-2158 review: a subagent in the background works after the Stop that ended the
    last turn and before the report that starts the next one. Its work counts from the
    record that Stop read last (or, when that record has no time, the nearest earlier
    one that has), not from the turn's first time, which is the report's."""
    path = _transcript(tmp_path / "session.jsonl")
    folder = tmp_path / "session" / "subagents"
    folder.mkdir(parents=True)
    records = [json.loads(line) for line in path.read_text().splitlines()]
    records.append({"type": "system", "subtype": "stop_hook_summary", "uuid": "stop1"})
    text = 'Another Claude session sent a message:\n<agent-message from="edit">'
    records.append(user("r1", text, "2026-12-10T10:07:00.000Z", isMeta=True))
    records.append(said("a3", "The edit subagent is done.", "2026-12-10T10:07:05.000Z"))
    write_records(path, records)
    edit = tool(
        "e1", "edit1", "Edit", {"file_path": "/repo/a.py"}, "ok", "2026-12-10T10:06:00.000Z"
    )
    write_records(folder / "agent-edit.jsonl", edit)
    # Work from before the mark is the earlier turn's.
    old = tool("o1", "old1", "Bash", {"command": "ls"}, "ok", "2026-12-10T10:05:25.000Z")
    write_records(folder / "agent-old.jsonl", old)

    turn = reader.read_turn(str(path), after=mark)

    assert [call["id"] for call in turn["calls"]] == ["edit1"]
    assert turn["request_time"] == "2026-12-10T10:07:00.000Z"
    assert turn["texts"] == ["The edit subagent is done."]


def _launched(path):
    """A turn whose answer starts a subagent in the background, and ends at once."""
    records = [user("u1", "Make the change", "2026-12-10T10:00:00.000Z")]
    records.append(said("a1", "The edit subagent is on it.", "2026-12-10T10:00:05.000Z"))
    return write_records(path, records)


def _report_starts_a_turn(path):
    records = [json.loads(line) for line in path.read_text().splitlines()]
    text = 'Another Claude session sent a message:\n<agent-message from="edit">'
    records.append(user("r1", text, "2026-12-10T10:07:00.000Z", isMeta=True))
    records.append(said("a2", "The edit subagent is done.", "2026-12-10T10:07:05.000Z"))
    write_records(path, records)


def test_a_subagents_call_after_the_turns_last_record_counts_in_one_turn(reader, tmp_path):
    """SDK-2158 review: the Stop that ends the turn reads the subagent transcripts up to
    when it runs, after the main conversation's last record. The next turn read them
    again from that record's time, and counted the subagent's first call twice."""
    path = _launched(tmp_path / "session.jsonl")
    folder = tmp_path / "session" / "subagents"
    folder.mkdir(parents=True)
    edit = tool("e1", "edit1", "Edit", {"file_path": "/a.py"}, "ok", "2026-12-10T10:00:05.300Z")
    write_records(folder / "agent-edit.jsonl", edit)
    first = reader.read_turn(str(path))
    assert [call["id"] for call in first["calls"]] == ["edit1"]
    _report_starts_a_turn(path)
    second = reader.read_turn(
        str(path), after=first["last_record"], subagents_after=first["subagents_until"]
    )
    assert second["calls"] == []
    assert second["texts"] == ["The edit subagent is done."]


def test_a_subagents_last_moments_before_a_read_count_in_the_next(reader, tmp_path, monkeypatch):
    # Claude Code can write a record a moment after its time: what is younger than
    # the margin is the next read's. A call counts where its result falls.
    path = _launched(tmp_path / "session.jsonl")
    folder = tmp_path / "session" / "subagents"
    folder.mkdir(parents=True)
    records = tool("e1", "edit1", "Edit", {"file_path": "/a.py"}, "ok", "2026-12-10T10:00:05.300Z")
    tests = tool(
        "b1", "bash1", "Bash", {"command": "pytest"}, "1 passed", "2026-12-10T10:00:05.500Z"
    )
    tests[1]["timestamp"] = "2026-12-10T10:00:07.000Z"  # the tests ran for 1.5 s
    records += tests
    records.append(said("s1", "Running the tests.", "2026-12-10T10:00:06.500Z"))
    write_records(folder / "agent-edit.jsonl", records)
    read_at = reader._epoch("2026-12-10T10:00:08.000Z")
    monkeypatch.setattr(reader, "_now", lambda: read_at)
    first = reader.read_turn(str(path))
    assert first["subagents_until"] == "2026-12-10T10:00:06.000Z"
    assert [call["id"] for call in first["calls"]] == ["edit1"]
    assert first["texts"] == ["The edit subagent is on it."]
    monkeypatch.setattr(reader, "_now", time.time)
    _report_starts_a_turn(path)
    second = reader.read_turn(
        str(path), after=first["last_record"], subagents_after=first["subagents_until"]
    )
    assert [call["id"] for call in second["calls"]] == ["bash1"]
    assert second["texts"] == ["The edit subagent is done.", "Running the tests."]


def test_no_transcript_or_no_request_is_an_empty_turn(reader, tmp_path):
    empty = {
        "request_time": "",
        "texts": [],
        "main_texts": [],
        "calls": [],
        "last_record": "",
        "subagents_until": "",
    }
    assert reader.read_turn(str(tmp_path / "missing.jsonl")) == empty
    assert reader.read_turn("") == empty
    path = write_records(tmp_path / "s.jsonl", [said("a", "hi", "2026-12-10T10:00:00.000Z")])
    assert reader.read_turn(str(path)) == empty


# -- The Stop hook ---------------------------------------------------------------------------------


def test_the_stop_hook_logs_the_turns_signal(suite, run_hook, temp_home, tmp_path):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: learning signals are a Claude Code feature")
    payload = {
        "hook_event_name": "Stop",
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "transcript_path": str(_transcript(tmp_path / "session.jsonl")),
        "cwd": str(tmp_path),
        "last_assistant_message": "Done.",
    }
    env = {"COGNEE_CODING_MEMORY": "true", "COGNEE_LEARNING_SIGNALS": "log"}
    result = run_hook(suite, "turn-summary.py", stdin=payload, env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""  # log only: nothing starts, nothing is shown
    assert _events(suite, temp_home, "coding_learning_signal") == [
        {"signal": "command_fixed", "program": "pytest", "log_only": True}
    ]
    # Without coding memory the hook reads no transcript.
    assert run_hook(suite, "turn-summary.py", stdin=payload).stdout.strip() == ""
    assert len(_events(suite, temp_home, "coding_learning_signal")) == 1


def test_the_stop_hook_counts_a_background_subagents_calls_in_one_turn(
    suite, run_hook, temp_home, tmp_path
):
    """SDK-2158 review: the tests a subagent fixed in the background, right after the
    turn that started it ended, are the signal of one turn, not also of the turn its
    report starts."""
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: learning signals are a Claude Code feature")
    path = _launched(tmp_path / "session.jsonl")
    folder = tmp_path / "session" / "subagents"
    folder.mkdir(parents=True)
    failed = "Exit code 1\nE   KeyError: 'ENV'"
    records = tool("t1", "c1", "Bash", {"command": "pytest"}, failed, "2026-12-10T10:00:05.300Z")
    records[1]["message"]["content"][0]["is_error"] = True
    records += tool(
        "t2", "c2", "Bash", {"command": "ENV=test pytest"}, "3 passed", "2026-12-10T10:00:05.600Z"
    )
    write_records(folder / "agent-edit.jsonl", records)
    payload = {
        "hook_event_name": "Stop",
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "transcript_path": str(path),
        "cwd": str(tmp_path),
    }
    env = {"COGNEE_CODING_MEMORY": "true", "COGNEE_LEARNING_SIGNALS": "log"}
    assert run_hook(suite, "turn-summary.py", stdin=payload, env=env).returncode == 0
    signal = {"signal": "command_fixed", "program": "pytest", "log_only": True}
    assert _events(suite, temp_home, "coding_learning_signal") == [signal]

    _report_starts_a_turn(path)
    report = {**payload, "prompt_id": "prompt-0002"}
    assert run_hook(suite, "turn-summary.py", stdin=report, env=env).returncode == 0
    assert _events(suite, temp_home, "coding_learning_signal") == [signal]
    # Where the reads ended, for the next Stop.
    state = json.loads(
        (state_dir(suite, temp_home) / "sessions" / SESSION / "lessons.json").read_text()
    )
    assert state["turn_mark"] == "a2"
    assert state["subagents_read_until"] > "2026-12-10T10:07:05.000Z"
