"""The record of what each context has read (SDK-2022), Claude Code only."""

from __future__ import annotations

import json
import os
import tempfile

import pytest
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, AGENT = "session-ctx-1", "ad83236d7eb2244bf"
# Two files that need not exist, by the one form the record gives a path (on Windows a
# drive letter and backslashes): absolute, with no ``..`` or symbolic link.
QUEUE = os.path.realpath(os.path.join(tempfile.gettempdir(), "cognee-test-repo", "queue.py"))
LOGO = os.path.realpath(os.path.join(tempfile.gettempdir(), "cognee-test-repo", "logo.png"))
CODING = {"COGNEE_CODING_MEMORY": "true"}


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the context record is a Claude Code feature")
    return suite


def _read(path: str, first: int, count: int, agent: str = "") -> dict:
    payload = {
        "hook_event_name": "PostToolUse",
        "session_id": SESSION,
        "tool_name": "Read",
        "tool_input": {"file_path": path},
        "tool_response": {"type": "text", "file": {"startLine": first, "numLines": count}},
    }
    return {**payload, "agent_id": agent} if agent else payload


def _reads(suite, home, context: str):
    path = state_dir(suite, home) / "sessions" / SESSION / "contexts" / f"{context}.json"
    return json.loads(path.read_text(encoding="utf-8"))["reads"] if path.exists() else None


def test_each_context_keeps_its_own_reads_and_a_compaction_empties_the_main_one(
    claude, run_hook, temp_home
):
    def hook(payload):
        result = run_hook(claude, "context-record.py", stdin=payload, env=CODING)
        assert result.returncode == 0, result.stderr

    for first, count in ((1, 200), (201, 100), (400, 51)):  # touching ranges join
        hook(_read(QUEUE, first, count))
    hook(_read(QUEUE, 1, 40, agent=AGENT))
    assert _reads(claude, temp_home, "main") == {QUEUE: [[1, 300], [400, 450]]}
    assert _reads(claude, temp_home, f"agent-{AGENT}") == {QUEUE: [[1, 40]]}

    start = {"hook_event_name": "SessionStart", "session_id": SESSION, "source": "startup"}
    hook(start)
    assert _reads(claude, temp_home, "main"), "a plain session start forgets nothing"
    hook({**start, "source": "compact"})
    assert _reads(claude, temp_home, "main") is None
    assert _reads(claude, temp_home, f"agent-{AGENT}") == {QUEUE: [[1, 40]]}


def test_a_compaction_inside_a_subagent_leaves_the_main_record(claude, run_hook, temp_home):
    for agent in ("", AGENT):
        run_hook(claude, "context-record.py", stdin=_read(QUEUE, 1, 40, agent), env=CODING)
    compact = {
        "hook_event_name": "SessionStart",
        "session_id": SESSION,
        "source": "compact",
        "agent_id": AGENT,
    }
    run_hook(claude, "context-record.py", stdin=compact, env=CODING)
    assert _reads(claude, temp_home, "main") == {QUEUE: [[1, 40]]}
    assert _reads(claude, temp_home, f"agent-{AGENT}") is None


def test_a_text_read_without_line_numbers_is_recorded_and_logged(claude, run_hook, temp_home):
    # If the host renames the fields, the record loses its ranges: the log says so,
    # with the names of the fields it got and nothing of their content.
    renamed = _read(QUEUE, 1, 40)
    renamed["tool_response"] = {"type": "text", "file": {"firstLine": 1, "content": "SECRET"}}
    image = _read(LOGO, 1, 40)
    image["tool_response"] = {"type": "image", "file": {"base64": "AAAA"}}
    for payload in (renamed, image):
        run_hook(claude, "context-record.py", stdin=payload, env=CODING)
    assert _reads(claude, temp_home, "main") == {QUEUE: [], LOGO: []}
    events = [d for event, d in hook_events(claude, temp_home) if event == "read_without_lines"]
    assert events == [{"fields": ["content", "firstLine"]}]


def test_nothing_is_recorded_for_other_tools_or_when_nothing_uses_the_record(
    claude, run_hook, temp_home
):
    grep = {**_read(QUEUE, 1, 40), "tool_name": "Grep"}
    run_hook(claude, "context-record.py", stdin=grep, env=CODING)
    # Without coding memory only the reads area uses the record.
    off = {"COGNEE_CODING_READS": "false"}
    run_hook(claude, "context-record.py", stdin=_read(QUEUE, 1, 40), env=off)
    assert not (state_dir(claude, temp_home) / "sessions" / SESSION).exists()


