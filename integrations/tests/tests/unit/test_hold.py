"""Hold something once per turn (SDK-2026a)."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, PROMPT, OTHER = "session-hold-1", "prompt-0001", "prompt-0002"


@pytest.fixture
def hold(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: holding a turn is a Claude Code feature")
    return isolated_modules(suite, "_hold")


def _events(suite, home) -> list:
    return [(name, detail) for name, detail in hook_events(suite, home) if name in EVENTS]


EVENTS = ("held", "released", "failed")


def test_the_first_ask_of_a_turn_holds_and_no_later_one_does(hold, suite, temp_home):
    assert not hold.held(SESSION, PROMPT, "review")
    assert hold.hold(SESSION, PROMPT, "review") is True
    assert hold.hold(SESSION, PROMPT, "review") is False
    assert hold.held(SESSION, PROMPT, "review")
    # Another key, and another turn, have their own hold.
    assert hold.hold(SESSION, PROMPT, "edit:queue.py") is True
    assert hold.hold(SESSION, OTHER, "review") is True
    assert _events(suite, temp_home) == [
        ("held", {"key": "review", "prompt_id": PROMPT}),
        ("held", {"key": "edit:queue.py", "prompt_id": PROMPT}),
        ("held", {"key": "review", "prompt_id": OTHER}),
    ]


def test_a_release_records_how_the_hold_ended_and_the_turn_is_not_held_again(
    hold, suite, temp_home
):
    assert hold.hold(SESSION, PROMPT, "review")
    hold.release(SESSION, PROMPT, "review", "reviewed")
    assert hold.held(SESSION, PROMPT, "review")
    assert hold.hold(SESSION, PROMPT, "review") is False
    record = json.loads(
        (state_dir(suite, temp_home) / "sessions" / SESSION / "hold.json").read_text()
    )
    assert record["holds"][PROMPT + ":review"] == {"outcome": "reviewed"}
    assert _events(suite, temp_home)[-1] == (
        "released",
        {"key": "review", "prompt_id": PROMPT, "outcome": "reviewed"},
    )


def test_a_release_without_a_hold_counts_as_the_turns_hold(hold):
    # A turn that ended with "no review" is not held afterwards.
    hold.release(SESSION, PROMPT, "review", "no_review")
    assert hold.held(SESSION, PROMPT, "review")
    assert hold.hold(SESSION, PROMPT, "review") is False


def test_hooks_that_ask_at_the_same_time_get_one_hold(hold):
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: hold.hold(SESSION, PROMPT, "review"), range(16)))
    # Never two: a hook that could not get the record in time holds nothing.
    assert answers.count(True) == 1


def test_nothing_is_held_without_a_turn_or_with_a_record_that_cannot_be_used(
    hold, suite, temp_home
):
    assert hold.hold(SESSION, "", "review") is False
    assert hold.hold("", PROMPT, "review") is False
    assert hold.hold("../elsewhere", PROMPT, "review") is False
    assert not hold.held("../elsewhere", PROMPT, "review")
    assert [name for name, _detail in _events(suite, temp_home)] == ["failed"]
    # A record that is not JSON is started again, and holds.
    path = state_dir(suite, temp_home) / "sessions" / SESSION / "hold.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    assert hold.hold(SESSION, PROMPT, "review") is True


def test_the_record_keeps_the_latest_holds(hold, suite, temp_home):
    for number in range(hold._HOLDS_KEPT + 3):
        assert hold.hold(SESSION, f"prompt-{number:04d}", "review")
    record = json.loads(
        (state_dir(suite, temp_home) / "sessions" / SESSION / "hold.json").read_text()
    )
    assert len(record["holds"]) == len(record["order"]) == hold._HOLDS_KEPT
    assert not hold.held(SESSION, "prompt-0000", "review")
    assert hold.held(SESSION, f"prompt-{hold._HOLDS_KEPT + 2:04d}", "review")


def test_a_hold_keeps_the_words_its_caller_adds_until_it_ends(hold):
    # The edits area keeps which edits a file's stop refused: several in one message.
    assert hold.hold(SESSION, PROMPT, "edit:queue.py", note="first")
    assert hold.add_to_hold_note(SESSION, PROMPT, "edit:queue.py", "second")
    assert hold.add_to_hold_note(SESSION, PROMPT, "edit:queue.py", "first"), "said twice, kept once"
    assert hold.read_hold_note(SESSION, PROMPT, "edit:queue.py").split() == ["second", "first"]
    # Nothing is added to a hold that is not there, or that has ended.
    assert not hold.add_to_hold_note(SESSION, PROMPT, "edit:cli.py", "word")
    hold.release(SESSION, PROMPT, "edit:queue.py", "repeated")
    assert not hold.add_to_hold_note(SESSION, PROMPT, "edit:queue.py", "third")
