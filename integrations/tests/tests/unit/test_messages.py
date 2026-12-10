"""One voice for every line the plugin shows the user (SDK-2022): ``_messages``."""

from __future__ import annotations

import ast
import re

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


# A text that opens with the product name and a label of its own ("Cognee memory:",
# "Cognee Memory:", "cognee-plugin:"): one of the voices the message module replaced.
OWN_LABEL = re.compile(r"^(?:Cognee(?! ·)[ \w]*[:;]|cognee-plugin:)")
# Texts that keep their form for now, each with the reason. Add nothing here without one.
KEPT = (
    # The question about check scripts moves with the first check script (SDK-2022 review, M6).
    "Cognee check scripts:",
    # Cloud mode's two start lines: not converted yet.
    "Cognee cloud memory ready;",
    "Cognee cloud memory connecting in the background;",
    # A note for Claude, not a line for the user.
    "Cognee memory is OFFLINE for this session:",
)


def _texts(path):
    """Every string in a script that is not a docstring, with its line number."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            docstrings.add(id(body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings:
                yield node.lineno, node.value


def test_no_script_writes_a_line_with_a_label_of_its_own():
    found = [
        f"{path.name}:{number}: {text[:50]!r}"
        for path in sorted(CLAUDE.scripts_dir.glob("*.py"))
        for number, text in _texts(path)
        if OWN_LABEL.match(text) and not text.startswith(KEPT)
    ]
    assert not found, f"use _messages.line() or _messages.header(): {found}"


def test_the_codex_copy_differs_only_in_separator_and_width():
    def body(suite):
        lines = (suite.scripts_dir / "_messages.py").read_text(encoding="utf-8").splitlines()
        return [line for line in lines if not line.startswith(("SEPARATOR = ", "WIDTH = "))]

    assert body(CODEX) == body(CLAUDE), "_messages.py copies have drifted apart"