def test_reads_are_recorded_without_coding_memory(claude, run_hook, temp_home):
    run_hook(claude, "context-record.py", stdin=_read(QUEUE, 1, 40))
    assert _reads(claude, temp_home, "main") == {QUEUE: [[1, 40]]}
    # In coding memory the lessons and edits areas use it too, so the switch leaves it on.
    both = {**CODING, "COGNEE_CODING_READS": "false"}
    run_hook(claude, "context-record.py", stdin=_read(QUEUE, 41, 10), env=both)
    assert _reads(claude, temp_home, "main") == {QUEUE: [[1, 50]]}


def test_lessons_are_kept_per_context_in_the_order_given(claude, isolated_modules):
    record = isolated_modules(claude, "_context_record")
    record.record_lessons_received(SESSION, record.MAIN, ["lesson-1", "lesson-2"])
    record.record_lessons_received(SESSION, record.MAIN, ["lesson-2", "lesson-3"])
    assert record.lessons(SESSION, record.MAIN) == ["lesson-1", "lesson-2", "lesson-3"]
    assert record.lessons(SESSION, record.context_name(AGENT)) == []


def test_a_failure_is_logged_with_the_pid_of_its_hook_run(claude, run_hook, temp_home):
    # An unsafe session id cannot name a record: the hook logs the failure, and the
    # pid ties that line to the hook_run record of the same process (SDK-2024).
    payload = {**_read(QUEUE, 1, 10), "session_id": ".."}
    result = run_hook(claude, "context-record.py", stdin=payload, env=CODING)
    assert result.returncode == 0, result.stderr
    lines = (state_dir(claude, temp_home) / "hook.log").read_text(encoding="utf-8").splitlines()
    [failed] = [json.loads(line) for line in lines if '"context_record.failed"' in line]
    assert isinstance(failed["pid"], int) and failed["pid"] > 0
    assert failed["ts"].endswith("+00:00") and "." in failed["ts"]


# --- the reads area (SDK-2025) -------------------------------------------------------


def _record(suite, home, context: str = "main") -> dict:
    path = state_dir(suite, home) / "sessions" / SESSION / "contexts" / f"{context}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _bash(command: str, cwd, stdout: str, **response) -> dict:
    return {
        "hook_event_name": "PostToolUse",
        "session_id": SESSION,
        "cwd": str(cwd),
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_response": {"stdout": stdout, "stderr": "", "interrupted": False, **response},
    }


@pytest.fixture
def repo(tmp_path):
    """A folder with ``src/queue.py`` of 40 lines, by its real path."""
    root = tmp_path.resolve()
    (root / "src").mkdir()
    # Bytes, so that the file has the same 200 of them on Windows.
    (root / "src" / "queue.py").write_bytes(b"line\n" * 40)
    return root


def test_a_cat_and_a_read_of_one_file_are_two_reads_of_it(claude, run_hook, temp_home, repo):
    queue = str(repo / "src" / "queue.py")
    read = {**_read("src/../src/queue.py", 21, 10), "cwd": str(repo)}
    for payload in (_bash("head -20 src/queue.py", repo, "line\n" * 20), read):
        run_hook(claude, "context-record.py", stdin=payload, env=CODING)
    record = _record(claude, temp_home)
    assert record["reads"] == {queue: [[1, 30]]}
    assert record["stamps"][queue]["size"] == 200 and not record["stamps"][queue]["whole"]


@pytest.mark.parametrize(
    "command, lines, expected, whole",
    [
        ("cat src/queue.py", 40, [[1, 40]], True),
        ("cat -n src/queue.py | head -5", 5, [[1, 5]], False),
        ("sed -n '10,20p' src/queue.py", 11, [[10, 20]], False),
        ("head -100 src/queue.py", 40, [[1, 40]], False),  # the file ends at line 40
        ("sed -n '30,$p' src/queue.py", 11, [[30, 40]], False),
        ("tail -5 src/queue.py", 5, [], False),  # which lines these are is not known
    ],
)
def test_a_bash_read_records_the_lines_that_came_back(
    claude, run_hook, temp_home, repo, command, lines, expected, whole
):
    run_hook(claude, "context-record.py", stdin=_bash(command, repo, "line\n" * lines), env=CODING)
    queue = str(repo / "src" / "queue.py")
    record = _record(claude, temp_home)
    assert record["reads"] == {queue: expected}
    assert record["stamps"][queue]["whole"] is whole


