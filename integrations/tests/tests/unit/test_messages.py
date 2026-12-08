"""One voice for every line the plugin shows the user (SDK-2022): ``_messages``."""

from __future__ import annotations

import pytest
from utils.suites import CLAUDE, CODEX


@pytest.fixture
def messages(suite, isolated_modules):
    if not suite.has_message_module:
        pytest.skip(f"{suite.name}: the message module ships for Claude Code and Codex")
    return isolated_modules(suite, "_messages")


def test_a_line_joins_its_parts_after_the_prefix_and_ends_with_the_reason(messages):
    sep = messages.SEPARATOR
    assert messages.line("indexed proj", "1240 files", reason="first session") == (
        f"Cognee{sep}indexed proj{sep}1240 files (first session)"
    )
    assert messages.line("skipped a repeated read", "", reason="") == (
        f"Cognee{sep}skipped a repeated read"
    )
    assert messages.line("read\n  queue.py") == f"Cognee{sep}read queue.py"


def test_problems_and_headers_use_the_same_voice(messages):
    sep = messages.SEPARATOR
    assert messages.problem("the server rejected the key", "check ~/.cognee/.env") == (
        f"Cognee{sep}the server rejected the key (check ~/.cognee/.env)"
    )
    assert messages.header("rules for db.py") == f"## Cognee{sep}rules for db.py"


def test_a_quote_stays_on_one_line_and_is_cut_at_the_width(messages):
    assert messages.quote("Run the tests\nwith ENV=test") == '"Run the tests with ENV=test"'
    long = messages.quote("x" * 200)
    assert len(long) == messages.WIDTH + 2 and long.endswith('…"')


def test_the_codex_copy_differs_only_in_separator_and_width():
    def body(suite):
        lines = (suite.scripts_dir / "_messages.py").read_text(encoding="utf-8").splitlines()
        return [line for line in lines if not line.startswith(("SEPARATOR = ", "WIDTH = "))]

    assert body(CODEX) == body(CLAUDE), "_messages.py copies have drifted apart"
