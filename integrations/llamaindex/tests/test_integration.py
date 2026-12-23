"""Offline tests: cognee.remember/recall are replaced, LlamaIndex runs for real."""

import cognee_integration_llamaindex as integration
import pytest
from cognee.modules.recall.types.RecallResponse import (
    ResponseAgentTraceEntry,
    ResponseGraphEntry,
    ResponseQAEntry,
    ResponseSessionContextEntry,
)
from cognee_integration_llamaindex import CogneeMemoryBlock, cognee_tools, render_results
from llama_index.core.base.llms.types import ChatMessage
from llama_index.core.memory import Memory
from llama_index.core.tools import FunctionTool


class FakeCognee:
    """Records remember/recall calls and answers recall with fixed results."""

    def __init__(self, recall_results=None):
        self.remembered = []
        self.recalled = []
        self.recall_results = recall_results or []

    async def remember(self, data, **kwargs):
        self.remembered.append((data, kwargs))

    async def recall(self, query_text, **kwargs):
        self.recalled.append((query_text, kwargs))
        return self.recall_results


def graph_entry(text):
    return ResponseGraphEntry(
        source="graph", kind="graph_completion", search_type="GRAPH_COMPLETION", text=text
    )


@pytest.fixture
def fake_cognee(monkeypatch):
    fake = FakeCognee(recall_results=[graph_entry("Alice prefers async updates.")])
    monkeypatch.setattr(integration.tools.cognee, "remember", fake.remember)
    monkeypatch.setattr(integration.tools.cognee, "recall", fake.recall)
    return fake


def test_render_results_reads_each_source():
    results = [
        graph_entry("graph hit"),
        ResponseQAEntry(source="session", time="t", question="q", context="c", answer="ans"),
        ResponseSessionContextEntry(source="session_context", content="ctx", context_profile="qa"),
        ResponseAgentTraceEntry(
            source="trace", trace_id="1", origin_function="f", status="ok", memory_context="trace"
        ),
    ]
    assert render_results(results) == ["graph hit", "ans", "ctx", "trace"]
    assert render_results(None) == []
    assert render_results([]) == []


def test_cognee_tools_are_named_function_tools():
    remember_tool, recall_tool = cognee_tools()

    assert isinstance(remember_tool, FunctionTool)
    assert remember_tool.metadata.name == "remember"
    assert recall_tool.metadata.name == "recall"
    assert list(remember_tool.metadata.get_parameters_dict()["properties"]) == ["data"]
    assert list(recall_tool.metadata.get_parameters_dict()["properties"]) == ["query_text"]


async def test_tools_forward_session_and_kwargs(fake_cognee):
    remember_tool, recall_tool = cognee_tools(
        "session-1",
        remember_kwargs={"dataset_name": "notes"},
        recall_kwargs={"datasets": ["notes"]},
    )

    stored = await remember_tool.acall(data="Alice prefers async updates.")
    answer = await recall_tool.acall(query_text="How does Alice like updates?")

    assert stored.content == "Stored in cognee memory."
    assert fake_cognee.remembered == [
        ("Alice prefers async updates.", {"session_id": "session-1", "dataset_name": "notes"})
    ]
    assert fake_cognee.recalled == [
        ("How does Alice like updates?", {"session_id": "session-1", "datasets": ["notes"]})
    ]
    assert answer.content == "Alice prefers async updates."


async def test_tools_without_session_send_no_session_id(fake_cognee):
    remember_tool, _ = cognee_tools()

    await remember_tool.acall(data="fact")

    assert fake_cognee.remembered == [("fact", {})]


async def test_recall_tool_reports_empty_memory(fake_cognee):
    fake_cognee.recall_results = []
    _, recall_tool = cognee_tools()

    answer = await recall_tool.acall(query_text="anything")

    assert answer.content == "Nothing relevant found in memory."


async def test_memory_block_recalls_with_latest_user_message(fake_cognee):
    block = CogneeMemoryBlock(session_id="s-1", recall_kwargs={"top_k": 3})
    messages = [
        ChatMessage(role="user", content="first question"),
        ChatMessage(role="assistant", content="an answer"),
        ChatMessage(role="user", content="How does Alice like updates?"),
    ]

    # LlamaIndex passes its own Memory session id; it must not reach cognee.
    content = await block.aget(messages, session_id="llama-session")

    assert content == "Alice prefers async updates."
    assert fake_cognee.recalled == [
        ("How does Alice like updates?", {"session_id": "s-1", "top_k": 3})
    ]


async def test_memory_block_skips_recall_without_user_message(fake_cognee):
    block = CogneeMemoryBlock()

    assert await block.aget([ChatMessage(role="assistant", content="hello")]) == ""
    assert await block.aget(None) == ""
    assert fake_cognee.recalled == []


async def test_memory_block_stores_flushed_messages_as_transcript(fake_cognee):
    block = CogneeMemoryBlock(remember_kwargs={"dataset_name": "chats"})

    await block.aput(
        [
            ChatMessage(role="user", content="I prefer async updates."),
            ChatMessage(role="assistant", content=None),
            ChatMessage(role="assistant", content="Noted."),
        ]
    )
    await block.aput([ChatMessage(role="assistant", content=None)])

    assert fake_cognee.remembered == [
        ("user: I prefer async updates.\nassistant: Noted.", {"dataset_name": "chats"})
    ]


async def test_memory_block_inside_llamaindex_memory(fake_cognee):
    memory = Memory.from_defaults(
        session_id="llama-session",
        token_limit=40,
        chat_history_token_ratio=0.5,
        token_flush_size=10,
        memory_blocks=[CogneeMemoryBlock()],
    )
    long_turns = [
        ChatMessage(role="user", content="My name is Alice and I prefer async updates. " * 3),
        ChatMessage(role="assistant", content="Got it, async updates for Alice. " * 3),
        ChatMessage(role="user", content="How does Alice like updates?"),
    ]

    await memory.aput_messages(long_turns)
    history = await memory.aget()

    # Older turns overflowed the short-term queue and were handed to cognee.
    assert fake_cognee.remembered
    assert "My name is Alice" in fake_cognee.remembered[0][0]
    # The recalled fact is inserted into the context LlamaIndex builds.
    assert "Alice prefers async updates." in "\n".join(str(m.content) for m in history)