def test_a_bash_line_that_is_not_one_read_or_returned_nothing_is_not_recorded(
    claude, run_hook, temp_home, repo
):
    payloads = [
        _bash("pytest -q", repo, "40 passed"),
        _bash("cat src/queue.py && ls", repo, "line\n"),
        _bash("cat src/missing.py", repo, ""),
        _bash("cat src/queue.py", repo, "line\n", interrupted=True),
        _bash("cat .env", repo, "TOKEN=1\n"),
    ]
    for payload in payloads:
        result = run_hook(claude, "context-record.py", stdin=payload, env=CODING)
        assert result.returncode == 0, result.stderr
    assert not (state_dir(claude, temp_home) / "sessions" / SESSION).exists()


@pytest.mark.parametrize(
    "command, lines",
    [
        ("cat src/queue.py", 25),  # the file has 40 lines
        ("cat -n src/queue.py", 26),
        ("sed -n '10,30p' src/queue.py", 12),
        ("head -30 src/queue.py", 31),
    ],
)
def test_an_output_that_was_cut_records_the_file_without_lines(
    claude, run_hook, temp_home, repo, command, lines
):
    # Claude Code cuts a long output: fewer lines come back than the file holds in
    # the range, or other lines, and which ones Claude got is not known.
    run_hook(claude, "context-record.py", stdin=_bash(command, repo, "line\n" * lines), env=CODING)
    queue = str(repo / "src" / "queue.py")
    record = _record(claude, temp_home)
    assert record["reads"] == {queue: []} and not record["stamps"][queue]["whole"]


def test_the_whole_file_is_read_when_the_tool_returned_every_line(
    claude, run_hook, temp_home, repo
):
    queue = str(repo / "src" / "queue.py")

    def read(first, count):
        payload = {**_read(queue, first, count), "cwd": str(repo)}
        payload["tool_response"]["file"]["totalLines"] = 40
        run_hook(claude, "context-record.py", stdin=payload, env=CODING)
        return _record(claude, temp_home)["stamps"][queue]["whole"]

    assert read(1, 20) is False
    assert read(1, 40) is True
    assert read(5, 3) is True, "a later partial read does not undo it"


def test_a_changed_file_drops_the_lines_recorded_before(claude, isolated_modules, repo):
    record = isolated_modules(claude, "_context_record")
    queue = repo / "src" / "queue.py"
    path = str(queue)

    def read(first, last, whole=False):
        stamp = record.read_file_stamp(path)
        record.record_lines_read(SESSION, record.MAIN, path, first, last, stamp=stamp, whole=whole)

    read(1, 40, whole=True)
    read(50, 60)
    assert record.reads(SESSION, record.MAIN) == {path: [[1, 40], [50, 60]]}
    queue.write_text("changed\n" * 45, encoding="utf-8")
    read(10, 12)
    assert record.reads(SESSION, record.MAIN) == {path: [[10, 12]]}
    assert record.stamps(SESSION, record.MAIN)[path] == {
        **record.read_file_stamp(path),
        "whole": False,
    }
    assert record.read_file_stamp(str(repo / "missing.py")) is None


def test_a_target_is_handled_once_per_context_until_the_record_is_cleared(claude, isolated_modules):
    record = isolated_modules(claude, "_context_record")
    agent = record.context_name(AGENT)
    assert not record.was_target_handled(SESSION, record.MAIN, "search:send_batch")
    record.record_handled_target(SESSION, record.MAIN, "search:send_batch")
    assert record.was_target_handled(SESSION, record.MAIN, "search:send_batch")
    assert not record.was_target_handled(SESSION, record.MAIN, "overview")
    assert not record.was_target_handled(SESSION, agent, "search:send_batch")
    record.clear_record(SESSION, record.MAIN)
    assert not record.was_target_handled(SESSION, record.MAIN, "search:send_batch")
