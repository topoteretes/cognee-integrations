"""The Cognee lines a turn shows: every one by default (SDK-2136), and with
``COGNEE_TURN_LINES=limit`` four, plus one summary line (SDK-2022)."""

from __future__ import annotations

import json
import os

import pytest
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, PROMPT, AGENT = "session-turn-1", "prompt-0001", "ad83236d7eb2244bf"
ROUTINE = (
    "small_edit",
    "check_approved",
    "read_skipped",
    "no_review",
    "review_unknown",
    "learning_started",
)
INFO = (
    "lessons_given",
    "search_answered",
    "map_sent",
    "change_handed",
    "review_passed",
    # SDK-2026b: an edit to shared code that was stopped, and a check that approved a change.
    "edit_stopped",
    "change_checked",
)
#: The lines of a review of the whole change (SDK-2028) that are always shown: its start,
#: which explains a wait of minutes, and the results that need attention; and the one for
#: edits that could not be checked is routine.
REVIEW_SHOWN = ("review_started", "review_problems", "review_limit", "review_incomplete")


def test_every_kind_of_line_has_a_group_and_its_words_for_the_summary(turn):
    groups = {kind: group for kind, (group, _one, _many) in turn.LINE_KINDS.items()}
    assert {kind for kind, group in groups.items() if group == "routine"} == set(ROUTINE)
    # A search that got memory is information Cognee gave Claude (SDK-2025).
    assert {kind for kind, group in groups.items() if group == "info"} == {
        *INFO,
        "lesson_applied",
        "lesson_for_file",
        "lesson_learned",
        "memory_added",
    }
    assert {kind for kind, group in groups.items() if group == "problem"} == {
        "problem",
        *REVIEW_SHOWN,
    }


@pytest.fixture
def turn(suite, isolated_modules, monkeypatch):
    """``_turn_lines`` with the budget on (``COGNEE_TURN_LINES=limit``), as SDK-2022 set it."""
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the line budget is a Claude Code feature")
    module = isolated_modules(suite, "_turn_lines")
    monkeypatch.setenv("COGNEE_TURN_LINES", "limit")
    return module


@pytest.fixture
def default_turn(turn, monkeypatch):
    """``_turn_lines`` as it runs by default: ``COGNEE_TURN_LINES`` unset (SDK-2136)."""
    monkeypatch.delenv("COGNEE_TURN_LINES")
    return turn


def _admit(turn, kind, line="", **kwargs):
    return turn.admit_chat_line(SESSION, PROMPT, kind, line or f"Cognee · {kind}", **kwargs)


def _lines(suite, home) -> list[dict]:
    return [detail for event, detail in hook_events(suite, home) if event == "line"]


def test_routine_lines_take_two_places_and_the_summary_counts_them_all(
    suite, turn, run_hook, temp_home
):
    # The acceptance criterion: six routine lines of six types, and no other line.
    shown = [_admit(turn, kind) for kind in ROUTINE]
    assert shown[:2] == ["Cognee · small_edit", "Cognee · check_approved"]
    assert shown[2:] == ["", "", "", ""]

    stop = {"hook_event_name": "Stop", "session_id": SESSION, "prompt_id": PROMPT}
    result = run_hook(suite, "turn-summary.py", stdin=stop, env={"COGNEE_TURN_LINES": "limit"})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "systemMessage": "Cognee · this turn: 1 small edit, 1 check approved, "
        "1 repeated read skipped, 1 review not needed, 1 review not possible, "
        "1 learning run started"
    }
    logged = _lines(suite, temp_home)
    assert [line["kind"] for line in logged] == list(ROUTINE)
    assert [line["decision"] for line in logged] == ["shown"] * 2 + ["held"] * 4
    # hook.log tells that the budget decided these lines.
    assert [line.get("budget") for line in logged] == ["limit"] * len(ROUTINE)


def test_information_may_use_all_four_places_and_problems_are_never_counted(turn):
    assert _admit(turn, "small_edit")
    assert _admit(turn, "problem", "Cognee · the server rejected the key (check ~/.cognee/.env)")
    # Three places are left for information: the kinds after the third are only counted.
    assert [bool(_admit(turn, kind)) for kind in INFO] == [True] * 3 + [False] * (len(INFO) - 3)
    assert _admit(turn, "check_approved") == "", "routine has no place left"
    assert _admit(turn, "problem", "Cognee · a check found 1 problem"), "problems always show"


