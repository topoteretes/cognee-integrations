import asyncio
from typing import Any, List, Optional

import cognee
from llama_index.core.tools import FunctionTool

# cognee isn't safe to initialise concurrently, so serialise writes.
_write_lock = asyncio.Lock()


def _render(item: Any) -> Optional[str]:
    # cognee.recall returns a union keyed on `source`. Most entries carry `text`;
    # session entries carry an answer/question, session context carries
    # `content`, and agent traces carry `memory_context`.
    if item is None:
        return None
    if getattr(item, "source", None) is None:
        return str(item)
    if getattr(item, "text", None):
        return item.text
    if item.source == "session":
        return item.answer or item.question or None
    if item.source == "session_context":
        return item.content
    if item.source == "trace":
        return item.memory_context
    return str(item)


def render_results(results: Any) -> List[str]:
    """Flatten a ``cognee.recall`` result list into plain strings."""
    return [text for item in (results or []) if (text := _render(item))]


def with_session(session_id: Optional[str], kwargs: Optional[dict]) -> dict:
    """Merge ``session_id`` (when set) into extra cognee kwargs; explicit kwargs win."""
    base = {"session_id": session_id} if session_id is not None else {}
    return {**base, **(kwargs or {})}


async def remember(data: Any, **kwargs: Any) -> Any:
    """Passthrough to ``cognee.remember`` with writes serialised (kwargs forwarded as-is)."""
    async with _write_lock:
        return await cognee.remember(data, **kwargs)


def cognee_tools(
    session_id: Optional[str] = None,
    *,
    remember_kwargs: Optional[dict] = None,
    recall_kwargs: Optional[dict] = None,
) -> List[FunctionTool]:
    """Build the ``remember`` and ``recall`` LlamaIndex tools.

    Pass the result to an agent, e.g. ``FunctionAgent(tools=cognee_tools(), llm=...)``.
    With ``session_id``, writes go to cognee's session cache (reads stay
    session-aware) until ``cognee.improve(session_ids=[session_id])`` persists
    them to the permanent graph; without it, writes go straight to the graph.
    ``remember_kwargs`` / ``recall_kwargs`` bind extra cognee parameters to every
    call (e.g. ``recall_kwargs={"datasets": ["notes"]}``).
    """
    rem_kwargs = with_session(session_id, remember_kwargs)
    rec_kwargs = with_session(session_id, recall_kwargs)

    async def remember_tool(data: str) -> str:
        """Store information in memory for later retrieval.

        Use whenever the user gives you information to remember, store, or save.

        Args:
            data: The text or information to store.
        """
        await remember(data, **rem_kwargs)
        return "Stored in cognee memory."

    async def recall_tool(query_text: str) -> str:
        """Search and retrieve previously stored information from memory.

        Use to answer questions about anything previously stored.

        Args:
            query_text: A natural-language search query.
        """
        texts = render_results(await cognee.recall(query_text, **rec_kwargs))
        return "\n".join(texts) if texts else "Nothing relevant found in memory."

    return [
        FunctionTool.from_defaults(async_fn=remember_tool, name="remember"),
        FunctionTool.from_defaults(async_fn=recall_tool, name="recall"),
    ]
