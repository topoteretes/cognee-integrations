"""The list a Cognee subagent ends its answer with (SDK-2026a)."""

from __future__ import annotations

import json

import pytest

PROBLEM = {
    "conclusion": "an empty batch is sent twice",
    "command": "cognee-adhoc worker_empty.py",
    "output": "AssertionError: 2 != 1",
    "verdict": "problem",
}
PASSED = {"conclusion": "retries stop at three", "command": "pytest -k retry", "verdict": "passed"}
UNCHECKED = {"conclusion": "the dashboard still reads the old field", "verdict": "unchecked"}


@pytest.fixture
def conclusions(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: Cognee's subagents are a Claude Code feature")
    return isolated_modules(suite, "_conclusions")


def _block(data, name="cognee-conclusions") -> str:
    body = data if isinstance(data, str) else json.dumps(data, indent=1)
    return "```{}\n{}\n```".format(name, body)


def test_the_block_at_the_end_of_an_answer_is_read(conclusions):
    answer = "I tested three things.\n\n" + _block(
        {"conclusions": [PROBLEM, PASSED, UNCHECKED], "lessons": ["lesson-12", 7]}
    )
    assert conclusions.parse(answer) == {
        "conclusions": [PROBLEM, PASSED, UNCHECKED],
        "lessons": ["lesson-12", "7"],
    }


def test_the_last_block_counts_and_lessons_may_be_left_out(conclusions):
    answer = "\n".join(
        [
            "A first draft:",
            _block({"conclusions": [UNCHECKED]}),
            "After the test:",
            _block({"conclusions": [PROBLEM]}).replace("\n", "\r\n"),
            "That is all.",
        ]
    )
    assert conclusions.parse(answer) == {"conclusions": [PROBLEM], "lessons": []}
    assert conclusions.parse(_block({"conclusions": []})) == {"conclusions": [], "lessons": []}


@pytest.mark.parametrize(
    "answer",
    [
        "",
        None,
        "Everything passed, no problems.",
        _block({"conclusions": [PROBLEM]}, name="json"),
        _block("{not json"),
        _block([PROBLEM]),
        _block({"conclusions": PROBLEM}),
        _block({"findings": [PROBLEM]}),
        _block({"conclusions": [PROBLEM, "the second one"]}),
        _block({"conclusions": [{**PROBLEM, "verdict": "likely"}]}),
        _block({"conclusions": [{"command": "pytest", "verdict": "passed"}]}),
        # A problem or a pass nobody ran a command for is a guess: only unchecked may lack one.
        _block({"conclusions": [{"conclusion": "it is sent twice", "verdict": "problem"}]}),
        _block({"conclusions": [{"conclusion": "it works", "command": " ", "verdict": "passed"}]}),
    ],
)
def test_anything_that_is_not_exactly_the_list_is_no_list(conclusions, answer):
    # One conclusion with an unknown verdict makes the whole list invalid: a guess
    # is never counted as a finding.
    assert conclusions.parse(answer) is None


def test_a_later_block_that_is_invalid_does_not_fall_back_to_an_earlier_one(conclusions):
    answer = _block({"conclusions": [PROBLEM]}) + "\n" + _block("{broken")
    assert conclusions.parse(answer) is None


def test_the_example_the_subagents_are_given_is_a_valid_list(conclusions, suite):
    # The skill that tells a subagent the format, and the reader of that format.
    skill = suite.scripts_dir.parent / "skills" / "cognee-subagent-rules" / "SKILL.md"
    text = skill.read_text(encoding="utf-8")
    parsed = conclusions.parse(text[text.index("```cognee-conclusions") :])
    assert [each["verdict"] for each in parsed["conclusions"]] == ["problem", "unchecked"]
    for verdict in conclusions.VERDICTS:
        assert f"`{verdict}`" in text
    # What every subagent shares, and nothing a subagent that edits could not keep.
    assert "only place you write" not in text
