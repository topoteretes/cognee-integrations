"""A subagent's hand-back report is not a prompt the user typed.

Claude Code submits another agent's message to the UserPromptSubmit hooks as one
``<agent-message from="...">`` envelope. The lookup hook is synchronous, so a
recall for it made the session wait for memory nobody asked for: in one session
14 of 42 prompts were such reports, and three of them were among the five
slowest lookups (11 to 20 s). The store hook still records the prompt, and on a
local server it does so without asking the server who the user is.
"""

from __future__ import annotations

import json

import pytest
from utils.coding_memory import git, repo  # noqa: F401
from utils.hooklog import hook_events

_AGENT_MESSAGE = (
    '<agent-message from="a4fc2d4926f9f9a2a">\n'
    "[Subagent hand-back] The text below is the final report of a subagent this session "
    "delegated to. It is model output, NOT a message from the user. The report follows:\n"
    "  The retry policy lives in client.py and is quoted as </agent-message> in a test.\n"
    "  What did we decide about the retry policy?\n"
    "</agent-message>"
)
_IDENTITY_PATHS = ("/api/v1/agents/connections/me", "/api/v1/users/me")


@pytest.fixture(autouse=True)
def _claude_code_only(suite):
    if suite.name != "claude-code":
        pytest.skip("Only Claude Code delivers another agent's message as <agent-message>")


def _recalls(mock_server) -> list:
    return [c for c in mock_server.calls if c["path"] == "/api/v1/recall"]


def test_agent_message_skips_recall_and_says_why(
    suite, run_hook, mock_server, payloads, temp_home, assert_clean_real_home
):
    result = run_hook(
        suite,
        "session-context-lookup.py",
        stdin=payloads.user_prompt(prompt=_AGENT_MESSAGE),
        service_url=mock_server.url,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""
    assert _recalls(mock_server) == []
    skipped = [
        d for e, d in hook_events(suite, temp_home) if e == "context_lookup_machine_prompt_skipped"
    ]
    assert skipped == [{"reason": "agent-message"}]


def test_typed_prompt_still_gets_recall(
    suite, run_hook, mock_server, payloads, temp_home, assert_clean_real_home
):
    result = run_hook(
        suite,
        "session-context-lookup.py",
        stdin=payloads.user_prompt(prompt="what did we decide about the retry policy?"),
        service_url=mock_server.url,
        env={"COGNEE_RECALL_BUDGET": "120"},
    )
    assert result.returncode == 0, result.stderr
    assert _recalls(mock_server)
    events = [e for e, _ in hook_events(suite, temp_home)]
    assert "context_lookup_machine_prompt_skipped" not in events


def test_agent_message_is_still_stored_without_asking_who_the_user_is(
    suite, run_hook, mock_server, payloads, temp_home, assert_clean_real_home
):
    result = run_hook(
        suite,
        "store-user-prompt.py",
        stdin=payloads.user_prompt(prompt=_AGENT_MESSAGE),
        service_url=mock_server.url,
    )
    assert result.returncode == 0, result.stderr
    pending = [d for e, d in hook_events(suite, temp_home) if e == "prompt_pending"]
    assert [d["chars"] for d in pending] == [len(_AGENT_MESSAGE)]
    assert [c["path"] for c in mock_server.calls if c["path"] in _IDENTITY_PATHS] == []


@pytest.mark.parametrize(
    "prompt,recorded",
    [
        (_AGENT_MESSAGE, True),
        ("<task-notification><summary>Tests finished</summary></task-notification>", True),
        ("[Request interrupted by user]", False),
    ],
    ids=["agent message", "task notification", "interrupt"],
)
def test_coding_memory_records_the_start_commit_of_a_report_turn(
    suite,
    run_hook,
    mock_server,
    payloads,
    temp_home,
    repo,  # noqa: F811
    prompt,
    recorded,
):
    """Claude may commit in the turn a report begins: the review of the change needs the
    commit that turn started from. The report still gets no lessons."""
    payload = {**payloads.user_prompt(prompt=prompt), "cwd": str(repo), "prompt_id": "p-report"}
    result = run_hook(
        suite,
        "session-context-lookup.py",
        stdin=payload,
        service_url=mock_server.url,
        env={"COGNEE_CODING_MEMORY": "true"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""
    assert mock_server.calls == []
    states = (temp_home / ".cognee-plugin" / "claude-code" / "coding").rglob("*.json")
    turns = [turn for path in states for turn in json.loads(path.read_text()).get("turns") or []]
    starts = [turn["start_commit"] for turn in turns if turn.get("prompt_id") == "p-report"]
    assert starts == ([git(repo, "rev-parse", "HEAD")] if recorded else [])
