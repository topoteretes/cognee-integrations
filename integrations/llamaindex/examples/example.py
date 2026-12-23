"""Two LlamaIndex agents sharing cognee memory.

The first agent stores facts with the ``remember`` tool. A second, fresh agent
answers from cognee: once through the ``recall`` tool, once through
``CogneeMemoryBlock``, which puts recalled facts into its context.

Run: ``uv run python examples/example.py`` with LLM_API_KEY set in .env.
"""

import asyncio
import os

import cognee
from cognee_integration_llamaindex import CogneeMemoryBlock, cognee_tools
from llama_index.core.agent.workflow import FunctionAgent
from llama_index.core.memory import Memory
from llama_index.llms.openai import OpenAI


async def main():
    await cognee.forget(everything=True)
    llm = OpenAI(model="gpt-4.1-mini", api_key=os.environ["LLM_API_KEY"])

    writer = FunctionAgent(tools=cognee_tools(), llm=llm)
    await writer.run(
        "Remember: Alice leads the Atlas project and prefers async updates over meetings."
    )

    reader = FunctionAgent(tools=cognee_tools(), llm=llm)
    print("recall tool:", await reader.run("How does the Atlas lead like to get updates?"))

    memory = Memory.from_defaults(session_id="atlas", memory_blocks=[CogneeMemoryBlock()])
    assistant = FunctionAgent(tools=[], llm=llm)
    print("memory block:", await assistant.run("Who leads the Atlas project?", memory=memory))


if __name__ == "__main__":
    asyncio.run(main())
