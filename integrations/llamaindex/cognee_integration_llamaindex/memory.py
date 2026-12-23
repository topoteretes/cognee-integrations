from typing import Any, List, Optional

import cognee
from llama_index.core.base.llms.types import ChatMessage, MessageRole
from llama_index.core.memory import BaseMemoryBlock

from .tools import remember, render_results, with_session


class CogneeMemoryBlock(BaseMemoryBlock[str]):
    """Long-term memory block for ``llama_index.core.memory.Memory`` backed by cognee.

    On every read, the latest user message is used as a ``cognee.recall`` query
    and the results are inserted into the agent's context. Messages that
    ``Memory`` flushes out of its short-term queue (once ``token_limit`` is
    exceeded) are stored with ``cognee.remember``.

    ``session_id`` is a cognee session id, unrelated to the ``Memory``
    session id that LlamaIndex passes to blocks.
    """

    name: str = "cognee_memory"
    description: Optional[str] = "Relevant facts recalled from cognee long-term memory."
    session_id: Optional[str] = None
    remember_kwargs: dict = {}
    recall_kwargs: dict = {}

    async def _aget(self, messages: Optional[List[ChatMessage]] = None, **block_kwargs: Any) -> str:
        # block_kwargs carries LlamaIndex's own Memory session id; it is not a cognee argument.
        user_texts = [m.content for m in messages or [] if m.role == MessageRole.USER and m.content]
        if not user_texts:
            return ""
        results = await cognee.recall(
            user_texts[-1], **with_session(self.session_id, self.recall_kwargs)
        )
        return "\n".join(render_results(results))

    async def _aput(self, messages: List[ChatMessage]) -> None:
        transcript = "\n".join(f"{m.role.value}: {m.content}" for m in messages if m.content)
        if transcript:
            await remember(transcript, **with_session(self.session_id, self.remember_kwargs))
