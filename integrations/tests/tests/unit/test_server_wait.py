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


def test_an_answer_in_time_is_handed_back(sw):
    answer = sw.read_within_limit(lambda: {"hits": 2}, session_id=SESSION, prompt_id=PROMPT, **LATE)
    assert answer == sw.Answer(value={"hits": 2}, late=False, line="")


def test_the_first_late_answer_of_a_session_is_a_line_and_later_ones_only_logged(
    suite, sw, temp_home
):
    first = sw.read_within_limit(
        _slow(), session_id=SESSION, prompt_id=PROMPT, seconds=0.05, **LATE
    )
    assert first.late and first.value is None
    assert first.line == (
        "Cognee · the code index did not answer in 0.05 s; this read went through unchanged"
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
