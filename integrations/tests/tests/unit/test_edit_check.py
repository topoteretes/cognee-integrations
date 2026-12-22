"""Asking for a check of a change to shared code (SDK-2026b), Claude Code only."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

SESSION, AGENT = "session-check-1", "ad83236d7eb2244bf"


@pytest.fixture
def check(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the check of a change is a Claude Code feature")
    return isolated_modules(suite, "_edit_check")


@pytest.fixture
def root(tmp_path):
    folder = (tmp_path / "repo").resolve()
    for name in ("app/cli.py", "app/worker.py", "tests/test_queue.py"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x = 1\n", encoding="utf-8")
    return folder


def _read(root: Path, name: str, context: str) -> None:
    record = importlib.import_module("_context_record")
    record.record_lines_read(SESSION, context, str(root / name), 1, 1)


def test_the_callers_nobody_opened_are_those_no_context_has_read(check, root):
    users = ["app/cli.py", "app/worker.py", "tests/test_queue.py", "app/gone.py"]
    # Nothing read yet: every caller that exists, in the order enola gave them.
    assert check.list_unread_callers(SESSION, str(root), users) == users[:3]
    # The main conversation opened one, a subagent another: both count as opened.
    _read(root, "app/cli.py", "main")
    _read(root, "tests/test_queue.py", "agent-" + AGENT)
    assert check.list_unread_callers(SESSION, str(root), users) == ["app/worker.py"]
    assert check.list_unread_callers("another-session", str(root), users) == users[:3]
    # A file edited in the session was opened too, even if nothing read it first. Seen
    # in a real session: Claude rewrote a test file, and it was listed as unopened.
    record = importlib.import_module("_edit_record")
    edit = {"path": str(root / "app" / "worker.py"), "after_hash": "h"}
    record.add_edits(SESSION, "prompt-0001", [edit], [False])
    assert check.list_unread_callers(SESSION, str(root), users) == []


def test_at_most_ten_callers_are_named(check, root):
    users = []
    for number in range(14):
        users.append(f"app/user{number:02d}.py")
        (root / users[-1]).write_text("x = 1\n", encoding="utf-8")
    assert check.list_unread_callers(SESSION, str(root), users * 2) == users[:10]


def test_the_request_names_the_item_the_files_and_the_unread_callers(check):
    request = check.build_check_request_text(
        "make send_batch skip empty batches", ["app/queue.py"], ["app/worker.py"]
    )
    assert request.splitlines()[0] == "## Cognee · check this change before you go on"
    assert "make send_batch skip empty batches" in request
    assert "`cognee-check` subagent" in request and "app/queue.py" in request
    assert "nobody has opened in this session: app/worker.py." in request
    # With every caller opened, the request does not speak of them.
    assert "nobody has opened" not in check.build_check_request_text("item", ["app/queue.py"], [])


def test_an_item_claude_gave_the_edit_subagent_is_asked_for_in_claudes_own_words(check):
    """The plugin keeps the first 600 characters of the item, and showed them as "the
    item, word for word" (seen in a real session: cut in the middle of a sentence, and
    superseded by a message). The copy says where it was cut, and Claude is asked for
    the item as it last gave it."""
    long = "make send_batch skip empty batches. " * 30
    kept = check.keep_item_text(long)
    assert kept == long[:600] + " [… cut here]"
    assert check.keep_item_text("short") == "short" and check.keep_item_text(None) == ""
    request = check.build_check_request_text(kept, ["app/queue.py"], [], revisions=[])
    assert "- the item as you last gave it to the edit subagent, word for word" in request
    assert "not from the copy above" in request and "You then sent" not in request
    # An item in the plugin's own words is the item.
    own = check.build_check_request_text("the change you just made to app/queue.py", ["a"], [])
    assert "- the item, word for word;" in own and "as you last gave it" not in own


def test_the_two_subagents_are_defined_as_the_code_names_them(check, suite):
    stop = importlib.import_module("_edit_stop")
    agents = suite.scripts_dir.parent / "agents"
    for name, writes_code in ((stop.EDIT_AGENT, True), (check.CHECK_AGENT, False)):
        text = (agents / f"{name}.md").read_text(encoding="utf-8")
        header = text.split("---")[1]
        assert f"name: {name}\n" in header and "- cognee-subagent-rules" in header
        tools = next(line for line in header.splitlines() if line.startswith("tools:"))
        assert ("Edit" in tools) == writes_code, "only the edit subagent changes the project"
        # A refusal by the plugin is an instruction: a subagent ignores it unless told.
        assert "starts with `Cognee ·`" in text and "cognee-conclusions" not in text


def test_a_repeated_edit_is_not_checked_when_the_whole_change_is_reviewed_at_the_end(
    check, root, tmp_path, monkeypatch
):
    hold = importlib.import_module("_hold")
    record = importlib.import_module("_edit_record")
    stop = importlib.import_module("_edit_stop")
    prompt, path = "prompt-0001", str(root / "app" / "worker.py")
    # Claude was stopped, and sent the same edit again: it made the change itself.
    assert hold.hold(SESSION, prompt, stop.build_hold_key(path))
    hold.release(SESSION, prompt, stop.build_hold_key(path), stop.REPEATED)
    edit = {"path": path, "verdict": "nontrivial", "users": ["app/cli.py"], "after_hash": "h"}
    record.add_edits(SESSION, prompt, [edit], [False])
    payload = {"session_id": SESSION, "prompt_id": prompt, "cwd": str(root)}
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    # The plugin has the review of the whole change, and it is on: nothing is asked
    # now, and nothing is spent, so the check can still be asked for later.
    review = tmp_path / "_review.py"
    review.write_text("", encoding="utf-8")
    monkeypatch.setattr(check, "_REVIEW_MODULE", review)
    assert check.is_end_of_turn_review_on()
    assert check.will_turn_still_be_reviewed(SESSION, prompt)
    assert check.build_check_request_after_own_change(payload, path) == ""
    # The review holds a turn once. An edit Claude repeats after that, to fix what the
    # review found, is reviewed by nothing: the check is asked for again.
    assert check.will_turn_still_be_reviewed(SESSION, "prompt-0002")
    assert hold.hold(SESSION, "prompt-0002", "review")
    assert not check.will_turn_still_be_reviewed(SESSION, "prompt-0002")
    # The review is switched off, or coding memory is: this check is the only one.
    monkeypatch.setenv("COGNEE_CODING_REVIEW", "false")
    assert not check.is_end_of_turn_review_on()
    monkeypatch.delenv("COGNEE_CODING_REVIEW")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "false")
    assert not check.is_end_of_turn_review_on()
    # A plugin without the review: the same.
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.setattr(check, "_REVIEW_MODULE", tmp_path / "missing.py")
    assert not check.is_end_of_turn_review_on()
