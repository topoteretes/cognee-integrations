"""The record of what each context has read (SDK-2022), Claude Code only."""

from __future__ import annotations

import json

import pytest
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, AGENT = "session-ctx-1", "ad83236d7eb2244bf"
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
        hook(_read("/repo/queue.py", first, count))
    hook(_read("/repo/queue.py", 1, 40, agent=AGENT))
    assert _reads(claude, temp_home, "main") == {"/repo/queue.py": [[1, 300], [400, 450]]}
    assert _reads(claude, temp_home, f"agent-{AGENT}") == {"/repo/queue.py": [[1, 40]]}

    start = {"hook_event_name": "SessionStart", "session_id": SESSION, "source": "startup"}
    hook(start)
    assert _reads(claude, temp_home, "main"), "a plain session start forgets nothing"
    hook({**start, "source": "compact"})
    assert _reads(claude, temp_home, "main") is None
    assert _reads(claude, temp_home, f"agent-{AGENT}") == {"/repo/queue.py": [[1, 40]]}


def test_a_compaction_inside_a_subagent_leaves_the_main_record(claude, run_hook, temp_home):
    for agent in ("", AGENT):
        run_hook(
            claude, "context-record.py", stdin=_read("/repo/queue.py", 1, 40, agent), env=CODING
        )
    compact = {
        "hook_event_name": "SessionStart",
        "session_id": SESSION,
        "source": "compact",
        "agent_id": AGENT,
    }
    run_hook(claude, "context-record.py", stdin=compact, env=CODING)
    assert _reads(claude, temp_home, "main") == {"/repo/queue.py": [[1, 40]]}
    assert _reads(claude, temp_home, f"agent-{AGENT}") is None


def test_a_text_read_without_line_numbers_is_recorded_and_logged(claude, run_hook, temp_home):
    # If the host renames the fields, the record loses its ranges: the log says so,
    # with the names of the fields it got and nothing of their content.
    renamed = _read("/repo/queue.py", 1, 40)
    renamed["tool_response"] = {"type": "text", "file": {"firstLine": 1, "content": "SECRET"}}
    image = _read("/repo/logo.png", 1, 40)
    image["tool_response"] = {"type": "image", "file": {"base64": "AAAA"}}
    for payload in (renamed, image):
        run_hook(claude, "context-record.py", stdin=payload, env=CODING)
    assert _reads(claude, temp_home, "main") == {"/repo/queue.py": [], "/repo/logo.png": []}
    events = [d for event, d in hook_events(claude, temp_home) if event == "read_without_lines"]
    assert events == [{"fields": ["content", "firstLine"]}]


def test_nothing_is_recorded_without_coding_memory_or_for_other_tools(claude, run_hook, temp_home):
    run_hook(claude, "context-record.py", stdin=_read("/repo/queue.py", 1, 40))
    grep = {**_read("/repo/queue.py", 1, 40), "tool_name": "Grep"}
    run_hook(claude, "context-record.py", stdin=grep, env=CODING)
    assert not (state_dir(claude, temp_home) / "sessions" / SESSION).exists()


def test_lessons_are_kept_per_context_in_the_order_given(claude, isolated_modules):
    record = isolated_modules(claude, "_context_record")
    record.record_lessons_received(SESSION, record.MAIN, ["lesson-1", "lesson-2"])
    record.record_lessons_received(SESSION, record.MAIN, ["lesson-2", "lesson-3"])
    assert record.lessons(SESSION, record.MAIN) == ["lesson-1", "lesson-2", "lesson-3"]
    assert record.lessons(SESSION, record.context_name(AGENT)) == []


def test_a_failure_is_logged_with_the_pid_of_its_hook_run(claude, run_hook, temp_home):
    # An unsafe session id cannot name a record: the hook logs the failure, and the
    # pid ties that line to the hook_run record of the same process (SDK-2024).
    payload = {**_read("/repo/queue.py", 1, 10), "session_id": ".."}
    result = run_hook(claude, "context-record.py", stdin=payload, env=CODING)
    assert result.returncode == 0, result.stderr
    lines = (state_dir(claude, temp_home) / "hook.log").read_text(encoding="utf-8").splitlines()
    [failed] = [json.loads(line) for line in lines if '"context_record.failed"' in line]
    assert isinstance(failed["pid"], int) and failed["pid"] > 0
    assert failed["ts"].endswith("+00:00") and "." in failed["ts"]
