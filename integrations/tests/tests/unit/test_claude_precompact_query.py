"""The pre-compact memory query comes from the user's turns, not tool traces (#810).

The traces were appended after the turns and only the last three rows were read,
so after three tool calls every query was "bash bash succeeded ..." and the
anchor was made of unrelated memories.
"""

from __future__ import annotations

import asyncio

import pytest

_BASH = {"origin_function": "Bash", "status": "success", "session_feedback": "Bash succeeded."}


@pytest.fixture
def run(suite, hook_module, monkeypatch, capsys):
    """Run the hook on a session and return (recall queries, printed anchor)."""
    if suite.name != "claude-code":
        pytest.skip("only the claude-code pre-compact hook recalls from the graph")
    module = hook_module(suite, "pre-compact.py")
    monkeypatch.setattr(module, "_load_resolved_fields", lambda: ("claude_sid", "ds"))
    monkeypatch.setattr(
        module, "resolve_runtime_mode", lambda: {"base_url": "http://localhost:8011"}
    )
    monkeypatch.setattr(module, "cloud_enabled", lambda *a, **kw: False)
    monkeypatch.setattr(module, "server_usable", lambda *a, **kw: True)

    def _run(qas, traces):
        queries = []

        def recall(query, **kwargs):
            queries.append(query)
            return [{"text": "recalled memory"}]

        monkeypatch.setattr(module, "recall_via_http", recall)
        monkeypatch.setattr(
            module,
            "get_session_detail_via_http",
            lambda session_id, **kw: {"qas": qas, "traces": traces},
        )
        asyncio.run(module._run())
        return queries, capsys.readouterr().out

    return _run


def test_tool_calls_do_not_replace_the_question(run):
    turns = [{"question": "Fix the invoice rounding", "answer": "Done"}]
    queries, anchor = run(turns, [_BASH] * 4)
    assert queries == ["fix the invoice rounding"]
    assert "recalled memory" in anchor


def test_the_newest_question_comes_first(run):
    turns = [{"question": "Rename the parser"}, {"question": "Fix invoice rounding"}]
    queries, _ = run(turns, [_BASH])
    assert queries == ["fix invoice rounding rename the parser"]


def test_a_host_notification_is_not_a_question(run):
    turns = [
        {"question": "Fix invoice rounding"},
        {"question": "<task-notification>agent finished</task-notification>"},
    ]
    queries, _ = run(turns, [_BASH] * 3)
    assert queries == ["fix invoice rounding"]


def test_answers_stand_in_when_no_turn_has_a_question(run):
    queries, _ = run([{"question": "", "answer": "Invoices now round half up"}], [_BASH] * 3)
    assert queries == ["invoices now round half"]


def test_a_session_with_only_traces_prints_them_without_a_recall(run):
    queries, anchor = run([], [_BASH] * 3)
    assert queries == []
    assert "Bash succeeded." in anchor
