"""How long a hook waits for the Cognee server inside a turn (SDK-2022)."""

from __future__ import annotations

import time

import pytest
from utils.hooklog import hook_events

SESSION, PROMPT = "session-wait-1", "prompt-0001"
LATE = {"waited_for": "the code index", "instead": "this read went through unchanged"}


@pytest.fixture
def sw(suite, isolated_modules, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the server wait is a Claude Code module")
    monkeypatch.delenv("COGNEE_HOOK_SERVER_WAIT", raising=False)
    return isolated_modules(suite, "_server_wait")


def _slow(seconds=0.5):
    def request():
        time.sleep(seconds)
        return "late answer"

    return request


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("", 2.0), ("3.5", 3.5), ("0.5", 0.5), ("0", 2.0), ("-1", 2.0), ("soon", 2.0), ("inf", 2.0)],
)
def test_the_limit_is_two_seconds_unless_the_setting_says_otherwise(
    sw, monkeypatch, value, seconds
):
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", value)
    assert sw.wait_seconds() == seconds


def test_a_late_answer_pauses_its_key_for_a_minute(suite, sw, temp_home):
    calls = []
    first = sw.read_within_limit(_slow(), session_id=SESSION, slow_key="a", seconds=0.05, **LATE)
    assert first.late
    again = sw.read_within_limit(
        lambda: calls.append("a"), session_id=SESSION, slow_key="a", **LATE
    )
    assert again == sw.Answer(late=True) and calls == []
    other = sw.read_within_limit(lambda: "ok", session_id=SESSION, slow_key="b", **LATE)
    assert other == sw.Answer(value="ok")
    assert len([event for event, _ in hook_events(suite, temp_home) if event == "late"]) == 1


@pytest.mark.parametrize("seconds", [0, 0.01])
def test_a_request_with_no_time_left_is_not_sent_and_not_counted_as_late(
    suite, sw, temp_home, seconds
):
    calls = []
    answer = sw.read_within_limit(
        lambda: calls.append("sent"),
        session_id=SESSION,
        prompt_id=PROMPT,
        slow_key="a",
        seconds=seconds,
        **LATE,
    )
    assert answer == sw.Answer(late=True, line="") and calls == []
    assert not sw.is_marker_recent("a", 60)
    events = hook_events(suite, temp_home)
    assert [event for event, _ in events] == ["skipped"]
    assert events[0][1]["reason"] == "no_time_left"
    # The session's one late line is still free for a request that really is late.
    assert sw.read_within_limit(_slow(), session_id=SESSION, seconds=0.05, **LATE).line


def test_an_answer_in_time_is_handed_back(sw):
    answer = sw.read_within_limit(lambda: {"hits": 2}, session_id=SESSION, prompt_id=PROMPT, **LATE)
    assert answer == sw.Answer(value={"hits": 2}, late=False, line="")


def test_the_late_line_names_the_whole_limit_not_what_was_left_of_it(sw, monkeypatch):
    # A hook that asks two questions gives the second what is left of its limit.
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "0.5")
    late = sw.read_within_limit(_slow(), session_id=SESSION, prompt_id=PROMPT, seconds=0.05, **LATE)
    assert late.line == (
        "Cognee · the code index did not answer in 0.5 s; this read went through unchanged"
    )


def test_the_late_line_names_the_limit_of_a_hook_that_waits_longer(sw):
    # The first prompt of a session waits 8 s for the start lessons, not the usual 2 s.
    late = sw.read_within_limit(
        _slow(), session_id=SESSION, prompt_id=PROMPT, seconds=0.05, hook_seconds=8.0, **LATE
    )
    assert late.line == (
        "Cognee · the code index did not answer in 8 s; this read went through unchanged"
    )


def test_the_first_late_answer_of_a_session_is_a_line_and_later_ones_only_logged(
    suite, sw, temp_home
):
    first = sw.read_within_limit(
        _slow(), session_id=SESSION, prompt_id=PROMPT, seconds=0.05, **LATE
    )
    assert first.late and first.value is None
    assert first.line == (
        "Cognee · the code index did not answer in 2 s; this read went through unchanged"
    )
    second = sw.read_within_limit(
        _slow(), session_id=SESSION, prompt_id=PROMPT, seconds=0.05, **LATE
    )
    assert second == sw.Answer(late=True)

    events = hook_events(suite, temp_home)
    late = [detail for event, detail in events if event == "late"]
    assert [d["first"] for d in late] == [True, False]
    assert all(d["what"] == "the code index" and d["limit_s"] == 0.05 for d in late)
    # The line went through the turn's budget, as a problem.
    lines = [detail for event, detail in events if event == "line"]
    assert [(d["group"], d["decision"]) for d in lines] == [("problem", "shown")]


def test_a_late_answer_inside_a_subagent_waits_for_the_main_conversation(
    suite, sw, isolated_modules, temp_home
):
    # The user does not see a line sent from inside a subagent, so the session's one
    # late line is not spent there: it waits, and the next Stop shows it.
    agent = "ad83236d7eb2244bf"
    answer = sw.read_within_limit(
        _slow(), session_id=SESSION, prompt_id=PROMPT, agent_id=agent, seconds=0.05, **LATE
    )
    assert answer == sw.Answer(late=True), "nothing to show inside the subagent"
    [late] = [detail for event, detail in hook_events(suite, temp_home) if event == "late"]
    assert late["first"] and late["agent_id"] == agent
    assert sw._turn_lines.close_turn_and_collect_lines(SESSION, "prompt-0002") == [
        "Cognee · the code index did not answer in 2 s; this read went through unchanged"
    ]


def test_a_timeout_of_the_request_itself_is_an_error_not_a_late_answer(suite, sw, temp_home):
    # A socket that times out raises TimeoutError too. Only the limit of this
    # function makes an answer late; anything the request raises is the caller's.
    def request():
        raise TimeoutError("the socket timed out")

    with pytest.raises(TimeoutError, match="the socket timed out"):
        sw.read_within_limit(request, session_id=SESSION, prompt_id=PROMPT, **LATE)
    assert [event for event, _ in hook_events(suite, temp_home) if event == "late"] == []
    # The session's one late line is still there for a real late answer.
    assert sw.read_within_limit(
        _slow(), session_id=SESSION, prompt_id=PROMPT, seconds=0.05, **LATE
    ).line


def test_each_session_gets_its_own_first_line(sw):
    assert sw.read_within_limit(_slow(), session_id="session-a", seconds=0.05, **LATE).line
    assert sw.read_within_limit(_slow(), session_id="session-b", seconds=0.05, **LATE).line


def test_without_a_session_a_late_answer_is_only_logged(suite, sw, temp_home):
    assert sw.read_within_limit(_slow(), session_id="", seconds=0.05, **LATE) == sw.Answer(
        late=True
    )
    assert [event for event, _ in hook_events(suite, temp_home)] == ["late"]


def test_an_error_from_the_server_is_the_hooks_as_before(sw):
    def request():
        raise ConnectionRefusedError("server down")

    with pytest.raises(ConnectionRefusedError):
        sw.read_within_limit(request, session_id=SESSION, **LATE)
