"""A subagent's answer, wherever Claude Code put it (``_agent_report``).

Newer Claude Code versions have a subagent hand its answer back with the
``SubagentHandback`` tool: the ``Agent`` call's ``content`` then only says that
the answer was delivered as a message, and the subagent's last message is that
tool call.
"""

from __future__ import annotations

import json
import time

import pytest
from utils.coding_memory import handback_transcript

AGENT = "a32e56f984221cb1e"
DELIVERED = (
    'This agent\'s report was delivered to you as a message from "a32e56f984221cb1e" '
    "(its SubagentHandback call). Read it there; it is not repeated here."
)


@pytest.fixture
def report(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: Cognee's subagents are a Claude Code feature")
    return isolated_modules(suite, "_agent_report")


def _answer(conclusion: str) -> str:
    item = {"conclusion": conclusion, "command": "cognee-adhoc c.py", "verdict": "passed"}
    block = json.dumps({"conclusions": [item], "lessons": []})
    return "Done.\n\n```cognee-conclusions\n" + block + "\n```"


def _session(tmp_path):
    """A session transcript and the folder Claude Code keeps its subagents' in."""
    session = tmp_path / "project" / "session-1.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text("", encoding="utf-8")
    return session, tmp_path / "project" / "session-1" / "subagents"


def test_the_agent_calls_result_gives_the_handed_back_answer(report):
    handed = {
        "content": [{"type": "text", "text": DELIVERED}],
        "handbackReport": {"text": _answer("empty batches are skipped")},
        "agentId": AGENT,
    }
    assert report.read_tool_response(handed) == (_answer("empty batches are skipped"), "handback")
    # A subagent that ends on its own text: the call's content, as before.
    plain = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
    assert report.read_tool_response(plain) == ("a\nb", "content")
    empty = {"content": "c", "handbackReport": {"text": ""}}
    assert report.read_tool_response(empty) == ("c", "content")
    assert report.read_tool_response(None) == ("", "content")


def test_the_subagents_transcript_is_found_from_the_sessions(report, tmp_path):
    session, subagents = _session(tmp_path)
    expected = str(subagents / f"agent-{AGENT}.jsonl")
    assert report.transcript_path({"transcript_path": str(session)}, AGENT) == expected
    # SubagentStop names it itself.
    named = {"agent_transcript_path": "/x/agent.jsonl", "transcript_path": str(session)}
    assert report.transcript_path(named, AGENT) == "/x/agent.jsonl"
    # An agent id that is not one never makes a path.
    assert report.transcript_path({"transcript_path": str(session)}, "../../etc/passwd") == ""
    assert report.transcript_path({"transcript_path": str(session)}, "") == ""
    assert report.transcript_path({}, AGENT) == ""


def test_the_accepted_handback_is_the_answer(report, tmp_path):
    path = tmp_path / "agent.jsonl"
    handback_transcript(path, _answer("first"), _answer("second"), refused=(1,))
    # The second report was refused: Claude got the first.
    assert report.handback_in_transcript(str(path)) == _answer("first")
    handback_transcript(path, _answer("first"), _answer("second"))
    assert report.handback_in_transcript(str(path)) == _answer("second")
    # A call whose result is not written yet still counts, when no other was accepted.
    path.write_text(path.read_text(encoding="utf-8").splitlines()[2] + "\n", encoding="utf-8")
    assert report.handback_in_transcript(str(path)) == _answer("first")


def test_a_transcript_without_a_handback_gives_nothing(report, tmp_path):
    path = tmp_path / "agent.jsonl"
    path.write_text('not json SubagentHandback\n{"type": "user"}\n', encoding="utf-8")
    assert report.handback_in_transcript(str(path)) == ""
    assert report.handback_in_transcript(str(tmp_path / "missing.jsonl")) == ""
    assert report.handback_in_transcript("") == ""


def test_the_answer_is_the_first_place_that_holds_a_list(report, tmp_path):
    session, subagents = _session(tmp_path)
    payload = {"transcript_path": str(session)}
    own = _answer("from the message")
    assert report.answer(own, "content", payload, AGENT) == (own, "content")
    # The message holds no list and the transcript holds none: the message stands.
    assert report.answer(DELIVERED, "content", payload, AGENT) == (DELIVERED, "content")
    handback_transcript(subagents / f"agent-{AGENT}.jsonl", _answer("from the transcript"))
    from_transcript = (_answer("from the transcript"), "transcript")
    assert report.answer(DELIVERED, "content", payload, AGENT) == from_transcript
    assert report.answer("", "last_message", payload, AGENT) == from_transcript
    # A list in the message is taken before the transcript is read.
    assert report.answer(own, "last_message", payload, AGENT) == (own, "last_message")
    # A hand-back without a list is the answer all the same: the subagent has ended.
    handback_transcript(subagents / f"agent-{AGENT}.jsonl", "All good, I think.")
    assert report.answer(DELIVERED, "content", payload, AGENT) == (
        "All good, I think.",
        "transcript",
    )


def test_the_subagents_still_at_work_are_read_from_the_stop_payload(report):
    """SDK-2158: one reader of ``background_tasks`` for the edit handover and the review."""
    tasks = [
        {"id": "ab1", "type": "subagent", "status": "running", "agent_type": "cognee-memory:x"},
        {"id": "b2", "type": "shell", "status": "running", "command": "sleep 9"},
        "not a task",
        {"type": "subagent", "agent_type": ""},
    ]
    assert report.tasks_at_work({"background_tasks": tasks}) == {"ab1", "b2"}
    assert report.tasks_at_work({"background_tasks": []}) == set()
    # Without the list (a Claude Code from before it), the caller decides.
    assert report.tasks_at_work({}) is None
    assert report.tasks_at_work({"background_tasks": "none"}) is None


def test_a_subagent_is_still_at_work_while_claude_code_lists_its_id(report):
    """By id, never by type: two subagents of one type are two (SDK-2158 review)."""
    now = time.time()
    listed = {"background_tasks": [{"id": "ab1", "type": "subagent", "agent_type": "x"}]}
    assert report.still_working(listed, "ab1", now, 60) is True
    # Another subagent of the same type is not at work because "ab1" is.
    assert report.still_working(listed, "cd2", now, 60) is False
    # Listed past the limit: one that hangs does not keep anything waiting for ever.
    assert report.still_working(listed, "ab1", now - 61, 60) is False
    # Without the list, the caller decides.
    assert report.still_working({}, "ab1", now, 60) is None


def test_the_log_keeps_a_bounded_sorted_list_of_the_ids_at_work(report):
    tasks = [{"id": "t{:02d}".format(n)} for n in range(30, 0, -1)]
    kept = report.listed_for_log({"background_tasks": tasks})
    assert kept == ["t{:02d}".format(n) for n in range(1, report.LISTED_IN_LOG + 1)]
    assert report.listed_for_log({"background_tasks": []}) == []
    assert report.listed_for_log({}) is None