def test_a_type_shows_once_per_turn_and_a_repetition_is_only_counted(turn):
    assert _admit(turn, "lessons_given", count=2)
    assert _admit(turn, "lessons_given") == ""
    assert _admit(turn, "lessons_given") == ""
    assert turn.close_turn_and_collect_lines(SESSION, PROMPT) == [
        "Cognee · this turn: 4 lessons given"
    ]


def test_each_prompt_is_its_own_turn_and_a_turn_ends_once(turn):
    for kind in ROUTINE[:3]:
        _admit(turn, kind)
    assert turn.admit_chat_line(SESSION, "prompt-0002", "read_skipped", "Cognee · next turn")
    # A line that arrives late for the first turn does not touch the second one.
    assert _admit(turn, "no_review") == ""
    assert turn.close_turn_and_collect_lines(SESSION, "prompt-0002") == [], "nothing was held back"
    assert turn.close_turn_and_collect_lines(SESSION, PROMPT) == [
        "Cognee · this turn: 1 small edit, 1 check approved, 1 repeated read skipped, "
        "1 review not needed"
    ]
    assert turn.close_turn_and_collect_lines(SESSION, PROMPT) == []
    assert turn.close_turn_and_collect_lines(SESSION, "prompt-never-seen") == []


def test_lines_from_a_subagent_wait_for_the_end_of_the_turn(suite, turn, temp_home):
    assert _admit(turn, "problem", "Cognee · check found 1 problem", agent_id=AGENT) == ""
    assert _admit(turn, "check_approved", agent_id=AGENT) == ""
    assert _admit(turn, "small_edit")
    assert _admit(turn, "read_skipped")

    # The problem shows; the approved check finds the routine places taken.
    assert turn.close_turn_and_collect_lines(SESSION, PROMPT) == [
        "Cognee · check found 1 problem",
        "Cognee · this turn: 1 small edit, 1 check approved, 1 repeated read skipped",
    ]
    decisions = [(line["kind"], line["decision"]) for line in _lines(suite, temp_home)]
    assert decisions[:2] == [("problem", "waiting"), ("check_approved", "waiting")]
    assert decisions[-2:] == [("problem", "shown"), ("check_approved", "held")]


def test_a_line_from_a_background_subagent_is_shown_at_the_next_stop(suite, turn, temp_home):
    # A subagent in the background runs on after the turn that started it has ended,
    # and its hooks still carry that turn's prompt_id. The next Stop of the main
    # conversation ends another turn: the line is shown there.
    assert _admit(turn, "small_edit")
    assert turn.close_turn_and_collect_lines(SESSION, PROMPT) == []
    late = "Cognee · skipped a repeated read of queue.py"
    assert _admit(turn, "read_skipped", late, agent_id=AGENT) == ""
    assert _admit(turn, "problem", "Cognee · check found 1 problem", agent_id=AGENT) == ""

    assert turn.close_turn_and_collect_lines(SESSION, "prompt-0002") == [
        late,
        "Cognee · check found 1 problem",
    ]
    assert turn.close_turn_and_collect_lines(SESSION, "prompt-0002") == [], "shown once"
    released = [line for line in _lines(suite, temp_home) if line.get("released")]
    assert [line["prompt_id"] for line in released] == ["prompt-0002", "prompt-0002"]


def test_waiting_lines_count_in_the_turn_that_shows_them(turn):
    # The turn that ends has used its two routine places: the waiting line is held
    # and the summary counts it.
    for kind in ("small_edit", "check_approved"):
        assert turn.admit_chat_line(SESSION, "prompt-0002", kind, f"Cognee · {kind}")
    assert _admit(turn, "read_skipped", agent_id=AGENT) == ""
    assert turn.close_turn_and_collect_lines(SESSION, "prompt-0002") == [
        "Cognee · this turn: 1 small edit, 1 check approved, 1 repeated read skipped"
    ]
    # A Stop that comes again for the same turn tells only of what arrived since.
    assert _admit(turn, "problem", "Cognee · check found 1 problem", agent_id=AGENT) == ""
    assert turn.close_turn_and_collect_lines(SESSION, "prompt-0002") == [
        "Cognee · check found 1 problem"
    ]


def test_the_summary_names_an_applied_lesson_that_was_not_shown_first(turn):
    for kind in INFO[:4]:
        _admit(turn, kind)
    quote = "Run the plugin tests with ENV=test"
    assert _admit(turn, "lesson_applied", count=2, quote=quote) == ""
    [summary] = turn.close_turn_and_collect_lines(SESSION, PROMPT)
    assert summary.startswith(f'Cognee · this turn: applied "{quote}" and 1 more, 1 lesson given')


