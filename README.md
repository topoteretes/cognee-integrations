<div align="center">
  <a href="https://www.cognee.ai">
    <img src="https://raw.githubusercontent.com/topoteretes/cognee-integrations/main/assets/cognee-logo.svg" alt="Cognee" width="260">
  </a>

  <br />

  Cognee Integrations - AI Memory for Your Agent Framework

  <p align="center">
  <a href="https://www.youtube.com/watch?v=8hmqS2Y5RVQ&t=13s">Demo</a>
  .
  <a href="https://docs.cognee.ai/">Docs</a>
  .
  <a href="https://cognee.ai">Learn More</a>
  ·
  <a href="https://discord.gg/NQPKmU5CCg">Join Discord</a>
  ·
  <a href="https://www.reddit.com/r/AIMemory/">Join r/AIMemory</a>
  .
  <a href="https://github.com/topoteretes/cognee">Core Repo</a>
  </p>

  [![GitHub forks](https://img.shields.io/github/forks/topoteretes/cognee-integrations.svg?style=social&label=Fork&maxAge=2592000)](https://GitHub.com/topoteretes/cognee-integrations/network/)
  [![GitHub stars](https://img.shields.io/github/stars/topoteretes/cognee-integrations.svg?style=social&label=Star&maxAge=2592000)](https://GitHub.com/topoteretes/cognee-integrations/stargazers/)
  [![Downloads](https://static.pepy.tech/badge/cognee)](https://pepy.tech/project/cognee)
  [![License](https://img.shields.io/github/license/topoteretes/cognee-integrations?colorA=00C586&colorB=000000)](https://github.com/topoteretes/cognee-integrations/blob/main/LICENSE)
  [![Contributors](https://img.shields.io/github/contributors/topoteretes/cognee-integrations?colorA=00C586&colorB=000000)](https://github.com/topoteretes/cognee-integrations/graphs/contributors)
  <a href="https://github.com/sponsors/topoteretes"><img src="https://img.shields.io/badge/Sponsor-❤️-ff69b4.svg" alt="Sponsor"></a>

</div>

# Cognee Integrations

Plugins and packages that give coding agents, agent frameworks and chat apps a memory
backed by [cognee](https://github.com/topoteretes/cognee). You install them from their
registries; you do not need to clone this repository.

- [Coding agents](#coding-agents): Claude Code, Codex, Cursor, OpenCode and others
- [Agent frameworks](#agent-frameworks): Strands, CrewAI, LangGraph, Google ADK, Claude Agent SDK and others
- [Workflow tools](#workflow-tools): n8n, Dify
- [Chat bots and apps](#chat-bots-and-apps): Slack, Telegram, web widget, VS Code
- [Contributing](#contributing)

## Coding agents

These plugins capture your prompts, tool calls and answers, and recall relevant memory
on each prompt. There is no code to write.

| Agent | Install | Docs |
|---|---|---|
| Claude Code | `/plugin marketplace add topoteretes/cognee-integrations` then `/plugin install cognee-memory@cognee` | [README](integrations/claude-code/README.md) |
| Codex | `codex plugin marketplace add topoteretes/cognee-integrations --ref main` then `codex plugin add cognee@cognee` | [README](integrations/codex/README.md) |
| Cursor | Cursor Marketplace, or `python3 integrations/cursor/scripts/install-cursor-hooks.py` from a checkout | [README](integrations/cursor/README.md) |
| OpenCode | `npx @cognee/cognee-opencode setup` | [README](integrations/opencode/README.md) |
| OpenClaw | `openclaw plugins install @cognee/cognee-openclaw` | [README](integrations/openclaw/README.md) |
| Hermes Agent | `pip install cognee-integration-hermes-agent` then `cognee-hermes-install` | [README](integrations/hermes-agent/README.md) |
| Antigravity | `agy plugin install integrations/antigravity` from a checkout | [README](integrations/antigravity/README.md) |
| Vellum Assistant | `vellum exec my-assistant -- assistant plugins install cognee` | [README](integrations/vellum-assistant/README.md) |
| Grok Bot | see the README | [README](integrations/grok-bot/README.md) |
| Aider | see the README | [README](integrations/aider/README.md) |
| VS Code | see the README | [README](integrations/vscode/README.md) |
| [Pi coding agent](https://github.com/kerryhatcher/pi-cognee) (community) | `pi install npm:@kerryhatcher/pi-cognee` | [repo](https://github.com/kerryhatcher/pi-cognee) |

### Claude Code

1. Install the plugin. Run these in the Claude Code chat:

   ```
   /plugin marketplace add topoteretes/cognee-integrations
   /plugin install cognee-memory@cognee
   ```

2. Set your LLM key. The plugin starts a local Cognee server on `http://localhost:8011`,
   and Cognee uses an LLM to extract knowledge:

   ```bash
   mkdir -p ~/.cognee
   cat >> ~/.cognee/.env <<'EOF'
   LLM_API_KEY="sk-..."
   EOF
   chmod 600 ~/.cognee/.env
   ```

3. Start Claude Code. You should see **"Cognee · connected"**. Memory is captured and
   recalled without further steps. You can also call the skills yourself:

   ```
   /cognee-memory:cognee-remember   # store something now
   /cognee-memory:cognee-search     # query memory
   /cognee-memory:cognee-sync       # write the session into the graph
   ```

### Codex

1. Turn on hooks and install the plugin:

   ```bash
   codex features enable hooks
   codex plugin marketplace add topoteretes/cognee-integrations --ref main
   codex plugin add cognee@cognee
   ```

2. Set `LLM_API_KEY` in `~/.cognee/.env` as in step 2 above. Claude Code, Codex and
   OpenClaw read the same file.

### Cognee Cloud or a remote server

To use Cognee Cloud or your own server instead of the local one, put these in
`~/.cognee/.env`:

```bash
COGNEE_BASE_URL="https://your-instance.cognee.ai"
COGNEE_API_KEY="ck_..."
```

The file can hold the local and the cloud settings together. Cloud is used when both are
set; `export COGNEE_BACKEND=local` (or `=cloud`) picks one for a single terminal. See
[Which mode wins, and how to switch](integrations/claude-code/README.md#which-mode-wins-and-how-to-switch).

### Requirements

- The hooks need Python 3.9 or newer as `python3` on PATH.
- The local server needs Python 3.10 to 3.14 somewhere on the machine. The plugin builds
  its own virtualenv from it and installs the pinned `cognee` release. It never downloads
  an interpreter.

More in [`integrations/CONFIGURATION.md`](integrations/CONFIGURATION.md#python-version-requirements).

## Agent frameworks

| Framework | Install | Tools |
|---|---|---|
| Strands | `pip install cognee-integration-strands` | `cognee_tools()`: `remember`, `recall` |
| Claude Agent SDK | `pip install cognee-integration-claude` | `cognee_tools()`: `remember`, `recall` |
| CrewAI | `pip install cognee-integration-crewai` | `add_tool`, `search_tool` |
| Google ADK | `pip install cognee-integration-google-adk` | `add_tool`, `search_tool` |
| LangGraph | `pip install cognee-integration-langgraph` | `get_sessionized_cognee_tools(user_id)` |
| Mastra | `npm install @cognee/cognee-mastra @mastra/core` | see the [README](integrations/mastra/README.md) |
| Band | see the [README](integrations/band/README.md) | see the README |

Each needs `LLM_API_KEY` in the environment and Python 3.10 or newer (3.13 or newer for
the Claude Agent SDK).

With `cognee_tools()` the agent stores and recalls by itself. Writes go to the permanent
graph; pass `session_id=...` to use the session cache instead:

```python
from cognee_integration_strands import cognee_tools
from strands import Agent
from strands.models.openai import OpenAIModel

agent = Agent(model=OpenAIModel(...), tools=cognee_tools())
agent("Remember that we signed a contract with Meditech Solutions for £1.2M.")
print(agent("What is the value of the Meditech Solutions contract?"))
```

With `add_tool` and `search_tool` you ingest your documents first:

```python
import cognee
from cognee_integration_crewai import add_tool, search_tool
from crewai import Agent

await cognee.add("Meditech Solutions — healthcare industry, contract worth £1.2M.")
await cognee.cognify()  # build the knowledge graph

agent = Agent(role="Analyst", goal="…", backstory="…", tools=[add_tool, search_tool])
print(agent.kickoff("Which contracts are in the healthcare industry?"))
```

Each integration's README under `integrations/<name>/` has a runnable example and the
full tool reference.

## Workflow tools

| Tool | Package | Install |
|---|---|---|
| n8n | `n8n-nodes-cognee` | n8n community nodes |
| Dify (Cloud) | `cognee` | Dify marketplace |
| Dify (self-hosted) | `cognee-sdk` | Dify marketplace |

## Chat bots and apps

These talk to a running cognee server (`COGNEE_BASE_URL`) over HTTP.

| Integration | Package | What it does |
|---|---|---|
| Slack | `cognee-integration-slack` | memory per channel; `@cognee` and `/recall` answer with citations |
| Telegram | `cognee-integration-telegram` | memory per chat; `/ask` answers with links to the messages |
| Web chat widget | `cognee-integration-web-widget` | a chat widget you embed with one script tag |
| Second brain | `cognee-integration-second-brain` | one personal memory across Telegram and web |
| Chat-memory core | `cognee-integration-chat-memory` | the `ChatMemoryAdapter` the bots above are built on |
| Obsidian | see the [README](integrations/obsidian/README.md) | exports a vault into Cognee |

## How memory works

- **Permanent knowledge graph**: memory that stays across sessions.
- **Session cache**: per-session memory with no graph extraction up front. It is written
  into the permanent graph on sync (`/cognee-memory:cognee-sync`, or
  `cognee.improve(session_ids=[...])` in the framework packages).

## Contributing

Each integration lives in `integrations/<name>/` and is published by itself.
[`integrations/inventory.yml`](integrations/inventory.yml) lists every integration with
its owner, package name, version and compatible cognee range. Add an entry when you add
an integration. CI finds new integrations by language (`pyproject.toml` or
`package.json`), so no workflow needs editing.

```bash
# Python
cd integrations/<name>
uv sync --dev
uv run pytest tests/ -v
uv run ruff check .

# TypeScript
cd integrations/<name>
npm install
npx tsc --noEmit
```

**Version pins.** A Python integration must pin `cognee` to a bounded range, for example
`cognee>=0.5.1,<0.6.0`; `scripts/check_version_pins.py` checks this in CI. An integration
that talks to Cognee over HTTP states the server versions it works with instead.

**Publishing.** Push a tag named `<name>-v<version>`, for example
`git tag openclaw-v2026.2.4 && git push --tags`. The `publish.yml` workflow runs the
tests and publishes to npm or PyPI.
