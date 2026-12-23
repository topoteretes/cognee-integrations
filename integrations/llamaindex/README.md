# Cognee Integration for LlamaIndex

Persistent [cognee](https://github.com/topoteretes/cognee) memory for LlamaIndex agents and
workflows (`FunctionAgent`, `ReActAgent`, `AgentWorkflow`).

It provides two pieces:

- `cognee_tools()` returns `remember` and `recall` as LlamaIndex `FunctionTool`s, so the agent
  decides when to store and when to look something up.
- `CogneeMemoryBlock` is a long-term block for `llama_index.core.memory.Memory`. Before each
  turn it recalls facts related to the latest user message into the agent's context; messages
  that `Memory` flushes out of its short-term queue are stored in cognee.

## Install

```bash
pip install cognee-integration-llamaindex
```

Set `LLM_API_KEY` in your environment or a `.env` file. cognee uses it to build the knowledge
graph; see the [cognee docs](https://docs.cognee.ai) for other providers.

## Tools

```python
from llama_index.core.agent.workflow import FunctionAgent
from llama_index.llms.openai import OpenAI

from cognee_integration_llamaindex import cognee_tools

agent = FunctionAgent(tools=cognee_tools(), llm=OpenAI(model="gpt-4.1-mini"))
await agent.run("Remember that Alice prefers async updates.")
await agent.run("How does Alice like to get updates?")
```

`cognee_tools(session_id=None, *, remember_kwargs=None, recall_kwargs=None)`:

- `session_id`: writes go to cognee's session cache instead of the permanent graph, and reads
  stay session-aware. Persist a session with `cognee.improve(session_ids=[session_id])`.
- `remember_kwargs` / `recall_kwargs`: extra arguments passed to every `cognee.remember` /
  `cognee.recall` call, e.g. `recall_kwargs={"datasets": ["notes"]}`.

## Memory block

```python
from llama_index.core.memory import Memory

from cognee_integration_llamaindex import CogneeMemoryBlock

memory = Memory.from_defaults(session_id="user-1", memory_blocks=[CogneeMemoryBlock()])
await agent.run("Who leads the Atlas project?", memory=memory)
```

`CogneeMemoryBlock` takes the same `session_id`, `remember_kwargs` and `recall_kwargs`
fields. Its `session_id` is a cognee session id; the `session_id` given to `Memory` is
LlamaIndex's own chat-history id and is not sent to cognee.

`Memory` only hands messages to long-term blocks when its short-term history exceeds
`token_limit`, so in short conversations nothing is written. To store facts explicitly, use the
`remember` tool or call `remember(...)` from this package.

## Example

`examples/example.py` runs one agent that stores facts and two fresh agents that answer from
cognee, one through the `recall` tool and one through `CogneeMemoryBlock`:

```bash
uv sync --dev
uv run python examples/example.py
```

## Tests

```bash
uv run pytest tests/ -v
```

The tests run offline: `cognee.remember` and `cognee.recall` are replaced, while LlamaIndex's
tools and `Memory` run unchanged.