def test_without_a_prompt_id_or_a_record_every_line_is_shown(suite, turn, temp_home):
    for kind in ROUTINE:
        assert turn.admit_chat_line(SESSION, "", kind, f"Cognee · {kind}")
    assert not (state_dir(suite, temp_home) / "sessions" / SESSION / "turn.json").exists()

    broken = state_dir(suite, temp_home) / "sessions" / SESSION / "turn.json"
    broken.mkdir(parents=True)  # a directory where the record should be
    for kind in ROUTINE:
        assert _admit(turn, kind), "a record that cannot be written never costs a line"
    assert any(event == "failed" for event, _ in hook_events(suite, temp_home))


def test_an_unknown_line_type_is_a_programming_error(turn):
    with pytest.raises(ValueError):
        _admit(turn, "routine-ish")


def test_the_stop_hook_is_silent_when_nothing_was_held_back(suite, turn, run_hook):
    _admit(turn, "small_edit")
    stop = {"hook_event_name": "Stop", "session_id": SESSION, "prompt_id": PROMPT}
    result = run_hook(suite, "turn-summary.py", stdin=stop)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_the_summary_hook_is_synchronous(suite, turn):
    groups = json.loads(suite.hooks_json.read_text(encoding="utf-8"))["hooks"]["Stop"]
    [entry] = [
        hook for group in groups for hook in group["hooks"] if "turn-summary.py" in hook["command"]
    ]
    assert not entry.get("async"), "Claude Code shows no line from an async hook"


# --- By default every line is shown, and no summary line follows (SDK-2136) -----------


def test_by_default_six_routine_lines_all_show_and_no_summary_follows(
    suite, default_turn, run_hook, temp_home
):
    assert [_admit(default_turn, kind) for kind in ROUTINE] == [
        f"Cognee · {kind}" for kind in ROUTINE
    ]

    stop = {"hook_event_name": "Stop", "session_id": SESSION, "prompt_id": PROMPT}
    result = run_hook(suite, "turn-summary.py", stdin=stop)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", "nothing was held back, so no summary line"
    logged = _lines(suite, temp_home)
    assert [line["kind"] for line in logged] == list(ROUTINE)
    assert [line["decision"] for line in logged] == ["shown"] * len(ROUTINE)
    assert all("budget" not in line for line in logged), "no budget decided them"


def test_by_default_a_type_shows_each_time(default_turn):
    for name in ("queue.py", "worker.py", "notes.py"):
        line = f"Cognee · skipped a repeated read of {name}"
        assert _admit(default_turn, "read_skipped", line) == line
    assert default_turn.close_turn_and_collect_lines(SESSION, PROMPT) == []


def test_by_default_lines_from_a_subagent_all_show_at_the_stop(suite, default_turn, temp_home):
    assert _admit(default_turn, "small_edit")
    assert _admit(default_turn, "check_approved")
    waiting = ("read_skipped", "check_approved", "no_review")
    for kind in waiting:
        assert _admit(default_turn, kind, agent_id=AGENT) == "", "a subagent's line still waits"
    # Shown at the Stop, also the kind the main conversation showed already.
    assert default_turn.close_turn_and_collect_lines(SESSION, PROMPT) == [
        f"Cognee · {kind}" for kind in waiting
    ]
    released = [line for line in _lines(suite, temp_home) if line.get("released")]
    assert [line["decision"] for line in released] == ["shown"] * len(waiting)
    assert all("budget" not in line for line in released)


@pytest.mark.parametrize("value", ["", "all", "yes", "true", "1"])
def test_only_the_value_limit_turns_the_budget_on(turn, monkeypatch, value):
    monkeypatch.setenv("COGNEE_TURN_LINES", value)
    assert all(_admit(turn, kind) for kind in ROUTINE)
    assert turn.close_turn_and_collect_lines(SESSION, PROMPT) == []


@pytest.mark.parametrize("value", ["LIMIT", " limit "])
def test_the_value_limit_is_read_in_any_case_and_without_spaces(turn, monkeypatch, value):
    monkeypatch.setenv("COGNEE_TURN_LINES", value)
    assert [bool(_admit(turn, kind)) for kind in ROUTINE] == [True] * 2 + [False] * 4


def test_the_budget_can_be_turned_on_in_the_env_file(default_turn, tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("COGNEE_TURN_LINES=limit\n", encoding="utf-8")
    monkeypatch.setenv("COGNEE_ENV_FILE", str(env_file))
    try:
        shown = [bool(_admit(default_turn, kind)) for kind in ROUTINE]
        assert shown == [True] * 2 + [False] * 4
    finally:
        os.environ.pop("COGNEE_TURN_LINES", None)  # the env file set it, outside monkeypatch
