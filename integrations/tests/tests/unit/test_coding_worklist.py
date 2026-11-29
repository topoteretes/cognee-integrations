"""Open items carried across sessions (``_worklist.py``, Claude Code).

The server keeps the worklist on its session summaries: each summary row lists
the items its session left open and the ids of earlier items it resolved. The
plugin only prints what is still open. A server with ``coding_memory_v1`` returns
the list itself (test_coding_read.py); these tests pin the reading from a server
without it, through the dataset listing (opened minus closed, within one
project), and the two texts given at session start. The listing is faked at
``_worklist._rows``.
"""

from __future__ import annotations

import time

import pytest

PROJECT = ["project-shop-1234"]


@pytest.fixture
def wl(suite, isolated_modules, monkeypatch, tmp_path):
    if suite.name != "claude-code":
        pytest.skip("the worklist ships with Claude Code")
    module = isolated_modules(suite, "_worklist")
    cm = module._coding_memory
    module.logged = []
    monkeypatch.setattr(module, "hook_log", lambda *a: module.logged.append(a))
    monkeypatch.setattr(cm, "_session", lambda: ("claude_s1", "agent_sessions"))
    monkeypatch.setattr(cm, "project_scope", lambda *a: list(PROJECT))
    monkeypatch.setattr(cm, "_reader", lambda: None)  # a server without coding_memory_v1
    module.cwd = str(tmp_path)
    return module


def summary(session, updated, opened=(), closed=(), project=PROJECT, **extra) -> dict:
    return {
        "id": "row-" + session,
        "externalMetadata": {
            "summary_type": "session_summary",
            "session_id": session,
            "updated_at": updated,
            "project_node_sets": list(project),
            "opened_items": [{"id": ident, "text": text} for ident, text in opened],
            "closed_items": list(closed),
            **extra,
        },
    }


def deadline() -> float:
    return time.monotonic() + 5.0


def test_open_items_are_what_was_opened_and_never_closed(wl):
    rows = [
        summary(
            "s1",
            "2026-11-27T10:00:00+00:00",
            opened=[("a1", "Merge the branch"), ("a2", "Fix  the\ndocstring")],
        ),
        summary("s2", "2026-11-28T10:00:00+00:00", opened=[("b1", "Add a test")], closed=["a1"]),
        summary("s3", "2026-11-29T10:00:00+00:00", closed=["zz"]),  # an id nobody opened
        # Another project's summary neither adds nor closes anything here.
        summary(
            "s4",
            "2026-11-29T11:00:00+00:00",
            opened=[("c1", "Elsewhere")],
            closed=["b1"],
            project=["project-other"],
        ),
        # Not a summary: a lesson row, and a row without metadata.
        {
            "id": "lesson",
            "externalMetadata": {
                "lesson_type": "pitfall",
                "opened_items": [{"id": "x", "text": "no"}],
            },
        },
        {"id": "plain", "externalMetadata": None},
    ]
    items = wl.open_items(rows, PROJECT)
    assert [(item["id"], item["text"], item["session_id"]) for item in items] == [
        ("b1", "Add a test", "s2"),  # newest first
        ("a2", "Fix the docstring", "s1"),
    ]


def test_session_start_gets_the_items_for_the_model_and_for_the_user(wl, monkeypatch):
    rows = [
        summary(
            "s1", "2026-11-27T10:00:00+00:00", opened=[("a1", "Merge add-restock-report into main")]
        ),
        summary(
            "s2",
            "2026-11-28T10:00:00+00:00",
            opened=[("b1", "Fix the stale docstring. " + "word " * 40)],
        ),
    ]
    monkeypatch.setattr(wl, "_rows", lambda dataset, deadline: rows)
    start = wl.at_start(wl.cwd, deadline())
    context = start["context"].splitlines()
    assert context[0] == "Open items from earlier sessions in this project (Cognee worklist), 2:"
    assert context[1].startswith("- Fix the stale docstring. word")
    assert context[1].endswith("(open since the session of 2026-11-28)")
    assert (
        context[2] == "- Merge add-restock-report into main (open since the session of 2026-11-27)"
    )
    assert context[3] == wl.HOW_IT_CLOSES
    message = start["message"].splitlines()
    assert message[0] == "Cognee: 2 open items from earlier sessions"
    assert message[1].endswith("…") and len(message[1]) == wl.MESSAGE_CHARS + 2
    assert message[2] == "- Merge add-restock-report into main"
    assert start["items"] == 2
    assert wl.logged == [("coding_worklist", {"open": 2, "listed": 2, "items": ["b1", "a1"]})]


def test_items_past_the_size_cap_are_counted_not_dropped_silently(wl, monkeypatch):
    opened = [(f"i{n}", f"Item {n} " + "x" * 300) for n in range(8)]
    monkeypatch.setattr(
        wl, "_rows", lambda *a: [summary("s1", "2026-11-27T10:00:00+00:00", opened=opened)]
    )
    start = wl.at_start(wl.cwd, deadline())
    context = start["context"].splitlines()
    assert context[0].endswith(", 8:")
    assert "… 3 more open items not listed" in context
    assert start["message"].splitlines()[-1] == "… 3 more"


def test_no_open_items_and_failures_say_nothing(wl, monkeypatch):
    monkeypatch.setattr(
        wl, "_rows", lambda *a: [summary("s1", "2026-11-27", opened=[("a", "A")], closed=["a"])]
    )
    assert wl.at_start(wl.cwd, deadline()) == {}
    monkeypatch.setattr(wl, "_rows", lambda *a: 1 / 0)
    assert wl.at_start(wl.cwd, deadline()) == {}
    assert wl.logged[-1][0] == "coding_worklist_failed"
