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

[Coding agents](#coding-agents) · [Agent frameworks](#agent-frameworks) · [Workflow tools](#workflow-tools) · [Chat bots and apps](#chat-bots-and-apps) · [Contributing](#contributing)

## Coding agents

These plugins capture your prompts, tool calls and answers, and recall relevant memory
on each prompt. There is no code to write.

| Agent | Install |
|---|---|
| [Claude Code](integrations/claude-code/README.md) | [steps below](#claude-code) |
| [Codex](integrations/codex/README.md) | [steps below](#codex) |
| [Cursor](integrations/cursor/README.md) | Cursor Marketplace, or `python3 integrations/cursor/scripts/install-cursor-hooks.py` from a checkout |
| [OpenCode](integrations/opencode/README.md) | `npx @cognee/cognee-opencode setup` |
| [OpenClaw](integrations/openclaw/README.md) | `openclaw plugins install @cognee/cognee-openclaw` |
| [Hermes Agent](integrations/hermes-agent/README.md) | `pip install cognee-integration-hermes-agent` then `cognee-hermes-install` |
| [Antigravity](integrations/antigravity/README.md) | `agy plugin install integrations/antigravity` from a checkout |
| [Vellum Assistant](integrations/vellum-assistant/README.md) | `vellum exec my-assistant -- assistant plugins install cognee` |
| [Pi coding agent](https://github.com/kerryhatcher/pi-cognee) (community) | `pi install npm:@kerryhatcher/pi-cognee` |

Also: [Grok Bot](integrations/grok-bot/README.md), [Aider](integrations/aider/README.md) and
[VS Code](integrations/vscode/README.md).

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

2. Set `LLM_API_KEY` in `~/.cognee/.env`, the file Claude Code uses (step 2 above).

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

Python packages on PyPI, named `cognee-integration-<framework>`:
[Strands](integrations/strands/README.md), [CrewAI](integrations/crewai/README.md),
[LangGraph](integrations/langgraph/README.md), [Google ADK](integrations/google-adk/README.md)
and the [Claude Agent SDK](integrations/claude-agent-sdk/README.md) (`cognee-integration-claude`).
They need `LLM_API_KEY` in the environment. For TypeScript there is
[Mastra](integrations/mastra/README.md), and for Band agents [Band](integrations/band/README.md).

Strands and the Claude Agent SDK give the agent `remember` and `recall` tools:

```python
from cognee_integration_strands import cognee_tools
from strands import Agent
from strands.models.openai import OpenAIModel

agent = Agent(model=OpenAIModel(...), tools=cognee_tools())
agent("Remember that we signed a contract with Meditech Solutions for £1.2M.")
print(agent("What is the value of the Meditech Solutions contract?"))
```

CrewAI, Google ADK and LangGraph give it `add_tool` and `search_tool`, and you ingest your documents first:

```python
import cognee
from cognee_integration_crewai import add_tool, search_tool
from crewai import Agent

await cognee.add("Meditech Solutions — healthcare industry, contract worth £1.2M.")
await cognee.cognify()  # build the knowledge graph

agent = Agent(role="Analyst", goal="…", backstory="…", tools=[add_tool, search_tool])
print(agent.kickoff("Which contracts are in the healthcare industry?"))
```

LangGraph builds its tools per user: `get_sessionized_cognee_tools("user-1")`.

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
| [Obsidian](integrations/obsidian/README.md) | script | exports a vault into Cognee |

## How memory works

- **Permanent knowledge graph**: memory that stays across sessions.
- **Session cache**: per-session memory with no graph extraction up front
  (`cognee_tools(session_id=...)` in the framework packages). It is written into the
  permanent graph on sync: `/cognee-memory:cognee-sync`, or `cognee.improve(session_ids=[...])`.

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
