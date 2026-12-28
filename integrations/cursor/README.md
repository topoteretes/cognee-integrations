<div align="center">
  <a href="https://www.cognee.ai">
    <img src="https://raw.githubusercontent.com/topoteretes/cognee-integrations/main/assets/cognee-logo.svg" alt="Cognee" width="260">
  </a>
  <p><strong>Cognee memory for Cursor</strong> — persistent knowledge-graph memory with automatic capture of prompts, tool traces and answers, and relevant recall on every prompt.</p>
  <p>
    <a href="https://docs.cognee.ai">Docs</a> ·
    <a href="https://discord.gg/NQPKmU5CCg">Discord</a> ·
    <a href="https://github.com/topoteretes/cognee">Cognee core</a>
  </p>
</div>

# Cognee Cursor Plugin

Adds persistent Cognee memory to [Cursor](https://cursor.com) — the IDE agent, Cmd+K and the `cursor-agent` CLI — through [Cursor hooks](https://cursor.com/docs/hooks).

The integration:

- captures prompts, tool traces and assistant answers into Cognee session memory
- injects relevant memory into the model's context: at session start, and per prompt on that turn's first tool call (see below)
- syncs session memory into graph memory when the conversation ends
- ships the Cognee skills (`memory`, `codebase`, `setup`, `cognee-forget`, `cognee-switch-datasets`, `cognee-keys`, `local-ui`) so the agent can remember, search and forget on request

> **Status: 0.1.0 — first working cut.** The hook runtime is the Codex plugin's, so storage, recall, local/cloud modes, dataset switching and the skills behave as documented for [Codex](../codex/README.md) and [Claude Code](../claude-code/README.md). What is new and Cursor-specific is the payload adapter, described below. Read [Known limitations](#known-limitations) before relying on it.

## How it plugs into Cursor

Cursor spawns one process per hook, writes a JSON payload to stdin and reads a JSON reply from stdout. `scripts/cursor_hook.py` sits between Cursor and the shared Cognee hook scripts:

| Cursor hook | Cognee hook script | What happens |
| --- | --- | --- |
| `sessionStart` | `session-start.py` | boots/checks the Cognee server, registers the conversation, returns `additional_context` |
| `beforeSubmitPrompt` | `session-context-lookup.py`, `store-user-prompt.py` | one recall request and the prompt parked for the answer; the reply is only `{"continue": true}`, because Cursor documents no context field for this hook. The memory block is held for the turn (`~/.cognee-plugin/cursor/prompt-context/`) |
| `postToolUse`, `postToolUseFailure` | `store-to-session.py` | tool call + result stored as a trace entry (`Shell`→`Bash`, `Task`→`Agent`, `MCP:x`→`mcp__x`); on the turn's first tool call other than `Read`, the held memory block is returned as `additional_context`, which Cursor documents to reach the model (Cursor drops it on a `Read`) |
| `afterAgentResponse` | `store-to-session.py --stop` | prompt + final answer stored as one QA pair — this is the end-of-turn hook the Cursor IDE actually fires, and its `text` is the answer |
| `stop` | `store-to-session.py --stop`, `credits-refresh.py` | fallback only: skipped when `afterAgentResponse` already stored the turn (a per-conversation marker under `responses/`); otherwise the answer is scraped from the tail of Cursor's JSONL transcript. Never observed to fire in IDE 3.16.17 / CLI 2026.09.26 |
| `preCompact` | `pre-compact.py` | memory anchor / deferred sync |
| `sessionEnd` | `sync-session-to-graph.py --session-end` | session memory bridged into the graph |

Field mapping: `conversation_id` → `session_id`, `generation_id` → `turn_id` (stable for one user turn, so the parked prompt meets its answer), `workspace_roots[0]` / `cwd` → `cwd`, `transcript_path` → `transcript_path`. The Cognee session id is `cursor_<conversation_id>`; plugin state lives in `~/.cognee-plugin/cursor/` (`hook.log` is the first place to look), while the server, venv and API key are shared with the other Cognee plugins under `~/.cognee-plugin/`.

Every adapter path fails open: on any error it prints the hook's neutral reply (`{"continue": true}` on `beforeSubmitPrompt`, `{}` elsewhere) and exits 0. A `stop` hook never returns a `followup_message`.

## Install

**Requirements.** The hooks need Python 3.9+ as `python3` or `python` on PATH.
Cloud mode needs only the hooks. For local memory, the plugin sets up its own server.

- **Windows** requires Python 3.14.11 or a later 3.14 patch. On the
  [Python 3.14.11 download page](https://www.python.org/downloads/release/python-31411/#files),
  choose **Windows installer (64-bit)**. Open the download, check **Add python.exe to PATH**
  and click **Install Now**, or click **Upgrade Now** if shown. Fully close and reopen
  Cursor and any terminal you used to start it. [Windows setup](../CONFIGURATION.md#local-servers-on-windows).
- **macOS and Linux** support Python 3.10–3.14 for the local server.

### Option A — from a marketplace (default)

Cursor distributes plugins as Git repositories listed in a [marketplace](https://cursor.com/docs/plugins). This repository is a multi-plugin repo: the root [`.cursor-plugin/marketplace.json`](../../.cursor-plugin/marketplace.json) lists `cognee-memory` with `integrations/cursor` as its source, the same way [`.claude-plugin/marketplace.json`](../../.claude-plugin/marketplace.json) does for Claude Code.

- **Cursor Marketplace** — once the plugin is listed at [cursor.com/marketplace](https://cursor.com/marketplace), open **Customize** in the sidebar, search for `cognee-memory`, select **Install** and pick user or project scope.
- **Team marketplace** (Teams/Enterprise) — Dashboard → *Plugins & MCPs* → *Add Marketplace* → *Import from Repo* with `https://github.com/topoteretes/cognee-integrations`. Turn on *Auto Refresh* to follow `main`, then install from **Customize**, or set the plugin to *Default On* for the team.

Either way Cursor installs the plugin itself and keeps it updated; no files need to be copied.

### Turn on third-party hooks (required)

Cursor runs a plugin's hooks only when **Settings → Agents → Third-Party Imports → "Include Third-Party Plugins, Skills, and Other Configs"** is on. With it off, the plugin's skills still work when the agent uses them, but no hook runs: nothing is captured, no memory is recalled on its own, and the conversation is not saved. Turn it on, then **Developer: Reload Window**. Checked with Cursor 3.26.16.

The same switch also loads the Claude Code plugins you have installed. If the Claude Code Cognee plugin is one of them, both plugins capture the same conversation; see [Known limitations](#known-limitations).

### Option B — local plugin folder (development)

Cursor also loads plugins copied into `~/.cursor/plugins/local/`:

```bash
git clone https://github.com/topoteretes/cognee-integrations.git
mkdir -p ~/.cursor/plugins/local
cp -R cognee-integrations/integrations/cursor ~/.cursor/plugins/local/cognee-memory
```

Then **Developer: Reload Window** (or restart Cursor) and check *Customize → Plugins* for `cognee-memory`; the *Hooks* tab lists the registered hooks. Symlinks into `~/.cursor/plugins/local` are ignored by Cursor unless they resolve inside that folder, hence the copy. Team admins can disable local plugin imports (off by default on Enterprise), and a marketplace plugin with the same name takes precedence over the local copy.

### Option C — hooks in `hooks.json` (no plugin)

Registers the same hooks directly in Cursor's `hooks.json`, without the plugin, for machines where plugin installation is not allowed:

```bash
# user level: ~/.cursor/hooks.json (all your projects)
python3 integrations/cursor/scripts/install-cursor-hooks.py

# project level: <repo>/.cursor/hooks.json
python3 integrations/cursor/scripts/install-cursor-hooks.py --project /path/to/repo

python3 integrations/cursor/scripts/install-cursor-hooks.py --print      # preview
python3 integrations/cursor/scripts/install-cursor-hooks.py --uninstall  # remove
```

The installer merges into an existing `hooks.json`, leaves other hooks alone, and is idempotent: it recognises its own entries as a `run-cursor-hook` launcher running one of the plugin's hook scripts. A `hooks.json` it cannot parse safely (`hooks` not an object, an event that is not a list) is left untouched with an error. Cursor reloads `hooks.json` on save; open a new conversation to start capturing.

- **The commands hold this checkout's absolute path.** Moving or deleting the checkout breaks the hooks until you rerun the installer from the new location. For the same reason, don't commit a project-level `hooks.json` for teammates or **cloud agents**: the paths don't exist on their machines.
- **Use this option *or* the plugin, not both.** Cursor runs plugin hooks and `hooks.json` hooks side by side, so with both every prompt, tool call and answer is captured twice. Remove these entries with `--uninstall` before installing the plugin. Skills come only with the plugin (Option A or B).

### Configure the runtime

Configure the mode **once** in `~/.cognee/.env`; the file is shared with the Claude Code and Codex plugins and is created with a commented template on the first session start.

**Cognee Cloud or a remote server:**

```bash
mkdir -p ~/.cognee
cat >> ~/.cognee/.env <<'EOF'
COGNEE_BASE_URL="https://your-instance.cognee.ai"
COGNEE_API_KEY="ck_..."
EOF
chmod 600 ~/.cognee/.env
```

**Local mode** (default when `COGNEE_BASE_URL` is unset) — the plugin boots a local Cognee API at `http://localhost:8011`; only an LLM key is needed:

```bash
mkdir -p ~/.cognee
cat >> ~/.cognee/.env <<'EOF'
LLM_API_KEY="sk-..."
EOF
chmod 600 ~/.cognee/.env
```

`COGNEE_BACKEND=local|cloud` pins the mode for every Cognee plugin; `COGNEE_CURSOR_BACKEND` does the same for this plugin only. The IDE's hooks inherit the Cursor app's environment, not a terminal's, so put these in `~/.cognee/.env` (re-read by every hook) rather than exporting them in a shell, unless you start Cursor from that shell. All other knobs are the Codex plugin's and are documented in the [Codex README](../codex/README.md): `COGNEE_PLUGIN_DATASET` under *Dataset* and `COGNEE_PLUGIN_RECALL_MODE` (`auto` or `pinned`) under *Auto recall*, `COGNEE_CAPTURE` and the `COGNEE_CAPTURE_*` allow/deny/redaction lists under capture, the improve cooldowns under *Session sync and watchers*, and the project node set (`COGNEE_PROJECT_NODE_SET`, `COGNEE_RECALL_SHARED_NODE_SETS`, `COGNEE_RECALL_PROJECT_SCOPE`) under *Project tags and companion sessions*. With a project node set, the graph recall on every prompt reads the project's memory and the shared node sets, and a memory saved with `cognee-remember.sh` also gets the project's tag.

**Coding mode of the shared local server.** Every Cognee plugin on this machine uses one
local server, on `localhost:8011`, and the server keeps the mode it started in: whichever
session starts it sets the mode for all of them. This plugin starts it in normal mode unless
`COGNEE_CODING_MEMORY=true`, and so does the Codex plugin. The Claude Code plugin starts it in
coding mode by default in local mode. So with default settings, when a Claude Code session starts
the server, Cursor session start says that its memory learns less while that server runs: no
learning from feedback on its answers, and new lessons only when a session ends.

To have every plugin use one mode again, set `COGNEE_CODING_MEMORY` in `~/.cognee/.env`, which
this plugin, Claude Code and Codex all read:

| Goal | Setting |
|---|---|
| Every plugin in normal mode: the behaviour before Claude Code made coding mode its default | `COGNEE_CODING_MEMORY=false` |
| Every plugin except Hermes in coding mode | `COGNEE_CODING_MEMORY=true` |

Hermes is the exception: it does not read this setting and always starts the server in normal
mode.

A server started with `COGNEE_CODING_MEMORY=true` accepts local file paths
(`ACCEPT_LOCAL_FILE_PATH=true`, unless you set it): every client that can log in to it can have it
read any file you can read. The server Claude Code starts by default does not.

The running server keeps its mode until it restarts: close every session that uses Cognee (the
server stops on its own when the last one closes) and start a new one.

## Verify

Open a new agent conversation and run one tool. Then:

```bash
tail -n 20 ~/.cognee-plugin/cursor/hook.log
# the installed plugin's own copy; the agent's session context also names it ("Cognee plugin root: …")
python3 "$(find ~/.cursor/plugins -path '*/scripts/doctor.py' -path '*cognee*' | head -n 1)" --json
```

`hook.log` shows a `store_session_key` event with `"source": "payload.session_id"` for each hook, `trace_stored` after tool calls and `stop_stored` after an answer (each line also carries the dotted `event_name`, e.g. `store.session_key`; see [EVENTS.md](EVENTS.md)). `~/.cognee-plugin/cursor/adapter.log` has one line per hook Cursor actually launched — Cursor event, inner script, conversation/turn, `outcome` `ran` / `skipped` / `failed` and duration — which is the place to look when a stage seems missing (the inner scripts log nothing when the adapter skips them). Cursor's own **Hooks** output channel (Cmd+Shift+P → *Hooks*) shows every hook launch and any error. Once a turn runs a tool, the context added after that tool result begins with the `Cognee memory: … memory hits …` header.

## Credit in the answer

When an answer uses recalled memory, the agent says so in one line at the end, as in the [Claude Code plugin](../claude-code/README.md#credit-in-the-answer). Cursor gives plugins no way to redraw a chat message, but it draws a link with the site's logo, so the line starts with a link to cognee.ai whose text is a single zero-width space (U+200B): only the Cognee logo shows. The logo is the only mention of Cognee: the line carries no tags and no "Cognee memory" text.

```
> [​](https://www.cognee.ai) You chose the server over the CLI, based on the agent_sessions dataset.
```

The recall marks every graph item it injects with the dataset the server says it came from, `[dataset <name>]` (an item with no dataset, or from another source, with where it came from, such as `[agent trace, …]`), and adds an instruction asking for the line, which says how many marked items reached the context. It records the turn it injected memory on; when the answer is stored, `memory.credit` logs `injected` (this turn injected memory) and `credited` (the answer has the credit line), and only a credit on an injected turn is counted. A credit cannot be traced to one memory.

A save ends the same way, with a receipt instead of a credit: `cognee-remember.sh` prints the instruction above a successful result, so the answer ends with `> [​](https://www.cognee.ai) Saved to the <dataset> dataset: <what was saved>.` The answer check does not count the receipt as a memory credit.

The memory block usually rides on the agent's own `cognee-search.sh` call. Cursor saves a large tool result to a file and shows the agent only a pointer to it, so the agent answers from the file, away from the instruction. A graph search with hits therefore prints the same instruction as its first line, above the results, which are never cut. Credit lines and the credit instruction are removed from prompts and answers before they are stored, so an earlier answer that left the line off does not come back in a later recall as an example to follow. The marks and the instruction arrive with the memory block, on the turn's first tool call other than `Read` (see [Known limitations](#known-limitations)), so a turn that calls no such tool writes no credit line. Set `COGNEE_PLUGIN_CITE_MEMORY=false` in `~/.cognee/.env` to turn the marks and the line off.

## Status line (Cursor CLI)

In the Cursor CLI (`cursor-agent` / `agent`) the plugin can draw the same status line as the Claude Code plugin above the prompt. It is **opt-in** (`COGNEE_STATUSLINE=true` in `~/.cognee/.env`), because a custom status line replaces the CLI's own footer (model, approval state) rather than adding a row:

```
● cognee: agent_sessions · local · 5 memory hits · 12/40 turns had hits this session
```

The glyph is the connection/LLM-key health (green `●`, red `✕ …` with the reason), then the dataset (`auto (agent_sessions)` while recall is auto: the server picks the readable datasets each recall searches, and saves go to `agent_sessions`; the bare name once recall is pinned) and mode, cloud credits when applicable, this turn's recall hits with the session's activation ratio, and an amber `⬆ Cognee update available` when one is.

With the opt-in set, `sessionStart` registers it: `scripts/_statusline_config.py` writes `statusLine` into `~/.cursor/cli-config.json` pointing at `scripts/cognee-statusline.sh` of the running plugin copy (the CLI spawns the command directly, without a shell). Without it (or with `COGNEE_STATUSLINE=false`) the plugin's own entry is removed again. A `statusLine` you configured yourself is never replaced or removed; the plugin's own entry is updated in place when the plugin moves and removed by the renderer when the plugin folder is gone. Edits take a lock, yield to a concurrent write by the CLI, keep a symlinked `cli-config.json` a symlink and keep its permissions. Knobs: `COGNEE_STATUSLINE_TIMEOUT_MS` / `COGNEE_STATUSLINE_PADDING` map to the CLI's `timeoutMs` / `padding`, `COGNEE_STATUSLINE_COUNTS=full|false` switches the recall segment to the per-scope strip or hides it. The renderer is pure-local (state files under `~/.cognee-plugin/cursor/`, no network). Register it by hand with `python3 scripts/_statusline_config.py` (`--remove` to undo); restart the CLI session to pick up a new `cli-config.json`.

## Status bar (Cursor IDE)

The Cursor IDE has no hook for a status line. The plugin ships a small VS Code extension in [`statusbar/`](statusbar/README.md) that shows the same line in the IDE's status bar, with a click that opens a dataset picker: `auto (best-matching dataset)` sets recall back to auto, the active dataset (its row shows the recall mode and the script's sentence about it) restricts recall to it without a new session (`switch-dataset.py pin`), and another dataset switches the chat to it. A dataset named `auto` is never offered as a target. It is a separate install: installing the plugin copies its source but does not install the extension, so build and install it as its README describes. It runs in classic windows only; glass windows do not load it.

Without it, the same text (without ANSI) is the first line of the context the plugin injects at session start and on each turn's first tool call, so the agent can relay it.

## What the plugin sends and stores

Everything goes to the Cognee server at `COGNEE_BASE_URL`: your own local server, or your Cognee Cloud tenant. The one exception is usage telemetry (below); nothing else is sent anywhere else.

- **Sent per turn:** your prompt, the agent's final answer, and each tool call with its input and output (truncated), as session memory in the active dataset (`agent_sessions` by default). When the conversation ends, that session memory is turned into graph memory on the server.
- **Sent per prompt:** the prompt as a recall query, to fetch the memory the agent gets.
- **Redacted first:** API keys, tokens, private keys, connection strings, `Authorization` headers and similar secrets are replaced with `[redacted:<kind>]` before anything is sent. Credit lines and the plugin's own instructions are removed as well.
- **Private spans:** text inside `<private>…</private>` is replaced with `[private]` before it is logged, stored, sent as a query or uploaded, for automatic capture and explicit remember alike; neither `COGNEE_CAPTURE` nor `COGNEE_CAPTURE_REDACT` turns that off, and a `--file` upload is sent unchanged (see [private spans](../claude-code/README.md#private-spans)). The agent still sees the span in the live turn.
- **Not sent:** reads of sensitive paths such as `.env` files and key files, and the plugin's own Cognee commands.
- **Kept locally:** logs and per-session state under `~/.cognee-plugin/cursor/`. The API key stays in `~/.cognee/.env` or your shell, never in the plugin.

| Setting | Effect |
| --- | --- |
| `COGNEE_CAPTURE=false` | store nothing; recall still works |
| `COGNEE_CAPTURE_TOOLS` / `COGNEE_CAPTURE_DENY_TOOLS` | which tool calls are stored, e.g. `COGNEE_CAPTURE_DENY_TOOLS=Bash(curl:*)` |
| `COGNEE_CAPTURE_DENY_PATHS` | more paths whose reads are never stored |
| `COGNEE_CAPTURE_REDACT_PATTERNS` | your own regexes to redact, one per line |
| `COGNEE_CAPTURE_REDACT=false` | turn the secret patterns off (not recommended); `<private>` spans are removed regardless |

Forget something with the `cognee-forget` skill ("forget what we said about X"), which deletes the matching documents and the graph built from them.

### Telemetry

The plugin sends usage telemetry the same way the cognee SDK does: on by default, to the same endpoint, and off with the same switch. Set `TELEMETRY_DISABLED=1` in `~/.cognee/.env` or your shell to turn it off (it is also off when `ENV` is `test` or `dev`); the local cognee server reads the same variable when it starts. A local server that is already running keeps sending the SDK's telemetry until it restarts (it stops once every session using it has closed), and a session start says so while that is the case. Any value turns telemetry off, `0` and `false` included.

The first session in which telemetry is on gives a notice once that says what is sent and how to turn it off. Cursor has no channel for showing a hook message to the user (see [Known limitations](#known-limitations)), so the notice is added to the agent's context as `[cognee notice] …` for the agent to pass on. Nothing is sent before that notice, and nothing for the session that gives it: telemetry starts with the next session.

Two events are sent, `Plugin Session Started` (with whether the server is `local` or `cloud`; its `source` is always `startup` in Cursor) and `Plugin Session Ended`. Each carries the plugin version, `plugin` and `platform` (`cursor`), the operating system, the Python version, a random id of your Cognee plugins (`~/.cognee-plugin/.plugin_id`, one id for all of a user's plugins) and a session token, a fingerprint of the session id under a random secret that never leaves the machine (`~/.cognee-plugin/.session_secret`). An event also carries the cognee SDK's machine id (`~/.cognee/.persistent_id`) when the SDK has created one on this machine, so the plugin's events and the SDK's events of one machine count as one install and can be joined; the plugin only reads that file. `TRACKING_ID`, when set, is the telemetry id of the plugin and of the cognee SDK alike. Cursor keeps no session counters, so its events carry no usage counts. The end event is sent by the session-end hook and by the exit watcher, so count sessions by distinct session tokens, and take the latest end event of a token. Prompts, answers, tool calls, paths, dataset or session names, memory text and keys are never sent: the code (`scripts/_telemetry.py`) accepts only numbers, booleans and a fixed list of words as values. A hook only appends to `~/.cognee-plugin/cursor/telemetry/queue.jsonl`; a detached process posts it. See the [Claude Code telemetry section](../claude-code/README.md#telemetry) for the full contract.

## Known limitations

- **Per-prompt recall needs a tool call.** Cursor documents no way for `beforeSubmitPrompt` to add context, so the recall made there reaches the model with the turn's first `postToolUse`. Cursor accepts `additional_context` on a `Read` and then drops it (IDE 3.26), so the block waits for the turn's first other tool. A turn that answers without calling any tool, or only reads files, gets only the session-start context.
- **Windows is untested in Cursor.** The shared test suite runs on Windows CI, but `scripts/run-cursor-hook.cmd` is not used by the plugin's `hooks/hooks.json`, which calls the POSIX launcher; on Windows use `install-cursor-hooks.py`, which picks the `.cmd`. The status line launcher is POSIX-only too.
- **No user-facing notices in the IDE.** Cursor has no channel for a non-blocking hook message. Notices the other plugins show as a `systemMessage` (memory off, update available) are appended to the model's context as `[cognee notice] …` so the agent can relay them; in the CLI the status line shows the same states.
- **`preCompact` cannot inject context** in Cursor, so the memory anchor the Claude Code plugin injects before compaction is not available; the hook still defers the sync.
- **Headless CLI runs (`cursor-agent -p …`) fire only `sessionStart`, `postToolUse`/`postToolUseFailure` and `sessionEnd`** (observed with CLI 2026.09.26). The prompt passed on the command line does not go through `beforeSubmitPrompt`, and `afterAgentResponse`/`stop` do not fire, so headless runs store tool traces (which later recall finds) but not the prompt or the answer, and get no recall injected. Interactive sessions get the full lifecycle.
- **Cursor's `stop` hook has not been seen to fire** (IDE 3.16.17, CLI 2026.09.26; `~/.cognee-plugin/cursor/adapter.log` records every hook launch). That is why the QA pair is stored from `afterAgentResponse`; `credits-refresh.py`, registered on `stop`, therefore rarely runs and the credits segment of the status line may lag.
- **Cloud agents are not supported yet.** They run project hooks only, and `install-cursor-hooks.py` writes absolute paths into your checkout that don't exist on the agent's machine. A cloud agent would also need `COGNEE_BASE_URL` and `COGNEE_API_KEY` as secrets, since it has no `~/.cognee/.env`, and `sessionStart`/`sessionEnd` don't fire there.
- **Double capture with the Claude Code plugin.** Cursor's Claude Code compatibility layer (Settings → Agents → Third-Party Imports, on by default) also loads the *Claude Code* Cognee plugin's hooks, so both plugins capture the same conversation. You can tell when the same prompt shows up in both `~/.cognee-plugin/claude-code/hook.log` and `~/.cognee-plugin/cursor/hook.log`. Turning the switch off is no fix: this plugin's own hooks need it on (see [Turn on third-party hooks](#turn-on-third-party-hooks-required)). Pick one plugin instead: uninstall this one, or disable the Claude Code one with `claude plugin disable cognee-memory@cognee`, which also turns Cognee off in Claude Code itself until you run `claude plugin enable cognee-memory@cognee`.

## Development

Unit tests live in the shared suite:

```bash
cd integrations/tests
uv run pytest tests/unit/test_cursor_payload_adapter.py tests/unit/test_cursor_hooks_contract.py tests/unit/test_cursor_exit_watcher.py -q
COGNEE_TEST_SUITE=cursor uv run pytest tests/unit -q   # the shared suite against this copy
```

`scripts/` is a copy of the Codex plugin's hook runtime with Cursor's constants (`config.py`, `_plugin_common.py`, `hook_runner.py`, `_code_graph.py`, `_env_file.py`) and a few Cursor-specific changes (host detection and per-chat exit watchers in `session-start.py`, the status line). Keep it in step with `integrations/codex/plugins/cognee/scripts/` when that runtime changes. The shared suite runs against it as the `cursor` suite (`integrations/tests/utils/suites.py`), so a Codex fix that isn't carried over shows up as a failing test. `cursor_hook.py`, `run-cursor-hook`, `install-cursor-hooks.py`, `_statusline_config.py` and `hooks/hooks.json` are Cursor-only.
