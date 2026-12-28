# Configuration precedence

| Integration | Highest precedence → lowest | Details |
|---|---|---|
| Claude Code / Codex / Antigravity | active launch dataset selection → exported environment → `~/.cognee/.env` → defaults | A launch dataset switch overrides the configured dataset for that launch. `COGNEE_CLAUDE_BACKEND` / `COGNEE_CODEX_BACKEND` / `COGNEE_ANTIGRAVITY_BACKEND` overrides shared `COGNEE_BACKEND`. Empty env values use defaults. Legacy `config.json` is ignored and removed at startup. |
| Hermes | non-null `HERMES_HOME/cognee.json` → environment → defaults | `COGNEE_BASE_URL` beats deprecated `COGNEE_SERVICE_URL`; `COGNEE_PLUGIN_DATASET` beats `COGNEE_DATASET`. Saved config intentionally wins over exports. Some empty string settings are retained; the provider defaults an empty dataset at use time. |
| OpenClaw | explicit plugin config → supported environment fallbacks → defaults | Credentials accept `${ENV_VAR}` interpolation, which errors for missing variables. `COGNEE_MODE=cloud` forces cloud even with `mode: local`. Boolean plugin settings such as `autoRecall: false` are honored. Arbitrary env names do not override plugin settings. |

Default session dataset: `agent_sessions`. Default local server port: `8011`.

`COGNEE_PLUGIN_DATASET` (Claude Code, Codex, Cursor, Antigravity) names the dataset for writes. It does not restrict recall. `auto` is reserved and means the default dataset.

`COGNEE_PLUGIN_RECALL_MODE` (Claude Code, Codex, Cursor, Antigravity; exported or in `~/.cognee/.env`) sets the recall mode a session starts in:

| Value | Recall |
|---|---|
| `auto` (default; also any unknown value) | Graph recall names no dataset: a cognee 1.6.6 server picks the best-matching readable dataset(s), or searches all readable ones when it cannot narrow. An older server searches every readable dataset. |
| `pinned` | Recall reads only the session's active dataset (reason `configured_pin`). |

A choice made in the session wins over the setting for that session: `switch-dataset.py pin` (or picking the active dataset) and switching to another dataset pin recall (reason `dataset_picked`), `switch-dataset.py auto` unpins it. `COGNEE_PLUGIN_READ_DATASET_IDS` always restricts recall to its datasets (reason `read_dataset_ids`). Before auto recall, recall read only the configured `COGNEE_PLUGIN_DATASET`; set `COGNEE_PLUGIN_RECALL_MODE=pinned` to keep recall on it. When a non-default `COGNEE_PLUGIN_DATASET` is configured, `COGNEE_PLUGIN_RECALL_MODE` was never set and the session has not pinned recall, session start says so once per machine and dataset in the message the user sees. The status shows the mode in effect: `auto (<dataset>)` while recall is auto, the dataset's name while it is pinned.

Hermes reads the same `COGNEE_PLUGIN_RECALL_MODE` (or `recall_mode` in `cognee.json`, set by the setup wizard; the saved config wins) and its tool takes `action='pin'` / `'auto'` / `'reset'`. OpenClaw takes `recallMode: "auto" | "pinned"` in the plugin config (or `COGNEE_PLUGIN_RECALL_MODE`; the config wins) and `memory_switch_dataset` takes `action: "pin"` / `"auto"` / `"reset"`; multi-scope mode always restricts recall to its scopes. Unlike the hook-family plugins, both keep a configured non-default dataset (`datasetName` in OpenClaw, the configured dataset in Hermes) pinned when no recall mode is set: the effective default is then `pinned` (reason `configured_pin`), and it stays `auto` for the default dataset. An explicit `recallMode` / `recall_mode` / `COGNEE_PLUGIN_RECALL_MODE` wins over that, and a conversation's own pin or auto wins over both. Each says once per dataset that auto recall exists.

Tests live in the shared Claude/Codex suite, Hermes `test_config_contract.py`, and OpenClaw unit tests. This replaces the obsolete config-file contract proposed in #169.

## Default user password (cognee >= 1.6.0)

cognee 1.6.0 no longer bakes in a default-user password. The API server creates
the default user at startup only when `DEFAULT_USER_PASSWORD` is set (email from
`DEFAULT_USER_EMAIL`, default `default_user@example.com`); it sets the password
once and never rewrites an existing user's password. A server started without the
variable has no default login, and `POST /api/v1/auth/login` answers HTTP 400
`This user does not have a password. Use API key authentication.` (a wrong
password is HTTP 400 `LOGIN_BAD_CREDENTIALS`). cognee's own docker-compose sets
`DEFAULT_USER_PASSWORD=${DEFAULT_USER_PASSWORD:-default_password}`.

| Situation | What to do |
|---|---|
| Plugin boots a local server (Claude Code, Codex, OpenClaw and Hermes Agent local mode) | Nothing: the server is started with `DEFAULT_USER_EMAIL=default_user@example.com` / `DEFAULT_USER_PASSWORD=default_password` — the same literals from every plugin, since they share one server and one database — and the plugin logs in with that pair. Exporting `DEFAULT_USER_PASSWORD` / `DEFAULT_USER_EMAIL` yourself wins (set only if absent). |
| Externally managed server | Start it with `DEFAULT_USER_PASSWORD` (and `DEFAULT_USER_EMAIL`) set to what the plugin logs in with, or skip the login entirely with `COGNEE_API_KEY`. |
| Logging in as another user | `COGNEE_USER_EMAIL` / `COGNEE_USER_PASSWORD` (OpenClaw: `username` / `password`) still select which user the plugin logs in as and are never forwarded to the server as the default user. A non-default user must already exist on the server; these variables do not create one. |

