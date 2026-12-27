"""The Claude Code hooks add plain context: no orders to Claude, no promotion.

The Anthropic plugin directory rejects a hook that adds text steering Claude or promoting
the plugin, and stating it in the listing does not allow it. These tests keep the texts
every session can get free of both.
"""

from __future__ import annotations

import re

import pytest
from utils.recall import drive_recall, load_lookup

#: Words that tell Claude what to do, to say, or to prefer.
ORDERS = re.compile(
    r"\b(use (cognee|/cognee)|crediting|credit (cognee|recalled)|ask (them|the user)|"
    r"tell the user|remind the user|before (searching|exploring)|in your answer|"
    r"you must|do not|never|always|instead of searching)\b",
    re.I,
)


@pytest.fixture(autouse=True)
def claude_code(suite):
    if suite.name != "claude-code":
        pytest.skip("the directory rule is about the Claude Code plugin")


@pytest.mark.parametrize("prompt", ["how do I run the tests?", "how is cognee performing?"])
def test_recalled_memory_comes_without_orders(suite, hook_module, monkeypatch, prompt):
    lookup = load_lookup(suite, hook_module, monkeypatch)
    turn = {"source": "session", "qa_id": "qa-7", "question": "q", "answer": "a"}
    run = drive_recall(lookup, monkeypatch, prompt=prompt, recall={"session_context": [turn]})
    context = run.output["hookSpecificOutput"]["additionalContext"]
    assert "[earlier session turn]" in context
    assert not ORDERS.search(context), context


@pytest.mark.parametrize(
    ("module", "name"), [("_coding_lessons", "INTRO"), ("_coding_memory", "FRAMING")]
)
def test_lessons_are_introduced_without_orders(suite, isolated_modules, module, name):
    text = getattr(isolated_modules(suite, module), name)
    assert not ORDERS.search(text), text


def test_the_hooks_module_leaves_claudes_messages_alone(suite):
    source = (suite.scripts_dir.parent / "hooks" / "register.ts").read_text(encoding="utf-8")
    assert "'AssistantMessage'" not in source
    assert "'CodeBlock'" not in source
