# Cognee for Antigravity

This native Antigravity plugin gives sessions durable Cognee memory. It recalls
relevant context before an invocation, captures prompts and tool results, and persists
completed turns for later retrieval.

## Install

**Requirements.** Any Python 3.9 or newer available as `python3` (or `python`) on PATH runs the hooks — they are stdlib-only HTTP clients and never import cognee, so the Python 3.9.6 that ships with macOS's Xcode Command Line Tools is enough for them. **Local mode additionally needs a Python 3.10–3.14 installed on the machine** (python.org, Homebrew, pyenv, or `uv python install 3.12`): the plugin builds its own virtualenv for the Cognee server under `~/.cognee-plugin/venv` from an interpreter it finds, and installs exactly `cognee==<pinned version>` into it. The plugin never downloads installers or interpreters — it uses [uv](https://docs.astral.sh/uv/) if you already have it (with interpreter downloads disabled), otherwise the stdlib `venv` + pip with the newest `python3.x` it finds on PATH. If no 3.10+ interpreter exists it refuses, logs `host_python_too_old_for_venv` to `hook.log`, and every session start says so until one is installed. Cloud mode never builds a runtime. (SDK-based integrations such as LangGraph or CrewAI import cognee in-process and need Python 3.10+; see [`CONFIGURATION.md`](../CONFIGURATION.md#python-version-requirements).)

**If local mode refuses to start.** A session that opens with *"Cognee requires Python 3.10 or newer (up to 3.14), and no such interpreter is installed on this machine"* means exactly that: the hooks ran (they only need 3.9), but the Cognee server has nothing to run on, and the plugin will not download an interpreter. The status line shows `✕ (cognee_needs_python_3_10)` and `doctor.py` reports `Runtime Python: MISSING` until you install one (`brew install python@3.12`, python.org, pyenv, or `uv python install 3.12`) and start a new session — nothing else to configure. Cloud mode has no such requirement.

From a checkout of this repository, validate the package before installing it:

```bash
agy plugin validate integrations/antigravity
agy plugin install integrations/antigravity
```