Against a server the plugin did not start, the plugins report the two 400s above with the
fix attached (Claude Code / Codex: the owner-key bootstrap error in `hook.log`; OpenClaw: the
login error; Hermes: a warning at key minting and the first 401 that follows).

## Python version requirements

cognee itself requires Python 3.10 or newer (up to 3.14). What that means for each
integration depends on whether it imports cognee in-process or only talks to a server:

| Integration | Host Python floor | Why |
|---|---|---|
| Claude Code / Codex / Cursor / Antigravity plugins | **3.9+** for the hooks. Local server on Windows **>=3.14.11,<3.15**, on macOS and Linux **3.10–3.14** | The plugin uses an installed interpreter to build a server environment with uv or stdlib venv and pip. It never downloads Python. See [Local servers on Windows](#local-servers-on-windows). |
| OpenClaw | **3.9+** for the bootstrap script; **3.10+** only for the uv-less fallback | Same runtime scheme, driven from TypeScript. A refused fallback is recorded in `~/.cognee-plugin/.venv-error.json` and quoted in the gateway's "server did not become ready" warning. |
| Hermes, LangGraph, CrewAI, Strands, Google ADK, Aider, Obsidian, chat-memory, Slack, Telegram, second-brain, web-widget | **3.10+** | `requires-python = ">=3.10"`; `pip`/`uv` refuse to install on 3.9. |
| Dify, Dify SDK | **3.12+** | Dify plugin runtime requirement. |
| Claude Agent SDK | **3.13+** | Follows `claude-agent-sdk`. |

macOS's Xcode Command Line Tools install Python 3.9.6 as `/usr/bin/python3`. That is
enough to *run the hooks* of the Claude Code / Codex / Antigravity plugins and OpenClaw's
bootstrap, and enough for **cloud mode** outright. **Local mode on macOS and Linux needs a 3.10–3.14
interpreter installed as well**, because that is what Cognee itself requires and the
plugins no longer download one: install it with Homebrew, python.org, pyenv or
`uv python install 3.12` (any name on PATH works — the plugins look for `python3.14` …
`python3.10` before `python3`). With none available a session starts with a message
that begins *"Cognee requires Python 3.10 or newer"*, the status line shows
`✕ (cognee_needs_python_3_10)`, and `doctor.py`'s `Runtime Python` row says
`MISSING`; all three clear on the first session after an interpreter is installed.
The SDK packages need the 3.10+ interpreter for the same reason.

### Local servers on Windows

The Claude Code, Codex, Cursor and Antigravity plugins require **Python 3.14.11
or a newer 3.14 release** whenever they start a local Windows server. This applies
to fresh installs and existing users after updating the plugin. The patch
[keeps the listener open when a caller drops its connection](https://github.com/python/cpython/issues/93821).

1. Open the [Python 3.14.11 downloads](https://www.python.org/downloads/release/python-31411/#files).
   Under **Files**, choose **Windows installer (64-bit)** for most PCs.
2. Open the downloaded file. Select **Add python.exe to PATH** and click
   **Install Now**. If you see **Upgrade Now**, click it instead.
3. Save your work and restart your computer. This also ends a local server left
   running by the old Python, which would otherwise keep the new one from starting.
   The first start afterwards takes a few minutes while Cognee sets itself up.
   You can check **Runtime Python** in the doctor report.

Any other way of installing Python works too (winget, the Microsoft Store,
pyenv-win, uv), as long as `python`, `python3`, `python3.14` or `py -3.14` in a
new terminal starts Python 3.14.11 or a newer 3.14 release. Python 3.15 is not
supported yet. If you already use uv, you can install Python with
`uv python install 3.14.11`.
On Windows the plugin uses the required range and ignores `COGNEE_PLUGIN_PYTHON`.

Without a compatible interpreter the local server stays offline. Session start
shows installation instructions and the status line shows
`cognee_needs_python_3_14_11`. If you must keep an older Python, stay on a
previous compatible plugin release or use a remote server. All four plugins
share one local server, so a newer plugin can enforce this requirement when it
starts that server.

The first Windows start after updating builds a fresh environment at
`~/.cognee-plugin/venv-win314`, even if the old environment already uses a
patched Python. This is a one-time install. The installer reads the previous
Cognee version to avoid downgrading a migrated database. The old
`~/.cognee-plugin/venv` remains on disk and data stays under `~/.cognee`.

The plugin never stops a running process. If the old server has already lost
its port, check for active work before stopping it.

## Extraction models and authentication

Cognee's backend configures extraction independently of the host assistant.
`LLM_MODEL` passes to the core provider layer; use a model ID documented by that
provider and supported by the installed Cognee/LiteLLM version. Provider-prefixed
IDs such as `anthropic/<provider-model-id>` select that provider; no integration
release is required merely to pass through a new model string. Model/provider
compatibility is tracked in [cognee#4947](https://github.com/topoteretes/cognee/issues/4947).

For hosted APIs, configure a supported API credential in `LLM_API_KEY` and the
backend's provider settings. Local providers can use their supported local
configuration. A remote Cognee server holds its own extraction configuration;
`COGNEE_API_KEY` authenticates the plugin to that server.

Claude Code Pro/Max subscription OAuth tokens authenticate Claude Code itself.
This integration does not extract or reuse those tokens for independent Cognee
LLM calls. Use the provider's supported API or managed-provider authentication,
as described in [Anthropic's authentication terms](https://code.claude.com/docs/en/legal-and-compliance).