Antigravity CLI 1.1.27 installs the global copy at
`~/.gemini/config/plugins/cognee`; the bundled skills use that location by default.
Set `COGNEE_ANTIGRAVITY_PLUGIN_ROOT` only when the plugin is intentionally installed
somewhere else, including `~/.gemini/antigravity-cli/plugins/cognee` on hosts
using the layout described in the [current CLI documentation](https://antigravity.google/docs/cli/plugins/).

Installation is declarative: it registers the package's `plugin.json` and
`hooks.json` and **never edits Antigravity settings**. It does not write an
Antigravity settings file or settings override.

## Configure Cognee

The plugin shares `~/.cognee/.env` with the other Cognee host plugins. Put either
local-mode LLM credentials or a remote Cognee endpoint there; real shell exports
override the file.

```bash
mkdir -p ~/.cognee
cat >> ~/.cognee/.env <<'EOF'
# Local Cognee
LLM_API_KEY="sk-..."

# Or a remote Cognee server
# COGNEE_BASE_URL="https://your-instance.cognee.ai"
# COGNEE_API_KEY="ck_..."
EOF
chmod 600 ~/.cognee/.env
```

When both local and remote values are configured, the remote endpoint is selected.
For a one-terminal override that affects only Antigravity, set
`COGNEE_ANTIGRAVITY_BACKEND` before launching it:

```bash
export COGNEE_ANTIGRAVITY_BACKEND=local  # or cloud
```

This plugin-specific switch takes precedence over the shared `COGNEE_BACKEND`
switch and does not change the configuration used by other Cognee plugins.

**Coding mode of the shared local server.** Every Cognee plugin on this machine uses one
local server, on `localhost:8011`, and the server keeps the mode it started in: whichever
session starts it sets the mode for all of them. This plugin starts it in normal mode unless
`COGNEE_CODING_MEMORY=true`, and so does the Codex plugin. The Claude Code plugin starts it in
coding mode by default in local mode. So with default settings, when a Claude Code session starts
the server, Antigravity session start says that its memory learns less while that server runs: no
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

**Default user and its password.** The local server is started with `DEFAULT_USER_EMAIL=default_user@example.com` and `DEFAULT_USER_PASSWORD=default_password`, which is how cognee 1.6.0 and later create the default user at all (a server started without `DEFAULT_USER_PASSWORD` creates no default account, and the password is set once and never rewritten). The plugin logs in as that user to mint its owner API key, so a fresh install needs no manual step and an existing install keeps working. Exporting `DEFAULT_USER_EMAIL`/`DEFAULT_USER_PASSWORD` yourself overrides what the plugin passes; `COGNEE_USER_EMAIL`/`COGNEE_USER_PASSWORD` pick the user the plugin logs in as, and a non-default user must already exist on the server. When pointing at a server you run yourself (`COGNEE_BASE_URL`), either start it with `DEFAULT_USER_PASSWORD` set to the same value as `COGNEE_USER_PASSWORD`, or set `COGNEE_API_KEY` so no login is needed; a server without either answers the login with an error that says so.

## Plugin identity and shared agent memory

Antigravity follows the same identity model as the Claude Code and Codex plugins:

- `COGNEE_PLUGIN_IDENTITY` — `auto` (default) provisions a dedicated agent identity only
  in service of shared agent memory and falls back to your principal key when that
  cannot be wired; `true` requires an identity (never revoking a key another
  machine holds; see the Claude Code plugin README, "Keys and multiple machines") and never falls back to the owner; `false` runs as the
  principal. The server's plugin registry must list `antigravity` for provisioning to
  succeed; until it does, `auto` stays on the principal.
- `COGNEE_SHARED_AGENT_MEMORY` — on by default: every plugin agent of your user joins
  one `cognee-agent` role with read+write on your datasets, and the launch's dataset is
  addressed by its canonical UUID, so Antigravity recalls what Claude Code and Codex
  stored and vice versa. `false` gives separated, per-plugin memory (the agent leaves
  the shared role). See the Claude Code plugin README for the full description.
- `COGNEE_PLUGIN_READ_DATASET_IDS` — a JSON array of dataset UUIDs for federated graph
  recall; session history stays scoped to its own dataset.
- The `cognee-keys` skill lists and revokes the plugin agent's per-machine API keys
  (`scripts/plugin-keys.py list` / `revoke <id>`) — the way out when a session start
  reports the agent is full of keys in use.

The doctor shows the effective state under **API Key Source** and **Memory Sharing**.

#### How the two settings combine

`COGNEE_PLUGIN_IDENTITY` decides *who the plugin authenticates as, and how strictly*;
`COGNEE_SHARED_AGENT_MEMORY` decides *what an agent identity can see*. Sharing is a
property of agent identities — your own user sees everything regardless — so the second
setting only matters once an identity exists.

| `COGNEE_PLUGIN_IDENTITY` \ `COGNEE_SHARED_AGENT_MEMORY` | `true` (default) | `false` |
|---|---|---|
| `auto` (default) | **Shared memory, graceful.** Provisions an identity when the server allows it, wires the shared role, and falls back to your principal key whenever that cannot be done. | **Principal, unless already provisioned.** A fresh install never provisions (`auto` provisions only in service of sharing). An identity provisioned earlier is kept, leaves the shared role, and writes to its own private dataset. |
| `true` | **Shared memory, strict.** Same wiring; any obstacle (a server that does not add plugin keys per machine, an identity at its key limit, a credential bound to another principal, a rejected key that cannot be replaced) is an error — never a silent fall back to the owner's key. | **Separated identities, strict.** Each plugin is its own agent with its own private memory, blind to your other datasets. This is the isolation mode: a leaked or revoked plugin key affects only that plugin. |
| `false` | **Principal only.** The sharing setting has no effect. | **Principal only.** Identical to the cell above. |

Practical reading: leave both at their defaults for one memory across all of your plugins;
set `COGNEE_PLUGIN_IDENTITY=true` when you want the strict guarantees; add
`COGNEE_SHARED_AGENT_MEMORY=false` to that for fully separated per-plugin memory. Setting
`COGNEE_PLUGIN_IDENTITY=false` makes the sharing setting irrelevant. The doctor reports the
resulting state under **API Key Source** and **Memory Sharing**.

## Data and state boundaries

Private Antigravity hook state—logs, once markers, session maps, pending writes,
and status markers—lives under `~/.cognee-plugin/antigravity/`. Cognee's shared
runtime and data remain in their existing shared locations (`~/.cognee-plugin/`
and `~/.cognee/`), so this plugin does not create a competing runtime.

The adapter maps Antigravity's native `executionId`, `lastUserInput`, `toolCall`,
`result`, `error`, and `finalModelOutput` fields first. It reads at most the final
1 MiB of the JSONL transcript only for enrichment, correlation, and fallback. If
a read begins mid-line, it discards that partial record; malformed or non-object
records are ignored, and the full transcript is never loaded.

## Native hook mapping

`hooks.json` uses Antigravity's named-hook format:

| Named hook | Native event | Cognee action |
| --- | --- | --- |
| `cognee-bootstrap` | `PreInvocation` | Start or connect Cognee for the session |
| `cognee-recall` | `PreInvocation` | Recall relevant context and return it as `injectSteps` |
| `cognee-capture` | `PreInvocation`, `PostToolUse` | Capture the user prompt and matched tool output |
| `cognee-stop` | `Stop` | Store and sync one completed execution without ending the session |

The adapter maps those host events to Cognee's internal `SessionStart`,
`UserPromptSubmit`, `PostToolUse`, and `Stop` contracts. Stop work is deduplicated
per native `executionId`, or per transcript turn and `executionNum` on hosts
using the [documented hook contract](https://antigravity.google/docs/hooks).
Tool retries are deduplicated by step or tool-call identity, and out-of-order
results are paired with the matching tool call. Distinct turns remain separate.
Bootstrap ownership follows the host process, so resuming a conversation after
that process exits starts the runtime again.
Execution sync honors the shared improve cooldown; manual and final sync always
run. The exit watcher remains the sole process/session teardown authority and performs
the final sync and unregister only after Antigravity exits. Hooks are best-effort:
absent or unreadable transcripts do not block native-field capture or Antigravity.

## Shared runtime behavior

Antigravity uses the current Claude Code/Codex runtime behavior: provider extras
are installed in the shared environment, logs and stale session state are bounded,
and configuration comes from shell exports and `~/.cognee/.env`. Legacy
`config.json` values are ignored. A backend without session-aware improve reports
sync as unsupported instead of repeatedly ingesting the full transcript.

The codebase skill uses the current code-graph indexing and search endpoints.
The plugin follows dataset changes recorded for a conversation and includes its
retired sessions in final sync.

**Recall mode.** With a remote Cognee server, graph recall names no dataset by
default (`auto`): a cognee 1.6.6 server picks the readable dataset(s) most likely
to hold the answer, and saves still go to the active dataset. Set
`COGNEE_PLUGIN_RECALL_MODE=pinned` (exported or in `~/.cognee/.env`) to keep recall
on the active dataset. For one session, `python3 scripts/switch-dataset.py pin`
restricts recall to the dataset in use, `switch-dataset.py auto` lifts it, and
`switch-dataset.py --list` shows the mode in effect. `COGNEE_PLUGIN_READ_DATASET_IDS`
always restricts recall to its datasets. The recall mode applies to recall over
HTTP; local mode's in-process recall names no dataset either way.
The status at the top of the injected context reads `cognee: auto (<dataset>) · cloud`
while recall is auto and `cognee: <dataset> · cloud` once it is pinned. A configured
non-default `COGNEE_PLUGIN_DATASET` with no recall mode set gets a one-time notice at
session start (once per machine and dataset) that recall now searches every dataset
you can read.

## Telemetry

The plugin sends usage telemetry the same way the cognee SDK does: on by default, to the
same endpoint, and off with the same switch. Set `TELEMETRY_DISABLED=1` in `~/.cognee/.env`
or your shell to turn it off (it is also off when `ENV` is `test` or `dev`); the local
cognee server reads the same variable when it starts. A local server that is already running keeps sending the SDK's telemetry until it restarts (it stops once every session using it has closed), and a session start says so while that is the case. Any value turns telemetry off, `0` and `false` included.

The first conversation in which telemetry is on gets a notice once that says what is sent
and how to turn it off. Antigravity hooks can only inject a message into the agent's
context, so the notice is added there for the agent to pass on. Nothing is sent before
that notice, and nothing for the conversation that gets it: telemetry starts with the next
conversation.

Two events are sent. `Plugin Session Started` is sent once for each conversation, with
whether the server is `local` or `cloud`; Antigravity names no source for a session start,
so the event carries none. `Plugin Session Ended` is sent by the exit watcher when
Antigravity exits, because Antigravity has no session-end hook; it carries the token of the
conversation that was open last. Each event carries the plugin version, `plugin` and
`platform` (`antigravity`), the operating system, the Python version, a random id of your
Cognee plugins (`~/.cognee-plugin/.plugin_id`, one id for all of a user's plugins) and a
session token, a fingerprint of the conversation id under a random secret that never leaves
the machine (`~/.cognee-plugin/.session_secret`). An event also
carries the cognee SDK's machine id (`~/.cognee/.persistent_id`) when the SDK has created
one on this machine, so the plugin's events and the SDK's events of one machine count as
one install and can be joined; the plugin only reads that file. `TRACKING_ID`, when set, is
the telemetry id of the plugin and of the cognee SDK alike. Antigravity keeps no session
counters and has no coding memory switch, so its events carry neither. Prompts, answers,
tool calls, paths, dataset or session names, memory text and keys are never sent: the code
(`scripts/_telemetry.py`) accepts only numbers, booleans and a fixed list of words as
values. A hook only appends to `~/.cognee-plugin/antigravity/telemetry/queue.jsonl`; a
detached process posts it. See the
[Claude Code telemetry section](../claude-code/README.md#telemetry) for the full contract.

## Verify

Re-run the native validator after changing the package:

```bash
agy plugin validate integrations/antigravity
```

It validates the manifest, four bundled skills, and four named hooks without
installing the plugin or changing local Antigravity configuration.

## Capture, events, and project memory

The shared Python hooks support capture opt-out (`COGNEE_CAPTURE=0`), tool/path filtering, credential redaction before buffering or upload, and `<private>…</private>` spans that never leave the hooks, explicit remember included. See [the shared controls](../claude-code/README.md#automatic-capture-controls) and [configuration precedence](../CONFIGURATION.md). Structured log migration is documented in [EVENTS.md](EVENTS.md).

Project node sets (`COGNEE_PROJECT_NODE_SET=auto` or a fixed name) and verified companion routing (`COGNEE_SESSION_COMPANION_DATASET=1`) follow the same contract as Claude Code/Codex. They require the server extension in [cognee#4948](https://github.com/topoteretes/cognee/pull/4948); unverified companions fall back to the primary dataset and unsupported project tags keep capture queued. Both features default off. A named project (or `COGNEE_RECALL_PROJECT_NODE_SET`, recall only) also scopes graph recall to that node set plus `COGNEE_RECALL_SHARED_NODE_SETS` (default `global,user_context`); `COGNEE_RECALL_PROJECT_SCOPE=false` turns the scoping off. A memory saved with `cognee-remember.sh` in a session with a project also gets the project's tag, so that recall returns it in its project.
