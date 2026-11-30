<div align="center">
  <a href="https://www.cognee.ai">
    <img src="https://raw.githubusercontent.com/topoteretes/cognee-integrations/main/assets/cognee-logo.svg" alt="Cognee" width="260">
  </a>
  <p><strong>Cognee memory for Claude Code</strong> — persistent knowledge-graph memory with automatic capture of prompts and tool traces, and relevant recall on every turn.</p>
  <p>
    <a href="https://docs.cognee.ai">Docs</a> ·
    <a href="https://discord.gg/NQPKmU5CCg">Discord</a> ·
    <a href="https://github.com/topoteretes/cognee">Cognee core</a>
  </p>
</div>

# Cognee Memory for Claude Code

Adds persistent memory to Claude Code through Cognee.

The integration:
- captures prompts, tool traces, and assistant responses into session memory
- injects relevant context on prompt submit
- syncs session memory into graph memory on session end/final exit

## What this plugin runs, stores and sends

Everything below is the plugin's own readable Python and shell under this folder; it
runs no code from anywhere else.

**Captured.** Your prompts, the tool calls Claude makes (name, arguments and output,
filtered by the [capture controls](#automatic-capture-controls)), and Claude's
answers, plus a short memory anchor before compaction. Credentials, private keys and
database URLs are redacted before anything is stored or uploaded, and `.env`,
credential and key files are never captured. Text you wrap in `<private>…</private>`
never leaves the hooks; see [private spans](#private-spans). `COGNEE_CAPTURE=false` turns automatic
capture off; recall and explicit remember keep working.

**Memory files.** In [coding memory](#coding-memory-on-by-default), the text of the
repository's hand-written agent memory files (`CLAUDE.md`, `AGENTS.md`, `MEMORY.md`,
Cursor and Copilot rules; the list is under
[Importing memory files](#importing-memory-files)) is sent to the server at session start
when it changed since the last import, redacted like captured text, with each file's
path relative to the repository root. Files git ignores, `.env`, credential and key
files and symlinks out of the repository are never sent, and neither is your own Claude
Code auto-memory under `~/.claude/` unless you run the import yourself with
`--include-user-memory`. The server reads new statements with its LLM. In cloud mode
the files go to your Cognee Cloud instance, as captured prompts and answers do.
`COGNEE_MEMORY_FILES=off` turns the automatic import off, and so does
`COGNEE_CAPTURE=false`.

**Where it goes.** To the Cognee server you configure, and nowhere else.
- *Local mode* (default): a cognee server the plugin starts on this machine, bound
  to `localhost:8011`. Memory is stored on this machine. To build the graph, that
  server sends captured text to the LLM and embedding provider you configured
  (`LLM_API_KEY`, `LLM_PROVIDER`), or to Claude Code through the observer below.
  The plugin starts that server with `ACCEPT_LOCAL_FILE_PATH=true` unless you set the
  variable yourself (shell or `~/.cognee/.env`): cognee 1.6.10 and later refuse a path
  on the server's disk named over the API without it, and the plugin names one when it
  indexes or reviews a local repository. The setting lets a caller of that server have
  it read any file this user can read, so it is given only to the server the plugin
  starts, which listens on loopback only. A server you start yourself, and Cognee
  Cloud, are never given it.
- *Cloud mode*: your Cognee Cloud instance at `COGNEE_BASE_URL`, over HTTPS,
  authenticated with your `COGNEE_API_KEY`. The status line's credit balance comes
  from the Cognee platform API (`api.aws.cognee.ai`).

Memory is kept until you delete it (the `cognee-forget` skill, or deleting the
dataset). The plugin never expires server-side memory on its own.

**Other network calls.** Local mode installs `cognee==1.6.6` from PyPI into
`~/.cognee-plugin/venv` once. The install is `scripts/session-start.py`, which runs
`uv pip install` with that pinned version (a `uv` already on PATH, or the copy an
earlier plugin version left under `~/.cognee-plugin/uv`), or `python -m pip install`
in a venv built from a Python 3.10–3.14 already on the machine when there is no
`uv`. Neither `uv` nor a Python is ever downloaded, and nothing fetched is piped
into a shell. Cloud mode installs nothing. The background idle watcher fetches this
repository's `marketplace.json` from `raw.githubusercontent.com` at most hourly to
offer updates (`COGNEE_UPDATE_CHECK=off`). The plugin sends anonymous usage
[telemetry](#telemetry) to Cognee unless you turn it off; nothing else is sent to
Anthropic, Cognee or any third party beyond the calls above.

**Claude settings.** In cloud mode the plugin disables native auto-memory unless
you explicitly enabled it, keeping an ownership marker and previous value for
restoration. Set `COGNEE_DISABLE_AUTO_MEMORY=false` to opt out. Existing memory
files are retained. See [Memory preference](#memory-preference).

**Stored locally.** `~/.cognee-plugin/claude-code/` (logs, status markers, buffered
turns, swept automatically; see [Logs and state](#logs-and-state)),
`~/.cognee-plugin/venv/`, `~/.cognee-plugin/api_key.json`, and your settings in
`~/.cognee/.env`.

**Settings it writes.** One entry, and only where it is needed: in a session
whose status row the hooks module draws above the prompt, nothing is written;
in a session where the module does not load (an older Claude Code,
`--safe-mode`, an organisation that allows only its own mods), session start
installs the `statusLine` entry in `~/.claude/settings.json` that draws the line
below the prompt, and refreshes it when the plugin moved. Only an entry whose
command runs the plugin's own `cognee-statusline.sh` is ever written or
replaced; a status line you set yourself is never touched. Nothing else in your
Claude Code settings is touched. The entry is one file for every session, and
each session start writes what its own session needs: with two sessions open at
once where only one has the module (an older CLI beside the Desktop app, a
`--safe-mode` session beside a normal one), the one with the module removes the
entry and the one without puts it back, so the line below the prompt in the
session without the module can go away until its next session start.

**Claude's own files.** The plugin reads the hook payloads Claude Code sends it, not
your transcript or Claude Code's memory files, and writes to neither.

**Code that runs inside Claude Code.** `hooks/register.ts` is a hooks module (a
[Claude Code mod](https://code.claude.com/docs/en/plugins/mods/overview)) that draws
the memory status row above the prompt (in a terminal and in the Desktop app),
shows what memory is doing while it works, makes the dataset name a picker and
serves two tools Claude can call directly. Everything it does, in full:

- *Files it reads.* One: the plugin's own activity marker,
  `~/.cognee-plugin/claude-code/phase/<session>.json`, which the settings hooks
  write. Before the first prompt it reads nothing else of yours: not your
  transcript, not your files, not Claude Code's memory. The `remember` tool reads
  the size of a file Claude asks it to store, and the script it runs uploads that
  file (see below).
- *Files it writes.* One, `~/.cognee-plugin/claude-code/band/<session>.json`
  (`{session_id, at, plugin}`), and only while the status row is on. It tells
  the plugin's own settings-file status line (`cognee-statusline.sh`) to print
  nothing for that session, so the row is not drawn twice; no other program reads
  it. The state folder is the fixed path `~/.cognee-plugin/claude-code`; `HOME`
  (`USERPROFILE` on Windows) is the only part read at runtime. In the fix dialog,
  on your explicit action, a value you typed is appended to `~/.cognee/.env`
  (created `0600`) through `scripts/_env_file.py --append <NAME>`, the value on
  stdin, never on the command line.
- *Programs it starts.* Only the plugin's own Python scripts, each named in full
  at its call site and started directly, never through a shell, a
  `-c` or heredoc script, or a script name built at runtime. The interpreter is
  the first of `python3`, `python`, `py` that starts (the same order the settings
  hooks use: `python3` on macOS and Linux, `python` or `py` on Windows); the one
  that answered last is tried first. The scripts and when they run:

  | Script | When | Network |
  |---|---|---|
  | `scripts/cognee_statusline_render.py --json` | on the events the hooks fire, to draw the row | none |
  | `scripts/switch-dataset.py --list --json` | once when the row is first drawn | lists your datasets on the Cognee server |
  | `scripts/switch-dataset.py <name> --json` | you pick a dataset or run `/cognee-dataset <name>` (`pin` for the dataset in use, `auto`, or a dataset's id when it is named `pin`) | moves the session to that dataset on the Cognee server; `pin` and `auto` only set the recall mode |
  | `scripts/cognee_search.py <query> <top_k> --graph\|--code [--dataset-id <id> [--user-picked]]` | Claude calls the `search` tool | `POST /api/v1/recall` on the Cognee server, plus `GET /api/v1/agents/connections/me` first when no session id is on record for this launch |
  | `scripts/recall-trim.py --query <query>` | on the search result, before Claude sees it | none |
  | `scripts/cognee_remember.py <text>\|--file <path> --node-set <set>` | Claude calls the `remember` tool | `POST /api/v1/remember` on the Cognee server |
  | `scripts/doctor.py` | you press **run doctor** in the fix dialog | `GET /health` on the Cognee server. Locally it also asks each candidate Python (the plugin venv's, then the `python3.x` on PATH) for its version with a fixed one-line `-c` probe |
  | `scripts/_env_file.py --append <NAME>` | you save a value in the fix dialog | none |

  "The Cognee server" is the one you configured: `http://localhost:8011` in local
  mode, `COGNEE_BASE_URL` in cloud mode. When that server cannot be reached,
  `cognee_search.py` and `cognee_remember.py` fall back to the local `cognee-cli`,
  if it is installed. These are the same scripts the skills run
  (`cognee-search.sh` and `cognee-remember.sh` are one-line wrappers around them),
  with the same server traffic.
- *What it sends, and where.* The module itself makes no network requests. What
  leaves the machine is the traffic of the scripts above: the search query, or the
  text or file Claude asked to remember, goes to the Cognee server you configured,
  authenticated with your Cognee key; the dataset listing and switch go to the same
  server. Nothing goes anywhere else.
- *Tool calls it answers.* Only its own two tools, which it registers:
  `mcp__cognee-memory__search` (runs `cognee_search.py`) and
  `mcp__cognee-memory__remember` (runs `cognee_remember.py`), each when Claude calls
  it. `tools: false` in the plugin options leaves both unregistered. Its catch-all
  `tool.call` hook answers nothing: it hands every other call straight on to the
  real tool (`next(e)`) and only watches the activity marker afterwards.
- *Environment.* It reads `HOME`, `USERPROFILE` and `COGNEE_STATUSLINE_THEME`, and
  writes nothing. It writes no settings. `claude plugin validate` lists exactly
  this.

**Background processes.** Detached helpers that outlive a hook: the idle watcher and
exit watcher (session sync and status), and in local mode the cognee server and,
when enabled, the Claude observer shim. All are scripts from this folder.

**Credentials it reads.** `COGNEE_API_KEY`, `COGNEE_BASE_URL` and `LLM_API_KEY` from
`~/.cognee/.env` or the environment, plus the plugin's own key files:
`~/.cognee-plugin/claude-code/agent_key.json` (the plugin's own identity,
provisioned on your Cognee server) and `~/.cognee-plugin/api_key.json` (a key cached
from an earlier mint). The order is under [Auth](#auth). The API key goes only to
the Cognee server you configured; the LLM key only to the local server's process.

**Your Claude subscription.** In local mode with no `LLM_API_KEY` set and the
`claude` CLI on PATH, the server's own LLM calls (cognify, improve) run as
`claude -p --safe-mode` under your Claude Code login and count against your
subscription usage. Your login is passed only to that child process, never to any
server. Session start says so every time it is in use;
`COGNEE_LLM_OBSERVER=false` turns it off. Details under
[Claude observer](#claude-observer-local-mode-on-your-claude-subscription).

## Install

**Requirements.** Any Python 3.9 or newer available as `python3` (or `python`) on PATH runs the hooks — they are stdlib-only HTTP clients and never import cognee, so the Python 3.9.6 that ships with macOS's Xcode Command Line Tools is enough for them. **Local mode additionally needs a Python 3.10–3.14 installed on the machine** (python.org, Homebrew, pyenv, or `uv python install 3.12`): the plugin builds its own virtualenv for the Cognee server under `~/.cognee-plugin/venv` from an interpreter it finds, and installs exactly `cognee==<pinned version>` into it. The plugin never downloads installers or interpreters — it uses [uv](https://docs.astral.sh/uv/) if you already have it (with interpreter downloads disabled), otherwise the stdlib `venv` + pip with the newest `python3.x` it finds on PATH. If no 3.10+ interpreter exists it refuses, logs `host_python_too_old_for_venv` to `hook.log`, and every session start says so until one is installed. Cloud mode never builds a runtime. **Claude Code:** the memory pipeline (hooks, skills, recall, sync) runs on any Claude Code that reads plugin `userConfig`; the live status row, spinner text and the two memory tools come from the hooks module and need Claude Code 2.1.287 or newer (2.1.286 in the Desktop app), see [Status line](#status-line). (SDK-based integrations such as LangGraph or CrewAI import cognee in-process and need Python 3.10+; see [`CONFIGURATION.md`](../CONFIGURATION.md#python-version-requirements).)

**If local mode refuses to start.** A session that opens with *"Cognee requires Python 3.10 or newer (up to 3.14), and no such interpreter is installed on this machine"* means exactly that: the hooks ran (they only need 3.9), but the Cognee server has nothing to run on, and the plugin will not download an interpreter. The status line shows `✕ (cognee_needs_python_3_10)` and `doctor.py` reports `Runtime Python: MISSING` until you install one (`brew install python@3.12`, python.org, pyenv, or `uv python install 3.12`) and start a new session — nothing else to configure. Cloud mode has no such requirement.

Install from the Claude Code marketplace. The recommended way is from your shell, *before* launching Claude Code, so the first `claude` launch is a clean session that runs the plugin bootstrap automatically — no in-app restart needed:

```bash
claude plugin marketplace add topoteretes/cognee-integrations
claude plugin install cognee-memory@cognee
```

These CLI subcommands use the exact same plugin manager as the in-chat `/plugin` commands — same marketplace clone, same install cache, same global state — they just run before you enter the terminal. Default install scope is `user` (global); pass `--scope project` or `--scope local` to confine it.

Then configure your runtime mode — **once** — in `~/.cognee/.env`. The file is created with a commented template on the first session start; values in it act exactly like shell exports (a real `export` in your shell still overrides the file, per terminal). It is shared with the Codex plugin, so both read the same configuration. Lines may optionally start with `export `, so existing export lines can be pasted verbatim. Pick one of the two modes below — or configure **both** and flip a terminal with a single export (see [Which mode wins, and how to switch](#which-mode-wins-and-how-to-switch)).

**Cognee Cloud or a remote server** — set both (one paste, no editor needed):

```bash
mkdir -p ~/.cognee
cat >> ~/.cognee/.env <<'EOF'
COGNEE_BASE_URL="https://your-instance.cognee.ai"
COGNEE_API_KEY="ck_..."
EOF
chmod 600 ~/.cognee/.env
```

> The plugin is an HTTP client in both modes; the hooks never import cognee in-process. Cloud mode does **not** install a local Cognee runtime. The bundled virtualenv (`~/.cognee-plugin/venv`) is built only in local mode, where it runs the local Cognee server the hooks talk to.

**Local mode** (default when `COGNEE_BASE_URL` is not set) — the plugin bootstraps a local Cognee API at `http://localhost:8011`. `COGNEE_API_KEY` is auto-minted if absent. The server needs an LLM for cognify: either give it a provider key of your own —

```bash
mkdir -p ~/.cognee
cat >> ~/.cognee/.env <<'EOF'
LLM_API_KEY="sk-..."
EOF
chmod 600 ~/.cognee/.env
```

— or set nothing at all and let it run on your **Claude subscription**: with no `LLM_API_KEY` configured and the `claude` CLI on PATH, session start switches the local server's LLM calls to the [Claude observer](#claude-observer-local-mode-on-your-claude-subscription) (`claude -p` behind a loopback OpenAI-compatible shim) and embeddings to a local model. No key, no extra account.

**Default user and its password.** The local server is started with `DEFAULT_USER_EMAIL=default_user@example.com` and `DEFAULT_USER_PASSWORD=default_password`, which is how cognee 1.6.0 and later create the default user at all (a server started without `DEFAULT_USER_PASSWORD` creates no default account, and the password is set once and never rewritten). The plugin logs in as that user to mint its owner API key, so a fresh install needs no manual step and an existing install keeps working. Exporting `DEFAULT_USER_EMAIL`/`DEFAULT_USER_PASSWORD` yourself overrides what the plugin passes; `COGNEE_USER_EMAIL`/`COGNEE_USER_PASSWORD` pick the user the plugin logs in as, and a non-default user must already exist on the server. When pointing at a server you run yourself (`COGNEE_BASE_URL`), either start it with `DEFAULT_USER_PASSWORD` set to the same value as `COGNEE_USER_PASSWORD`, or set `COGNEE_API_KEY` so no login is needed; a server without either answers the login with an error that says so.

**Windows (PowerShell)** — same idea, same file:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.cognee" | Out-Null
@'
COGNEE_BASE_URL="https://your-instance.cognee.ai"
COGNEE_API_KEY="ck_..."
'@ | Add-Content "$env:USERPROFILE\.cognee\.env"
```

Re-running any of these blocks is safe: when a key appears more than once, the **last value wins**, so pasting again with a new value updates the configuration. Editing the file directly (`nano ~/.cognee/.env`) works too. Changes apply on the next session launch. Plain shell `export`s in the launching terminal still take precedence over `~/.cognee/.env` — useful to override the shared config for one terminal. See [Managing the env file](#managing-the-env-file) for the file format and how to add, change, or remove variables later.

### Which mode wins, and how to switch

You can configure **both modes at once** — keep `COGNEE_BASE_URL` + `COGNEE_API_KEY` *and* `LLM_API_KEY` in the file together. The mode is then decided per terminal, by three rules in order:

1. **A `COGNEE_BACKEND` export wins.** `export COGNEE_BACKEND=local` (or `=cloud`) pins that terminal to that mode. Nothing else needs to change.
2. **Otherwise, cloud wins when configured.** If `COGNEE_BASE_URL` is set (in the file or the shell), the plugin connects to it.
3. **Otherwise, local.** With no URL anywhere, the plugin boots the local server.

So with both modes in `~/.cognee/.env`:

```bash
claude                          # → cloud (the configured URL routes)
COGNEE_BACKEND=local claude     # → local, this launch only
export COGNEE_BACKEND=local     # → local for every launch from this shell
```

Details worth knowing:

- **The switch is pinned.** `COGNEE_BACKEND=cloud` with no `COGNEE_BASE_URL` configured still counts as cloud: the plugin does **not** silently fall back to local, and the status line shows `✕ (missing_cognee_base_url)` so you know exactly what to fix.
- **To go local, use the switch — not `unset COGNEE_BASE_URL`.** Unsetting doesn't work: the env file re-injects the URL at the next launch. (Deleting the line from the file works, but that changes the default for *every* terminal.)
- The shared `COGNEE_BACKEND` flips both the Claude Code **and** Codex plugins in that terminal. To flip only one, use `COGNEE_CLAUDE_BACKEND` / `COGNEE_CODEX_BACKEND` — the plugin-specific name beats the shared one.
- Accepted values: `local` (aliases: `native`, `sdk`) and `cloud` (aliases: `http`, `api`, `server`). Anything else is ignored.
- `COGNEE_BACKEND` can also live in `~/.cognee/.env` to make a mode the durable default; a shell export still overrides it per terminal.
- Not sure what a terminal resolved? The status line's mode field shows it live, and `doctor.py` prints the decision with its cause, e.g. `Mode: Local — forced by COGNEE_BACKEND=local`.

Then launch `claude`. All setup happens in the `SessionStart` hook, which fires once per fresh launch — so with the shell install above, the first launch connects memory with no extra steps.

If you instead installed **from inside the chat** with the `/plugin` slash commands, you must **restart Claude Code** (start a new session) before memory connects: `/reload-plugins` makes the skills and agents available in the current session but does not run `SessionStart`. On a first-run marketplace install the marketplace is also fetched asynchronously, so `SessionStart` may not fire that session even with a reload. Either way, make sure your configuration is in `~/.cognee/.env` (or exported in the shell you launch from).

On startup you should see a "Cognee Memory Connected" system message.

## Auth

The integration authenticates with **one principal** (one API key, one user), and —
on servers that support it — a **plugin identity** derived from that principal: a
dedicated agent sub-user with its own labeled API key, provisioned via
`POST /api/v1/integrations/plugins/claude-code/provision`. Running under a plugin
identity lets the cognee dashboard attribute sessions, traces and datasets to this
plugin; datasets the plugin creates are automatically shared with your user.

Key resolution order for data-plane traffic:
1. `~/.cognee-plugin/claude-code/agent_key.json` (the provisioned plugin identity)
2. `COGNEE_API_KEY` env var
3. `~/.cognee-plugin/api_key.json` (cached from a previous mint)
4. Auto-mint from the default local user (local mode only), then cache to `api_key.json`

Provisioning policy:
- `COGNEE_PLUGIN_IDENTITY` selects the identity policy:
  - `auto` (default) — an identity **in service of shared agent memory** (below). When
    shared memory is on, session start provisions one (never revoking a key
    another machine holds — see "Keys and multiple machines" below), wires the shared role, and pins the canonical dataset; if that
    wiring cannot be done (older server, not the tenant owner, tenant-less user who already
    owns data) the plugin stays on the principal key and says why in `cognee-doctor`. With
    shared memory off it stays on the principal.
  - `true` — explicit identity: provisioning is required and never falls back to the owner.
    A server that does not add plugin keys per machine, an identity at its key limit, a
    cached credential bound to another principal, or rejected credentials that cannot be
    replaced stop with an error instead of revoking keys or silently using the owner's
    authority.
  - `false` — principal mode; a cached identity is ignored.
- A cached credential is bound to its server and principal. A credential that belongs to
  another account is never used.
- **Keys and multiple machines.** Every machine holds its own key for the plugin's agent.
  The plugin provisions only against a cognee server whose provision route adds keys and
  never revokes one (it advertises `x-cognee-additive-plugin-keys`; cognee#6113). On older
  servers, where provisioning would log every other machine out, the plugin runs as the
  principal.
  - A new machine never logs out another. When the agent is full, the server prunes keys
    unused for 30 days (24 hours if never used) to make room.
  - A key the server rejects (401: revoked from the dashboard, or pruned) is replaced in the
    same session start. A refused registration (403) never discards a working key.
  - A full agent (10 keys in use) makes the plugin run as the principal. Every session start
    then warns about it, and the doctor's Memory Sharing line names the key limit, until
    this machine gets its own key. Free a slot with the `cognee-keys` skill: it lists the
    agent's keys most recently used first (this machine's marked), and revokes the one you
    choose (`scripts/plugin-keys.py list` / `revoke <id>`; `--all` covers every plugin
    agent of your user).
- Use dataset UUIDs for shared write targets. Dataset switching checks effective write
  permissions. Set `COGNEE_PLUGIN_READ_DATASET_IDS` to a JSON array of allowed UUIDs for
  graph recall across datasets you granted yourself; it takes precedence over the datasets
  shared memory resolved, and session history stays scoped to its own dataset.

### Shared agent memory

A plugin identity is its own cognee user, and grants only flow child→parent: your user
sees what the agent writes, but the agent sees nothing your user (or another plugin's
agent) owns. Left alone, that would silo memory per plugin — Claude Code could not recall
what Codex stored. **Shared agent memory, on by default, makes every plugin agent of
your user share one memory:**

- Session start ensures your user owns a tenant (one is created for a fresh, tenant-less
  install) and a `cognee-agent` role in it, adds the agent to both, and grants the role
  read+write on your datasets. Grants are backfilled on every session start and every
  ~60 s by the idle watcher, so a dataset another plugin creates becomes visible here
  without a restart.
- The launch's dataset is a **canonical, user-owned dataset addressed by UUID** (the
  launch record's `dataset_id` for writes, `dataset_ids` for recall — including any
  same-named per-agent copies from before). Every hook and skill addresses it that way;
  a plain name would only resolve among datasets the agent itself owns.
- All tenant/role/grant calls run as your user, never as the agent — the server only
  lets the tenant owner manage roles, so an agent key cannot widen its own access.

Turn it off with `"shared_agent_memory": false` in `config.json` or
`COGNEE_SHARED_AGENT_MEMORY=false` for separated, per-plugin memory (name-addressed,
agent-owned datasets). Opting out removes the agent from the shared role — it can no
longer read or write your datasets — and starts it on a private dataset; it does not move
data, so what it shared before stays in your user's dataset. Re-enabling puts the agent
back into the same role and dataset. `cognee-doctor` shows the current state under
**Memory Sharing**.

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
`COGNEE_PLUGIN_IDENTITY=false` makes the sharing setting irrelevant. `cognee-doctor` reports the
resulting state under **API Key Source** and **Memory Sharing**.

## Mode selection rules

At startup (`SessionStart`):
- `COGNEE_BACKEND` (or `COGNEE_CLAUDE_BACKEND`) exported → that mode, pinned — see [Which mode wins](#which-mode-wins-and-how-to-switch)
- otherwise `COGNEE_BASE_URL` set → `managed_endpoint`, either local, or on Cognee Cloud (API key needed in cloud case)
- otherwise → `integration_local` (local API bootstrap)

A forced-local switch also scrubs `COGNEE_BASE_URL`/`COGNEE_API_KEY` from the process environment, so the per-prompt recall/remember calls and every spawned worker resolve the same local endpoint — not just `SessionStart`. A forced-cloud switch with no URL configured never boots the local server; the connection attempt fails visibly instead (status line + doctor).

**Self-hosted deployments on loopback:** when the configured URL is a loopback address (`127.0.0.1`, `localhost`) and the server is down at session start, the plugin normally boots its embedded local server on that port. If the URL actually belongs to an externally managed deployment (docker compose stack, systemd service), set `COGNEE_MANAGED_ENDPOINT=true`: an outage then makes `SessionStart` report **Cognee Memory OFFLINE** loudly instead of silently booting an unrelated fallback instance over the deployment's port.

At hook runtime:
- hooks resolve the endpoint through runtime endpoint auth (env + `api_key.json`), not only config intent
- every hook talks to that endpoint over HTTP; there is no in-process (SDK) fallback

The hooks emit `mode_decision` logs with `mode` (always `http`), `service_url`, `url_source`, `key_source`, `api_key_present`.

## Sessions

Each terminal launch maintains a small map file:

```
~/.cognee-plugin/claude-code/sessions/<host_session_id>.json
  → { "conn_uuid": "...", "session_id": "...", "host_key": "..." }
```

- **`session_id`** — which Cognee session this terminal writes to and recalls from. Fixed at launch.
- **`conn_uuid`** — per-launch liveness handle used for agent registration and server shutdown counting.

By default a new `session_id` is generated each launch. Set `COGNEE_SESSION_ID` to resume a specific session:

```bash
export COGNEE_SESSION_ID="my-project"
```

Two terminals can deliberately share a session by setting the same `COGNEE_SESSION_ID`.

## Dataset

All writes go to a single dataset, the active one. By default both the Claude Code and Codex plugins use `agent_sessions`, so memory is shared across both integrations automatically.

Set a custom dataset at launch:

```bash
export COGNEE_PLUGIN_DATASET="my-project-memory"
```

`COGNEE_PLUGIN_DATASET` seeds the dataset at launch, and saves go to the active dataset. It does
not restrict recall: recall is auto (the server picks the dataset when it can) unless
`COGNEE_PLUGIN_RECALL_MODE=pinned` or a choice made in the session says otherwise (see
[Auto recall and restricting it to one dataset](#auto-recall-and-restricting-it-to-one-dataset)).
`auto` is reserved: `COGNEE_PLUGIN_DATASET=auto` means the default dataset.
Data added outside of Claude to the dataset (via SDK or the server for example) is visible in Claude via the Cognee plugin.

### Switching datasets mid-session

Run `/cognee-memory:cognee-switch-datasets` (optionally with a dataset name) to move the
running session to another dataset. Without a name it lists the datasets you can write to —
those owned by the principal behind your API key; datasets you can only read are counted but
never offered — and asks you to pick one. A name that is not listed is created for you.

A Cognee session never spans two datasets, so the switch:

1. syncs the current session into its dataset (aborts if that fails — nothing changes);
2. registers a **new** Cognee session on the chosen dataset under a fresh connection handle,
   then releases the old handle (register-then-unregister, so a local agent-mode server never
   sees zero connections);
3. repoints this launch's record so every hook, the shell wrappers, the idle/exit watchers and
   the status line follow it.

With the hooks module loaded there are two faster ways to the same switch, neither of
which spends a model turn: `/cognee-dataset <name>` runs it from the prompt (alone, it
lists the datasets you can write to), and the dataset name in the status row above
the prompt is a picker that switches on pick. Both run the same script and a toast
reports the outcome. See [Dataset picker and tools](#dataset-picker-and-tools).

The choice lives in the launch record (`~/.cognee-plugin/claude-code/sessions/<host id>.json`),
so it survives `--resume` and beats the shell's `COGNEE_PLUGIN_DATASET` (and a pinned
`COGNEE_SESSION_ID`) for the rest of the launch. Retired sessions stay in the record's `touched`
list and the session-end sync covers them again as a safety net. A switch never waits for the
session it leaves to sync: it starts that sync in the background (in cloud mode, a request the
cloud worker submits in its own time) and moves on. The script behind the skill is
`scripts/switch-dataset.py` (`--list [--json]`, `<name> [--json]`, `pin [--json]`,
`auto [--json]`, `--session-key <host id>` when several launches share a directory). Every
`--json` result carries `message`, one or two sentences for the user; the text output prints the
same sentences.

### Auto recall and restricting it to one dataset

Saves always go to the active dataset, but **recall is auto by default**: the graph recall on each
prompt (and a `cognee-search` that names no dataset) sends no dataset, and the server picks the
readable dataset(s) most likely to hold the answer (dataset routing). Routing needs a cognee 1.6.6
server; an older one searches every readable dataset. Routing is best effort: when the server
cannot narrow the query it searches every
readable dataset instead. That happens with backend access control off, fewer than two readable
datasets, nothing close enough to the query, or a vector database without routing support; a
dataset that has not been through `improve` on 1.6.6 yet has no routing index and is always
searched, and when the picked dataset returns nothing the server widens to the rest. Pin a dataset
to keep recall on one.

Switching to a dataset **restricts recall to it**, `pin` restricts it to the active dataset, and
`auto` lifts the restriction. `pin` and `auto` leave saves where they are and start no new
session:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/switch-dataset.py" <dataset>   # saves go there, recall restricted to it
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/switch-dataset.py" pin         # recall restricted to the active dataset
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/switch-dataset.py" auto        # let the server pick the dataset for recall again
```

`COGNEE_PLUGIN_RECALL_MODE` (exported or in `~/.cognee/.env`) sets the mode every session starts
in: `auto` (the default) or `pinned` (recall restricted to the session's dataset, reason
`configured_pin`). Any other value means `auto`. `COGNEE_PLUGIN_DATASET` only names the dataset:
it no longer restricts recall, so set `COGNEE_PLUGIN_RECALL_MODE=pinned` to keep recall on a
configured dataset. Session start says so once per machine and dataset, in the message you see,
when a non-default `COGNEE_PLUGIN_DATASET` is configured, `COGNEE_PLUGIN_RECALL_MODE` was never
set and the session has not pinned recall itself.

The choice made in a session is stored in the launch record (`recall_pinned`) and wins over the
configured mode for that session: `auto` gives auto recall even under `pinned`, and `pin` or a
switch restricts recall even under `auto`. A session switched before this release stays
restricted. `auto` is reserved: no dataset can be named so. `pin` names the action, so a dataset
called `pin` is switched to by its id. A `COGNEE_PLUGIN_READ_DATASET_IDS`
read set restricts recall too, and `auto` cannot lift it. These always keep their explicit dataset: session history and
guidance (bound to the active dataset), the code lane (this repository's code dataset) and a
`COGNEE_PLUGIN_READ_DATASET_IDS` read set. Shared agent memory's dataset ids are dropped with the
dataset under auto recall and kept when it is restricted. When the server is unreachable,
`cognee-search` falls back to the local `cognee-cli`, which sends no dataset under auto recall and
the active dataset when recall is restricted.

### Searching one dataset without switching

A one-off, graph-only search of one named dataset leaves the active dataset, the Cognee session and
the recall mode as they are:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/list-datasets.py" --others   # the candidates
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-search.sh" "<query>" 10 --graph --dataset-id <uuid> --user-picked
```

While recall is restricted (a picked or pinned dataset, or a read set), the wrapper searches
another dataset only with `--user-picked`, which marks it as your choice: a dataset you named
or picked when the agent asked. Without the flag it refuses and says how to ask. The `search`
tool takes the same mark as `user_picked: true`. Under auto recall the flag is not needed.

Every search reads the knowledge graph (or, with `--code`, a repository's code graph); the
session cache is written, never searched. The session id is bound to the active dataset, so the
wrapper drops it for any other dataset; the active dataset named by hand keeps it. Datasets are
addressed by UUID because a name only resolves among the datasets your identity owns.

## Coding memory (on by default)

Coding memory is the plugin's default mode, built for the server's coding distillation
(`DISTILLATION_MODE=coding`, cognee PR #6568). `COGNEE_CODING_MEMORY=false` (in the
environment or `~/.cognee/.env`) turns it off and restores per-call capture and per-prompt
recall; with it off, nothing below applies.

**Nothing is written while the agent works; memory is read.** What is on and off during
a session:

| During the session | Coding mode |
|---|---|
| Lessons at session start | on: up to ten |
| Recall on every prompt, with the prompt's lessons | on, as outside coding mode (the first prompt gets the lessons block instead) |
| File context on `Read` | on, as outside coding mode (`COGNEE_FILE_CONTEXT`) |
| Automatic code review after a commit, a push or `gh pr create` | on ([below](#automatic-review)); `COGNEE_AUTO_REVIEW=false` turns it off. It fails when the change breaks a rule the repository declares; `COGNEE_AUTO_REVIEW_FAIL_ON=none` makes it report only |
| Import of the repository's memory files at session start | on, in the background, when they changed ([below](#importing-memory-files)); `COGNEE_MEMORY_FILES=off` turns it off |
| Trace per tool call | off: the end-of-request capture sends every call, and capturing both would store each call twice |
| `improve` every 150 entries | off: it counts per-call entries; `improve` runs at session end and once a day |
| `improve` when a request is worth learning from | off unless `COGNEE_LEARNING_JUDGE=on` ([below](#learning-from-a-request-right-away)) |
| Pre-compact anchor | off: it is built from the per-call session entries, and it runs an `improve` |
| Session-start steer and recap | off: the lessons list is what session start says |
| Code-graph indexing at session start | off; a request that edited an indexed repository re-indexes it at its end |

In cloud mode Cognee still turns Claude's native auto memory off, as outside coding mode; set
`COGNEE_DISABLE_AUTO_MEMORY=false` to keep it.

**Lessons at session start.** SessionStart lists up to ten of the project's lessons, for
the model (the hook's context) and for you (the session-start message): the newest
`test-baseline`, the two newest pitfalls, then the newest lessons, each with its date, commit
and what changed since. The lessons and the open items below come from one request, in at
most three seconds ([how they are read](#how-lessons-and-open-items-are-read)); when the server
does not answer in time there is no list and one line in `hook.log`. A resumed session is not
given the list again.

**Open items across sessions.** After the lessons, SessionStart lists what earlier sessions
of the project left open, newest first:

```
Open items from earlier sessions in this project (Cognee worklist), 2:
- Fix the stale restock_report docstring (open since the session of 2026-11-28)
- Merge add-restock-report into main (open since the session of 2026-11-27)
```

The server keeps this list, the plugin only reads it. When the server summarises a session
it records the items that session left open, and it is shown the project's open items and
decides which of them the session finished or dropped. An item stays on the list until a
later session's summary closes it, however many sessions that takes. The plugin prints
every item that was opened and never closed; the list arrives with the lessons, in the same
request. Items that do not fit 1,800 characters are
counted, not listed. This needs a server that advertises `session_worklist_v1` in
`/health`; on an older server there is no list.

<a id="how-lessons-and-open-items-are-read"></a>
**How lessons and open items are read.** A server that lists `coding_memory_v1` in `/health`
returns a project's lessons (with their text), its open items and a `revision` in one request
(`POST /api/v1/datasets/coding-memory`, for the session's dataset and project). The plugin keeps
the last answer of each server, dataset and project in
`~/.cognee-plugin/claude-code/coding/read/`. SessionStart, every prompt and the background warm
make one such request each, sending the kept `revision`; when nothing changed the server
answers `unchanged` and the kept answer is used. A file read makes no request: it uses the
answer the session already read (a session that has read none yet, because its start failed and
no prompt came first, makes the one request then). No lesson text is downloaded separately. A
lesson belongs to the project its stored row names; a lesson stored without a project is no
longer shown in every project. A failed request shows nothing and writes one
`coding_read_failed` line to `hook.log`; it is not retried another way. The capability is read
from `/health` once an hour per server.

A server without `coding_memory_v1` is read as before: the plugin pages through the dataset
listing (1,000 documents per request), picks the lesson and summary rows by their metadata and
downloads each lesson's text once into `~/.cognee-plugin/claude-code/coding/lessons/`, filled in
the background at session start; there the session-start list and a file's lessons use only
lessons already in that cache. With a `coding_memory_v1` server that directory is no longer
read or written. Files already in it are left in place; you can delete the directory.

**Recall and lessons on every prompt.** A prompt that gets no lessons block is recalled for
exactly as outside coding mode (same requests, deadline and injection budget), and gets a
`Lessons for this prompt` list above the recall: at most five lessons, most relevant first.
A lesson is relevant when the server's lesson recall for the prompt returns it (the recall
and ranking the block uses) and it shares a word with the prompt: a word of three or more
letters that is not a stopword, from the lesson's statement, files, stamped symbols or state
key, where two words that start with the same five letters count as one. The second
condition is there because the recall returns its nearest lessons at any distance and gives
no score. A prompt with no relevant lesson gets no list. A lesson is printed in full once per
session (the session-start list and the block count); when it is relevant again it is one
line, its first sentence cut to 100 characters and `(shown earlier)`. A compaction or `/clear`
starts over. When the budget cannot hold every line the header says how many were left out
(`lessons 3 (2 left out to fit)`). Lesson documents never appear a second time among the
recalled passages.

**Each request is sent once, at its end.** The `Stop` hook (`send-unit.py`) reads the
transcript and queues:

- every tool call not sent yet, as a `trace` entry: failed calls, reads and `ls` included,
  with the same byte caps as per-call capture. Only `COGNEE_CAPTURE_TOOLS` and the plugin's own
  commands are filtered out, and everything is redacted. Subagent calls come from the session's `subagents/` transcripts.
- one `qa` entry: the request, the final message (at most 8,000 bytes) and the context
  `{"cwd", "transcript_path", "date", "start_commit", "end_commit", "branch"}`.

Each entry carries the time of its event (`time`; `prompt_time` on the QA entry), and the server
pairs calls to requests by time. Calls are remembered by id, so when the agent stops twice for
one request (a background task finished, a stop hook made it continue) the second `Stop` sends
only the new calls, with a QA entry marked as a continuation. Entries go through the existing
queue (the cloud spool in cloud mode, the replay buffer otherwise), so nothing is lost while the server is
down. `improve` runs at session end (after the queue is drained) and once a day in long sessions
(`COGNEE_IMPROVE_COOLDOWN`); with `COGNEE_LEARNING_JUDGE=on` also after a request the server's judge
finds worth learning from ([below](#learning-from-a-request-right-away)). A slow server is waited out after the session ends: the detached
final sync goes on draining for as long as each pass delivers something. A queue it still had
to leave (the server was unreachable, or refused the writes) is logged as `delivery_gave_up`,
stays counted as "awaiting replay" in the prompt header, and is delivered and improved by a
background worker at the next session start on the same server.

**A server that stays down is retried for five minutes.** While a local server does not
answer, each write hook checks it again (at most every ten seconds) and buffers the entry.
After five minutes without an answer the session stops checking: hooks buffer at once and
wait on nothing, and one `delivery_retry_stopped` line is logged. Nothing buffered is
dropped. The next session start tries the server again. `COGNEE_DELIVERY_RETRY_SECONDS`
changes the five minutes.

**One memory block per session.** The first prompt of a session that got no list at session
start, and the first one after a compaction, gets a block of about 2,000 characters instead
of a recall:

```
Project memory (Cognee), learned from 4 earlier sessions in the agent_sessions dataset. Check it before exploring: …
Lessons:
- All 212 unit tests pass; run them with `uv run pytest -q`. (session 2026-11-03, commit 1a2b3c4)
- Edit on an unchanged string fails with "No changes to make" → use: rewrite the file with a script. (seen in 2 sessions) (session 2026-11-02, commit 9f8e7d6; app.py changed since)
Recent commits (newest first):
- 5d6e7f8 (2026-11-04): src/app.py, tests/test_app.py (+40/−12 lines)
```

It holds the newest `test-baseline`, the two newest pitfalls, then the lessons recalled for the
request: 1,500 characters of whole lessons not counting their git tags (at most 1,800 with them), newest per state key,
without duplicates. Each lesson
is tagged with its session's date and commit and the files it names that changed or no longer
exist since (read-only git; no tag for an unknown commit or outside git). A lesson that carries
symbol stamps (below) is tagged by them instead: it names the stamped symbols that changed,
moved or are gone (markers below), and a change elsewhere in the same file leaves it untagged. Only this
repository's lessons are used (`project_node_sets`); they are read as described under
[how lessons and open items are read](#how-lessons-and-open-items-are-read). A session without lessons gets no block.

**Symbol stamps.** In a repository indexed by path, the QA entry's context also carries
`symbols`: the functions, methods and classes the request's `Edit`, `MultiEdit` and `Write`
calls changed, from the server's `locate` code operation. A stamp is enola's own: the symbol's
`id`, `repo`, `file`, `name`, `kind`, `symbol_kind`, and the hashes `body_hash`, `inner_hash`
(the code after the signature) and `decl_hash` when the server has them. The
line ranges come from the calls' own inputs (where the new text sits in the file when the
request ends), so a deletion, an edit a later edit replaced and a change made through the shell
add none. Before asking, the plugin re-indexes the repository if the working tree changed and
waits for it, so the hashes are those of the edited code; the whole step has 20 seconds. The
server stores the stamps on the request's lessons, and the memory block compares the stamps of
the lessons it shows with the code graph in one call. The comparison reads the graph as last
indexed. The server answers what became of each stamped symbol, and the tag says it:

| Marker in the tag | Meaning |
|---|---|
| `restock_report moved to inventory/reports.py` | Same code under the same name in another file (or, in the same file, under the full name shown). |
| `restock_report signature changed` | Rewritten; the code after the signature is the same. |
| `restock_report body changed` | Rewritten; the code after the signature differs. |
| `restock_report changed since` | Rewritten; the stamp has no `inner_hash` to tell signature from body. |
| `restock_report ambiguous now` | Cannot be tied to one symbol (for example copied to two places and the original deleted). |
| `restock_report no longer exists` | Not in the graph and not found elsewhere. |

A marker names two symbols and counts the rest (`+1 more`). A symbol that is unchanged, or whose
stamp has no hash to compare, gets no marker. A lesson stored before stamps carried an `id` keeps
working: its stamp (`repo`, `file`, `name`, `kind`, `body_hash`) is sent as it is, so a move is
still found by the body hash, and a rewrite reads `changed since`. A server that answers no
statuses gives only `changed since` and `no longer exists`, where a moved symbol reads
`no longer exists`. On a server without `locate`, a repository that is not indexed by path, or any failure,
the request is sent without stamps and the lessons keep their file tags; `hook.log` gets one
`coding.symbol_stamps_skipped` or `coding.symbol_marks_skipped` line.

**Server.** Coding mode needs a cognee server with PR #6568. On an older one (no event-time
fields in `/openapi.json`), memory is off: nothing is captured or injected, and session start
says so. Coding mode sets `COGNEE_PROJECT_NODE_SET=auto` (the repository root) when it is not
already set: a plugin setting, applied in every hook, that tags the plugin's own writes on any
server. When the plugin starts the local server it also sets `DISTILLATION_MODE=coding` and
`AUTO_FEEDBACK=false`, each only when not already set; a local server shared with other plugins
then runs the coding distillation for them too. These two are server settings, so they reach only
a server the plugin starts: a local server that is already running keeps the mode it started with.
When that mode differs from the session's (a coding session on a server started without coding
mode, or the reverse), session start says so, with the server's pid and how to restart it; the
plugin never restarts a shared server itself. A server that runs `DISTILLATION_MODE=coding` lists `coding_distillation_v1` in the
`capabilities` of its `/health` reply, and a coding session that sees it there gets no note,
whoever started the server. Without it, the mode of a server the plugin did not start (a
local one with no pidfile record, a remote URL or a `COGNEE_MANAGED_ENDPOINT`) is unknown, so a
coding session is told to shut it down and restart the plugin, which then starts its own server in
coding mode; for a remote URL or managed endpoint, remove that setting first, or the plugin
reconnects to the same server. Cognee Cloud gives no such note. To keep a remote server, set
`DISTILLATION_MODE=coding` there. The coding distillation deletes
the lessons a newer one replaces, so the key needs `delete` on the dataset next to `write`. With
plugin agents (shared memory), the plugin grants that `delete` to its own agent, only on the
dataset it writes to; the shared role keeps read and write, so other agents get no delete. The
grant stays when coding mode is turned off.
`doctor` shows the server support, whether the running local server is in coding mode, and the
permission while coding mode is on.

**Failures.** Every step fails open: a slow, unreachable or keyless server costs the block or
delays the send, never the session. Events are logged as `coding.*` (see `EVENTS.md`); state is in
`~/.cognee-plugin/claude-code/coding/`.

### Learning from a request right away

`improve` runs at session end and once a day, so what a session learns reaches the next
session, not the rest of this one. A server that lists `learning_judge_v1` in the
`capabilities` of its `/health` reply has a cheaper question to ask first
(`POST /api/v1/improve/learning-judge`): do the session's turns since the last judgement
hold something worth a lesson? With `COGNEE_LEARNING_JUDGE=on` the plugin asks it after
each request and, when the answer is `learn`, runs `improve` for the session at once.

**Off by default.** The judge's `probability` is the model's own estimate of its answer;
nothing calibrates it, and an evaluation on six real sessions was inconclusive. Collect
evidence first with `observe`:

| `COGNEE_LEARNING_JUDGE` | What happens after each request |
|---|---|
| unset or `off` | nothing: no request, no process |
| `observe` | the judge is asked and its decision is logged; `improve` is never started |
| `on` | the judge is asked, and `learn` starts `improve` for the session |

Any other value is off, with one `learning_judge.failed` line. `COGNEE_LEARNING_JUDGE_THRESHOLD`
(0 to 1) is sent as the judge's `threshold`: it decides `learn` at that probability. Unset,
the server's own applies (`IMPROVE_LEARNING_JUDGE_THRESHOLD`, default 0.5).

**What is sent.** The session id and the dataset, and the threshold when set. No prompt,
answer or tool call: the server judges the turns it already holds from the end-of-request
capture.

**What it costs.** One small model call on the server for every request with something
new (about three seconds measured; a request with nothing new costs no model call), plus
one `improve` each time the judge says `learn` with the setting `on`. Both are paid by the
server's LLM, the one your local server is configured with.

**How a run goes.** A second `Stop` hook (`learning-judge.py`) hands the request to a
detached process and returns, so no hook waits on the judge. The process:

1. does nothing unless coding memory is on, the setting is `on` or `observe` and the server
   lists the capability (read from `/health` once an hour per server);
2. runs once per session at a time. A `Stop` that finds a run still going logs `running`
   and ends; the judge keeps its own position per session on the server, so the next run
   covers every turn since;
3. waits until this request has reached the server: `send-unit.py` has recorded its final
   message as sent and the session's replay buffer is empty. It checks four times a second
   for at most 60 seconds (the time the capture hook has). After that it asks nothing and
   logs `capture_not_seen` or `queue_not_drained` with the number of entries left; the
   next request's run covers these turns. A request whose final message is word for
   word an earlier one's already passes the first check, so it can be asked about before
   it is delivered and is then judged one request late;
4. asks the judge (a 60-second read timeout). A judgement that fails on the server is an
   HTTP 500 and leaves the judge's position, so the next run judges the same turns; a
   request that times out here may still complete there, and its decision is then not
   acted on;
5. on `learn` with the setting `on`, submits `improve` through the same path as every
   other improve (the replay buffer is drained, then one submit, logged as `improve_fired`
   with `trigger: judge`).

**Which limits apply to that improve.** `COGNEE_IMPROVE_COOLDOWN` does not: the once-a-day
limit exists because that `improve` runs whatever the session held, and here the judge is
the condition. Two others do:

- One `improve` per session at a time, as for every trigger: the server answers *busy*
  when it is already improving the session, which is logged (`outcome: busy`) and never
  retried. The run holds the session's judge lock until its improve request returns, so
  the judge never starts a second one itself.
- A gap between judge-triggered improves of one session,
  `COGNEE_LEARNING_JUDGE_IMPROVE_GAP` seconds (default `600`; `0` removes it). An improve
  request is given 420 seconds because extraction and distillation run inside it, and its
  cognify goes on in the background after it; ten minutes lets one finish before the next
  starts and allows at most six an hour in a session where every request is worth
  learning from. A `learn` inside the gap is logged (`outcome: held_back`) and counted in
  the session's `judge_held_back`. It is not carried over to a later request, and it is not
  lost: the session-end improve covers those turns. A *busy* or unreachable server
  submitted nothing and does not start the gap.

The session-end improve and the daily one are unchanged. A judge-triggered improve that
landed counts as the session's last improve, so the daily one is due a day after it.

**When the new lessons show.** Each prompt refreshes the project's lessons with the
revision of the answer it holds; after an improve stored a lesson the server returns the
new list, so the next prompt (and the file reads after it) uses it. No extra request is
made for this.

**Cloud mode is left out.** There the cloud worker owns every `improve`, with its own
queue and throttle, and the judge is not wired through it: the hook logs one
`learning_judge.skipped` line with `cloud_mode` and makes no request.

**Where to look.** `hook.log` has one `learning_judge.decided` line per judgement
(decision, probability, threshold, kinds, the model's one-sentence reason), one
`learning_judge.signals` line with the judge's exact counts, and
`learning_judge.improve`, `.skipped` and `.failed` lines (see `EVENTS.md`). The reason is
about your own session and stays in that local log. The server keeps each judgement too
(`GET /api/v1/activity/pipeline-runs?session_id=...`). The session's counters
`judge_learn`, `judge_skip`, `judge_improves` and `judge_held_back` are in
`sessions/<host id>/stats.json` and, as numbers only, in the [telemetry](#telemetry) event.

### Importing memory files

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-import-memory.sh" [--dry-run] [--no-llm] [--include-user-memory] [--json] [<file>...]
```

A repository already holds memory written by hand. The import sends those files to the
server, which stores each statement (a bullet, a numbered item, a paragraph) as one coding
lesson of the project, anchors it to the files and symbols it is about and stamps it with
their current version (`POST /api/v1/datasets/memory-files`). The lessons live in the
session's dataset and project scope, so they are read like distilled lessons: at session
start, with a prompt, with a file; and a lesson whose stamped symbol changed is marked. The
`cognee-import-memory` skill runs it on request ("import my CLAUDE.md into Cognee", "which of
my project notes are out of date?").

**Which files.** Found without naming them:

| Where | Files |
|---|---|
| The repository root and every subdirectory (`shop/pricing/AGENTS.md` governs `shop/pricing`) | `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `GEMINI.md`, `.cursorrules`, `.cursor/rules/*.mdc` |
| The repository root only | `.github/copilot-instructions.md`, `MEMORY.md`, `docs/MEMORY.md`, every `*.md` under `memory/`, `docs/memory/` and `.claude/memory/` |
| With `--include-user-memory` only | your own Claude Code auto-memory of the project, `~/.claude/projects/<project>/memory/*.md` (`<project>` is the path of the repository's main working tree with every character that is not a letter or digit as `-`) |

Left out, and named under **Not sent** in the report: a file git ignores is not found at all
(the list is `git ls-files` plus untracked files that are not ignored, so a `CLAUDE.local.md`
in `.gitignore` stays local); a sensitive path (`.env`, key and credential files,
`secrets.*`, `credentials.*` and `COGNEE_CAPTURE_DENY_PATHS`); a symlink that leaves the
repository; a file that is not UTF-8 text. Files named on the command line are the whole
import: whatever their name, ignored by git or not, but inside the repository and not
sensitive. There is no size cap.

**What is sent.** One request: each file's path relative to the repository root and its
text after the plugin's redaction (credentials, keys, connection strings, `<private>` spans;
the report counts what was replaced), the repository's dataset and project scope, and the name
of the checkout's code dataset and repository when it is indexed by path. The server has no
size limit on the route, so the files are not split over several requests (it would be
safe: the server removes a lesson only for a file present in the request). A file deleted
since the last import here is sent empty, which removes its lessons.

**Dataset and project scope.** They are those of the repository whose files are imported,
never those of whichever session the command happens to find. A session lends its own (the
launch's dataset, a `switch-dataset.py` choice included, and the project node set pinned for
it at SessionStart) only when it works in this repository: its working directory's git root
is the repository's root. With no session, or one started in another directory, the import
uses what a new session started in the repository would get: the configured dataset
(`COGNEE_PLUGIN_DATASET`, else `agent_sessions`) and the project tag of the repository root
under `COGNEE_PROJECT_NODE_SET` (coding mode defaults it to `auto`:
`project-<directory>-<hash of the root path>`; `off` gives no scope). The automatic import
follows the same rule with the session that started it.

**Stamps.** With the checkout indexed by path (`cognee-index-repo.sh <path>`), the code graph
is first brought up to the working tree, as a review does, and each lesson is anchored
against it. Without an index the lessons are stored unstamped, the report says so, and
indexing and importing again replaces them with stamped ones.

**The report** lists, per file, what was found, stored, replaced, relocated, unchanged,
removed and dropped; then each stored or replaced lesson with its type and its anchors:

```text
Stored or replaced (3)
- [constraint] `RefundService.cancel()` never raises. (CLAUDE.md:9)
    -> shop/orders/refunds.RefundService.cancel (symbol, shop/orders/refunds.py): explicit_symbol "RefundService.cancel()", stamped
- [pitfall] Never call `cancel()` twice. (CLAUDE.md:10)
    not anchored to code
    AMBIGUOUS: cancel() names 2 symbols, none chosen: shop/orders/refunds.RefundService.cancel, shop/orders/service.OrderService.cancel
Not listed: 2 relocated (only the place in the file changed), 5 unchanged; --json lists every lesson.

Possibly out of date (3)
The files name code the code graph does not hold (every lesson, new or not):
- shop/pricing/legacy.py (path): no such file in the code graph
    CLAUDE.md:11: Refunds go through `OrderService.refund_order`, see `shop/pricing/legacy.py`.
```

An anchor says how it was found: `explicit_path` and `explicit_symbol` (the text names it),
`searched` (the text names no symbol; the server searched the code and its model chose),
`scope` (the directory the file governs). **Possibly out of date** lists every reference the
code graph does not hold, for all lessons, with the statement and its line: the memory file
names code that is not there. Then the lessons removed because their statement left the
file, the blocks that became no lesson with the reason, the totals, and whether the model
step ran. `--dry-run` sends nothing and lists the files with their sizes (statements are
counted by the server, which splits the files). `--no-llm` asks for no model call: types are
read from the wording and only explicit, unambiguous anchors are kept; switching it replaces
every lesson of the files. Exit status: `0` done, `1` bad arguments, `2` the import could not
be made (one line says why).

Importing again converges: an unchanged statement writes nothing and makes no model call.

**The automatic import.** In coding mode, SessionStart starts the same import in a detached
process, so the session never waits for it. It imports only when the discovered files, their
hashes or the checkout's code dataset differ from the last successful import of this server,
dataset, project scope and repository (kept in
`~/.cognee-plugin/claude-code/coding/memory-files/`; the hashes are written only after the
server accepted the import). It never includes `--include-user-memory`, prints nothing into
the session, and writes one `memory_files.imported` line with the totals to `hook.log` (or
`memory_files.import_skipped` / `memory_files.import_failed`); the lessons show up through
the usual reads at the next refresh. It keeps the model choice of the last manual import
(on, unless that said `--no-llm`). An import the server refused for good (HTTP 403: no delete
permission; HTTP 422) is not sent again until a file changes. `COGNEE_MEMORY_FILES=off` turns
the automatic import off and leaves the command working; `COGNEE_CAPTURE=false` turns it off
too, since it is automatic capture. Cloud mode follows the same rule as capture: on by
default, and the files then go to your Cognee Cloud instance.

**Server.** The route is newer than the plugin's other calls and `/health` advertises no
capability for it, so an older server is told by its own answer: a 404 `Not Found` or a 405
on the route. The import then prints one line (`needs a newer Cognee server`), and the
answer is remembered for an hour per server so the files are not sent to it again.
Removing or replacing a lesson needs `delete` on the dataset (403 otherwise, and nothing is
written); with plugin agents, coding mode already grants it to the plugin's own agent.

## Hooks

| Hook | Behavior |
|---|---|
| `SessionStart` | mode select, identity setup, dataset readiness, watcher bootstrap; in [coding memory](#coding-memory-on-by-default), a detached [import of the repository's memory files](#importing-memory-files) when they changed |
| `UserPromptSubmit` | dataset-scoped context lookup + async prompt staging |
| `PreToolUse` (`Read`) | [file-scoped context](#file-context-on-read): code-graph facts, lessons and [code-analysis findings](#findings-about-the-file) about the file about to be read, injected as `additionalContext`; the [read gate](#read-gate) refuses a repeated whole read of a large unchanged file |
| `PreToolUse` (`Edit`, `Write`, `MultiEdit`) | [rules before an edit](#rules-before-an-edit): the declared architecture rules that govern the file about to be edited, each with its reason, and the [code-analysis findings](#findings-about-the-file) about the code the edit changes, injected as `additionalContext`; it never blocks or changes the edit |
| `PostToolUse` | async trace write (off in coding memory); for `Bash` in coding memory, the gate of the [automatic review](#automatic-review) |
| `Stop` | assistant answer write + credits refresh; in [coding memory](#coding-memory-on-by-default), `send-unit.py` sends the request instead, and `learning-judge.py` starts the detached [learning-value judge](#learning-from-a-request-right-away) when `COGNEE_LEARNING_JUDGE` is `on` or `observe` |
| `PreCompact` | memory anchor build before compaction |
| `SessionEnd` | trigger detached final sync worker |

Claude-specific contracts are preserved:
- `hookSpecificOutput` payload format
- async hook behavior for write hooks

## Memory value

Ask “how did Cognee perform?” to use `cognee-report`, or run:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/_session_stats.py" --session <host-session-id> --days 7
```

Per-session counters live at `sessions/<host-session-id>/stats.json` under the
plugin state directory. They count recalls, turns with hits, injected and deduped
entries, entries cut to fit the budget (`entries_over_budget`), evidence the server
returned unavailable (`entries_unavailable`), characters, accepted saves, completed
improves, and delivered digest items.
“Digest items used” means supplied to context, not proven use in an answer. No prompt
or memory text is stored in this file.

Every prompt that reaches recall also appends one **recall receipt** to
`sessions/<host-session-id>/recall-receipts.jsonl` (created 0600). A receipt holds a
`receipt_id`, the time, a hash of the prompt (never the prompt), the Cognee session id,
the server's origin (scheme, host, port and path; no credentials or query), each
scope's outcome (`ok`, `timeout`, `error`, or `skipped_outage` / `skipped_breaker` /
`skipped_budget` when recall never reached the server), and one item per candidate
entry: its text hash, source, section, size in characters, rank, priority, evidence
`reference` when the server returned one, and the recorded `reason` — `injected`,
`already_in_context` (deduplicated against an earlier prompt), `over_budget`, or the
server's status for unavailable evidence. Receipts never contain recalled text. The
same `receipt_id` is on that prompt's `recall-audit.log` line and `context_lookup_*`
event. The file is not size-capped; the state sweep removes the session folder after
a week idle. `cognee-evidence.py explain` prints the newest receipt. A session-start notice summarizes the last
completed session for the same dataset/server. The status line shows cumulative
items injected during this session.

The seven-day counter total includes sessions started within that period. The report
skill also reads event timestamps for calendar-window metrics and latency. Old logs
may have clipped context, so exact `context_chars` is used where available.

## Memory preference

With the plugin active, Cognee is the **preferred** memory system: relevant memory is
auto-recalled into context on every `UserPromptSubmit` and writes are captured
automatically, so Claude consults Cognee first when answering. To reinforce this, the
`SessionStart` hook injects an `additionalContext` instruction telling Claude to treat
Cognee as authoritative and prefer the Cognee tools/skills over Claude Code's built-in
file memory (`MEMORY.md`).

In cloud mode, SessionStart sets `autoMemoryEnabled: false` in
`~/.claude/settings.json` when you have not chosen a value. An explicit `true` is
preserved and reported once. The change takes effect next session. Set
`COGNEE_DISABLE_AUTO_MEMORY=false` to restore the previous value the next time
SessionStart runs. The status-line cleanup also restores it when the plugin is
removed or disabled, provided its renderer still exists and runs, and when the plugin
next starts outside cloud mode. A later user choice is always preserved, including
removing the key. The file is edited in place: a symlinked `settings.json`, its
permissions and its indentation are kept. `cognee-doctor.sh` reports the setting
and ownership.
See [Claude Code's auto-memory settings](https://code.claude.com/docs/en/memory#enable-or-disable-auto-memory).

`COGNEE_PREFER_MEMORY=false` independently disables the memory preference instruction.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_PREFER_MEMORY` | `true` | Inject SessionStart steer asserting Cognee as the preferred memory |
| `COGNEE_PLUGIN_CITE_MEMORY` | `on` | Credit recalled memory in the answer; say on resume whether the chat was sent to long-term memory |

### Credit in the answer

When an answer uses recalled memory, the agent says so in one line at the end:

```
> Cognee memory: Maya's orders and support chat, from the live_context_support_agent_demo dataset
```

Claude Code draws that line under the answer with the Cognee mark in place of the label.

How it works:

- The recall hook marks every injected graph item with the dataset it came from:
  `[dataset live_context_support_agent_demo]`. With recall set to auto the server
  picks the dataset, and this mark is the only place the answer can learn which one.
  An item from a server that names no dataset, and every other item, says where it
  came from instead, e.g. `[agent trace, …]` or `[code graph]`.
- On turns where memory was injected, an instruction above it says how many memories
  Cognee found for this prompt and asks the agent to add the credit line only when the
  answer used a tagged item, and never for what it knows from CLAUDE.md, MEMORY.md, the
  code, or the conversation. The count is the items that survive the 9,000-char budget
  and the injection ledger; when none does, there is no instruction. The first credit
  in a session also says in a few words how it connects to the earlier work.
- The recall hook records the turn it injected memory on (`injected_turn` in the
  session's `credit.json`). The Stop hook reads only the answer's last line and logs a
  `memory_credit` event to `hook.log`: `injected` (this turn injected memory) and
  `credited` (the answer ends with the credit line). Only a credit on an injected turn
  is counted. It cannot tell which items the answer used. Nothing is sent anywhere.
- The credit state and the final-sync stored count live in the session's
  folder, `~/.cognee-plugin/claude-code/sessions/<session>/`, which the state sweep
  removes after a week idle.

**When you reopen a chat.** The session-end sync runs after the chat is closed, so its
outcome is shown when you resume the same chat:

```
🧠 This conversation was sent to Cognee's long-term memory when you left at 14:32.
🧠 This conversation wasn't saved to Cognee when you left at 14:32: the Cognee server was unreachable.
```

It is shown once per sync, in the terminal and to the agent, and only on resume: a new
chat, `/clear` or a compaction shows nothing. It says "sent", not "saved": the submit
runs in the background, and a sync the server skipped because another improve held the
dataset lock can't be told apart until the server fix for that lands (COG-6828).

Both are off with `COGNEE_PLUGIN_CITE_MEMORY=off`.

## Session sync and watchers

Session→graph sync runs through Cognee's session-aware `improve` endpoint: the server bridges the session from its own session cache (feedback weights, Q&A persist, compact trace-feedback persist, distillation, enrichment) instead of the plugin re-posting the full accumulated session text — which used to trigger a complete re-cognify of the whole transcript on every sync. There is no fallback: a server without session-aware improve (`/api/v1/improve` answering 404/405/422) is logged as `improve_unsupported` and the session is reported as not synced.

A background watcher runs for the lifetime of each launch. It runs the update and LLM-key checks at start, then wakes every `COGNEE_IDLE_POLL` seconds to refresh shared agent memory when due and to notice a stop. An automatic improve fires every `COGNEE_AUTO_IMPROVE_EVERY` stored tool calls/stops (`0` disables it).

That automatic trigger honours a **per-session cooldown**: after any successful improve of a session (auto, manual or final), no further auto improve runs for `COGNEE_IMPROVE_COOLDOWN` seconds, and none runs at all until at least one new prompt, tool call or answer has been stored since. The timestamp and turn count are persisted per session under `~/.cognee-plugin/claude-code/improve-state/`, so they survive across hook processes. (Until 1.4.4 the cooldown lived only in that process's memory and was reset on every respawn, so in practice an improve ran after every prompt.) The session-end final sync, the `/cognee-memory:cognee-sync` skill and the dataset-switch sync ignore the cooldown and always run. Leaving a chat syncs it once per exit that has something new: the two workers one exit can start (the `SessionEnd` hook and the exit watcher) share a marker keyed on the session and its running stored-item count, so a resumed chat that is left again after new turns syncs again, and an exit with nothing new is skipped. A final sync whose every attempt failed releases its marker, so the next exit retries.

A **failed** attempt arms the same window as a **backoff**: if the submit timed out, the server was unreachable, or the server answered *busy* (its per-session improve lock is held by another run), no automatic improve of that session runs again until `COGNEE_IMPROVE_COOLDOWN` seconds have passed. A busy answer is never retried by the plugin — the in-flight improve persists everything above the session's server-side watermark, and the next trigger covers whatever landed after it. (Until 1.5.3 only a success armed the cooldown, the plugin held its own per-session lock, and a busy answer was re-submitted every 15 seconds for up to ten minutes, each re-submit counted by the server as one more improve.)

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_IDLE_POLL` | `10` | Poll interval in seconds |
| `COGNEE_IMPROVE_COOLDOWN` | `86400` (24 h) | Minimum seconds between auto improves of one session; persisted per session |
| `COGNEE_CODING_MEMORY` | unset (on) | [coding memory](#coding-memory-on-by-default): capture once per request, lessons at session start and with every prompt; `false` turns it off |
| `COGNEE_MEMORY_FILES` | unset (on) | In coding mode, [import the repository's memory files](#importing-memory-files) (`CLAUDE.md`, `AGENTS.md`, ...) in the background at session start when they changed: their redacted text is sent to the server, which may call its LLM. `off` (or `false`) turns the automatic import off; `cognee-import-memory.sh` keeps working. `COGNEE_CAPTURE=false` turns it off too |
| `COGNEE_AUTO_REVIEW` | unset (on) | In coding mode, [review a change by itself](#automatic-review) after `git commit`, `git push` or `gh pr create` in a repository indexed by path; `false` turns it off |
| `COGNEE_AUTO_REVIEW_FAIL_ON` | unset (`constraints,layers,intent`) | What makes the [automatic review](#automatic-review) fail: a comma-separated list of enola explainers whose new findings are a regression. The default is the rules the repository declares (`enola/constraints/`, `enola-intent.yaml`). `none` turns failing off: the review then only reports |
| `COGNEE_AUTO_IMPROVE_EVERY` | `150` | Stored tool calls/stops between automatic improves (`0` disables) |
| `COGNEE_IMPROVE_SUBMIT_TIMEOUT` | `420` | Read timeout for the improve POST (agent-context extraction and distillation run inside the request) |
| `COGNEE_LEARNING_JUDGE` | unset (`off`) | In coding mode, [ask the server's learning-value judge](#learning-from-a-request-right-away) after each request: `observe` logs its decision, `on` also runs `improve` when it says `learn`. Local mode only; needs a server with `learning_judge_v1` |
| `COGNEE_LEARNING_JUDGE_THRESHOLD` | unset (the server's, `0.5`) | Probability from 0 to 1 at which the judge decides `learn` |
| `COGNEE_LEARNING_JUDGE_IMPROVE_GAP` | `600` | Minimum seconds between judge-triggered improves of one session (`0` removes the gap) |

Final sync on session end is triggered by the `SessionEnd` detached worker, with an exit watcher as fallback if the process exits without firing `SessionEnd`.

## Skills

Claude chooses a skill from your request in plain words. It matches against each skill's
`description` and its `when_to_use` example requests. You can also run any skill as a slash
command, such as `/cognee-memory:cognee-search <query>`.

| Skill | Example requests |
|---|---|
| `cognee-remember` | "remember that I prefer pytest over unittest", "save this to memory" |
| `cognee-search` | "search Cognee for the retry policy", "check research for vector indexes" (once, without switching) |
| `cognee-sync` | "sync this session to Cognee", "make what we just did searchable" |
| `cognee-handoff` | "write a handoff", "I'm done for today, save progress" |
| `cognee-forget` | "forget what we talked about tennis", "I pasted a secret, wipe it" |
| `cognee-switch-datasets` | "switch to research", "use project-alpha from now on" |
| `cognee-keys` | "list the Cognee keys", "revoke an old machine's key", "the agent is full of keys" |
| `cognee-code` | "index this repo", "what calls or uses process_payment?" |
| `cognee-architecture` | "explain the architecture of this repo", "where are the hotspots?", "review my change's impact before I merge" |
| `cognee-rules` | "propose architecture rules for this repo", "don't suggest that rule again" |
| `cognee-test-plan` | "what should I test for this change?", "which tests cover my change?" |
| `cognee-import-memory` | "import my CLAUDE.md into Cognee", "which of my project notes are out of date?" |
| `cognee-standup` | "prep my standup", "what did I work on yesterday?" |
| `cognee-digest` | "recap my week", "what did we ship and decide this week?" |
| `cognee-timeline` | "how did the retry policy evolve?", "when did we first discuss dataset switching?" |
| `cognee-report` | "evaluate Cognee", "is Cognee worth it?" |
| `cognee-how-it-works` | "what does this plugin send to the cloud?", "how do I turn off capture?" |

The standup, digest and timeline recaps are covered in
[Recaps](#recaps-standup-digest-timeline) below. [`evals/`](evals/README.md) holds a
`claude plugin eval` suite that checks this routing: two requests per skill, plus four
look-alike requests that should reach no Cognee skill.

With the hooks module loaded (Claude Code 2.1.287+), two more commands and two tools
join them: `/cognee-dataset [name]` and `/cognee-tour`, and the tools
`mcp__cognee-memory__search` and `mcp__cognee-memory__remember`, described under
[Dataset picker and tools](#dataset-picker-and-tools). The skills stay the path for the
judgement-heavy work (forget, sync, code indexing, the recaps) and for every Claude
Code that does not load mods.

## Recaps: standup, digest, timeline

Three skills answer "what did I work on?" from what the server already records —
no new server surface, no new hooks:

| Skill | Question | Default window |
|---|---|---|
| `cognee-standup` | what happened since yesterday, per project; what was left open | `24h` |
| `cognee-digest` | the week by day and project, most-edited files, every lesson the server distilled into the graph in that window | `7d` |
| `cognee-timeline <topic>` | how a topic evolved: dated `learned` (distilled lessons), `recorded` (raw graph context) and `asked` (prompts) events | `30d` |

All three run one wrapper, `scripts/cognee-recap.py`, which reads
`GET /api/v1/sessions` (+ `/{id}` for each session's last prompts, tool calls and
edited files). The digest's learnings are the dataset's lesson rows
(`GET /api/v1/datasets/{id}/data` + `/raw`: each distilled lesson is one row tagged
`session_learnings:<session id>` and stamped `created_at` when it was distilled), so
the count is exhaustive within the window and dated by the server's clock — no
search, no LLM call; the newest `--max-learnings` (40) are fetched and listed. The timeline seeds a context-only graph recall with the topic
and dates each passage by the end of the session it names (one detail call per
session not already in hand). It prints a deterministic Markdown skeleton; the skill tells
the model to summarise it and to treat it as recorded data, not instructions.

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cognee-recap.py" standup  --since yesterday
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cognee-recap.py" digest   --since week --projects cognee
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cognee-recap.py" timeline 'dataset switching' --since 2w --json
```

`--since` takes `24h`, `7d`, `2w`, `today`, `yesterday`, `week` (since Monday),
`month`, `all` or a date (a local calendar day); windows are by last activity.
`--projects` keeps sessions whose working directory matches; `--all-sessions` adds
sessions not from a coding agent (MCP clients, scheduled jobs); `--max-sessions` (25)
caps the detail fetches; `--max-learnings` (40, `0` = all) caps the graph learnings the
digest fetches (~0.5 s each on a local server, two in flight); `--json` returns the data. Sessions driven from a host without
prompt hooks (a Cursor terminal, a cron job) are attributed to the git root of the
files they edited (looked up only under the home directory and known working
directories) and described by their tool mix. The dataset is the launch record's (add
`--session-key <host session id>` when several launches share a directory), else the
plugin default. The data listing is newest-first, so the digest stops paging at the
first page older than the window. An unreachable server, an HTTP status (401/403:
check `COGNEE_API_KEY` / the plugin identity) or a refused identity is one stderr line
and exit 1.

## Remember (write) behavior

`cognee-remember` and the auto-capture hooks POST to the server's `/api/v1/remember`
and ask it to build the graph **in the background** (`run_in_background=true`), so the
write returns as soon as it's enqueued instead of blocking the turn on a synchronous
cognify. A synchronous build can take tens of seconds, exceed the client timeout, and be
misread as "server unreachable" — which then triggers a `cognee-cli` fallback that can
double-write. The graph populates shortly after the call, so a recall in the same breath
may not see the new entry yet.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_REMEMBER_BACKGROUND` | `true` | Build the graph in the background; set `false` for a synchronous, immediately-queryable write |

A write that *times out* is reported as "submitted; timed out waiting for confirmation"
and does **not** fall back to `cognee-cli` (the write likely landed — a fallback would
risk a duplicate). Only a genuine connection failure falls back.

## Code graph

Repositories can be indexed into a deterministic **code graph** (symbols, calls,
imports, endpoints, dependencies) via cognee's enola-backed pipeline. Indexing makes
**no LLM or embedding calls** — it is fast and costs no tokens. Requires a cognee
server >= 1.5.3.

Opening the agent inside a git repository indexes it automatically at session start
(background, never blocking the first prompt), and re-indexes it after any turn that
changed the working tree. Index one explicitly — a different repo, a git URL, or one
automation declined — with:

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-index-repo.sh" <repo-path-or-git-url> [--dataset <name>] [--index-vectors] [--wait <seconds>]
```

Query it with `cognee-search.sh ... --code` (see the `cognee-code` skill for the
operations: `query_facts`, `explore`, `traverse`, `find_path`, `impact_analysis`,
`delta`). Prompts that mention an identifier-shaped token inside an indexed repo also
get code facts injected automatically by the per-prompt recall hook.

Each indexed repository gets its own dataset, named
`codebase-<repo-name>-<digest>` where the digest identifies the indexed path.
Narrow datasets keep code searches fast, and the digest matters for
correctness: with cognee's default backend every dataset is a separate graph
database, and two checkouts sharing a basename (`~/work/a/service`,
`~/work/b/service`) landing in one database would let each re-index's
stale-node sweep delete the other's nodes. `--code` searches resolve the
dataset from the current checkout, so the generated name rarely needs typing.

Indexing writes enola's snapshot into the indexed repository itself, at
`<repo>/.enola/` (untracked). Add `.enola/` to the repository's `.gitignore` or
your global excludes; the plugin's change detection already ignores it, so the
indexer's own output never triggers a re-index. A repository that shares its dataset
with other repositories gets the cluster snapshot in `<repo>/.enola-<dataset id>/`
instead; change detection ignores those directories as well.

### Reviewing a change

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-review.sh" [<base-ref>] [--fail-on <explainers>] [--min-confidence <x>] [--max-spillover <n>] [--target <symbol-or-package>] [--author <name>] [--reviewer-window <commits>] [--report [<path>.md]]
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-review.sh" --stored
```

The server runs enola's `check` on the repository this checkout was indexed from and
grades what the working tree (uncommitted edits included) did to the architecture since
it left the base ref (default: the remote default branch). The report gives the status,
the new findings by explainer, the edges added and removed by kind, what was reached
outside the scope named with `--target`, and a prominent line when the change touches
the files that decide its own grade (`enola-intent.yaml`, `mcp-arch.yaml`,
`enola/constraints/`). Nothing counts as a regression until `--fail-on` or
`--max-spillover` says what should, and a `--fail-on` finding counts only when enola is
certain of it: pass `--min-confidence 0.8` to count heuristic findings such as
`dead-code` (the report says when findings fell below the floor). A regression says what
failed: how many of the failing findings break a rule the repository declares (the
`constraints`, `layers` and `intent` explainers), how many others, and the policy. The
plugin never runs enola itself.

Every review also asks enola who should review the change (`check --reviewers`). The
report ends with them when enola suggests any:

```
Suggested reviewers (authorship over the last 500 commits; never part of the verdict):
  - Bob: wrote 97% of layersgate/storage, Dave wrote 3%
```

enola suggests the owner of a module the change touched when the author of the change
wrote less than 5% of that module's recent commits. The author is git's `user.name` as the
server reads it for the repository (`--author` names another); an author with no commits
in the window gets no suggestion, and neither does a module with too few commits to have
an owner. Nothing is printed then. The suggestion comes from git history and never
changes the verdict.

After the verdict the report says **where to look**: at most five symbols, each with its
file, line and reason, the most depended-on first.

```
Where to look:
  1. inventory/pricing.compute_total (inventory/pricing.py:20): 7 symbol(s) depend on it (3 directly); changed by 1 fix commit(s) before
  2. inventory/pricing.store_total (inventory/pricing.py:38): new finding [dead-code]
```

A symbol is listed when something depends on it, a commit whose subject matches `fix`
changed it before the merge-base, a new finding names it, or the change removed it. The
symbols are the ones the diff since the merge-base touches; a changed symbol with none of
those reasons is not listed. Resolved findings and removed symbols follow when the verdict
has them, and with `--target` what the change reached outside it. The places come from the
server in one `review` code search that carries the diff, made after the verdict was
stored: the server reads the changed symbols, what depends on each (up to 3 hops) and the
verdict's findings off the stored code graph, and lists every place, most depended-on
first. The report shows five and counts the rest. Earlier fix commits are git history,
which the graph does not hold: one `touched` analysis, and a symbol only a fix points at
is listed after the server's places. The two calls share 60 seconds; one that fails or
runs out of time costs its part and a `Not available:` line, never the review. A name that
two files share is two symbols with their own counts; when other symbols of the repository
share a changed symbol's name, the graph holds no reference that could not be tied to one
of them, so the line says the count may be incomplete and a `Not available:` line names
the symbol. A server whose `review` search does not take a change gets one `Not
available:` line saying it needs a newer Cognee server. A working tree edited since the
last index is re-indexed first, so the symbols are those of the code under review. `--json` carries the pieces under `where_to_look`;
`--no-where` skips the section and its calls.

A place's dependents are grouped by **area**, a repository's first directory (`(root)` is
its top level), as enola's own `impact` groups them: `9 symbol(s) depend on it (2
directly) across 3 area(s): app 7, (root) 1, tests 1`. Four areas are named and the rest
counted. When the server reports any, a **Blind spots** section follows: what the code
graph did not see of the repository, so that an empty answer is not read as proof.

```
Blind spots (what the code graph did not see, so an empty answer is not proof):
  - shop: enola parsed 5 of 7 source file(s), 2 not (claimed by python, no facts emitted: 1; no extractor for .zig: 1)
  - shop: relations to a target the graph has no fact for (a package outside the repository, or code that was not parsed): 5 imports, 1 calls
  - native/fast.zig has no symbols in the graph because enola did not parse it: enola has no extractor for .zig files (1 in this repository).
```

The lines are the server's facts: enola's own account of the files it parsed, the
relations the load could not tie to one symbol, and each changed file that has no symbols
because it was not parsed. A changed file whose cause enola did not record is not guessed
at. Both need a server that reports them; an older one prints the report as before.

#### A report with diagrams

`--report` also writes the review as a Markdown file and prints its path
(`Report: <path>`). The file holds the report as printed and two diagrams the server
draws as Mermaid, which GitHub renders:

- the **change**: the changed symbols (those a test references, those none does, those a
  finding names), the symbols that depend on them one hop away, the test files and the
  endpoints, grouped by package, with the stored relations between them as arrows (dashed
  for a reference to a name several symbols carry);
- the **rules**: the components and rules the repository declares, a rule the stored
  verdict reports as violated drawn in red and labelled with the offending relation
  (`app/util.reload -> app/service.load via calls`).

The server bounds both pictures (40 nodes and 120 edges unless asked otherwise), so a
large change stays readable and under GitHub's limits. What the bound left out is counted
next to each picture and inside it (`+3 more in shop/app`, `Not drawn: 4 dependent(s)
more than 1 hop(s) from the change`). The plugin draws nothing itself.

Without a path the file goes to
`~/.cognee-plugin/claude-code/code-review/reports/review-<repository>-<head commit>.md`:
one file per repository and head commit, never inside the working tree. A path is the
argument after `--report` when it ends in `.md`. **Nothing is posted anywhere.** The file
ends with the command a person can run to post it on a pull request:

```bash
gh pr comment <n> --body-file <path>
```

The report says so when it is longer than GitHub accepts in one comment (65,536
characters). A server older than the diagrams gets the same file without them and one
line: `Diagrams: this Cognee server draws none for a review or a test plan; a newer
server does.` `--report` does not go with `--stored` or `--no-where`.

The server stores the verdict on the repository's code graph. After a review, the next
prompt in that repository reads the stored verdict once and, when it reports a
regression or changed rule files, puts a short block in front of the prompt's memory
context: once per stored verdict, within the injection budget, and at most two seconds
of waiting. A regression opens the block, and the line the user sees, with
`!! Cognee code review FAILED:`, followed by what failed and the failing findings (four
are listed, the rest counted); a broken rule is named by its id. Suggested reviewers are
one more line. `--stored` prints the stored verdict in full and says when the graph was
reloaded since.

#### Automatic review

In coding mode the same review runs by itself after the agent publishes or records a change.
A PostToolUse hook for Bash (`auto-review.py`, asynchronous) decides without an LLM and
without a request, and starts a detached review only when all of this holds:

1. `COGNEE_AUTO_REVIEW` is not `false` and coding memory is on.
2. The Bash call did not fail, and its command runs `git commit`, `git push` or
   `gh pr create`. The command line is parsed: `cd x && git commit`, `git -C path commit`,
   environment prefixes and chained commands count; the words inside a quoted string, a
   heredoc body, a comment, a command substitution or a `bash -c` script do not, and neither
   do `--dry-run` and `--help` runs, `git push --delete` or `gh pr merge`.
3. The directory the command ran in is inside a git repository indexed by path.
4. The server is not known to lack the analysis API (the cached answer; no request).
5. A base exists: the remote default branch, else the current branch's upstream.
6. The change holds code files (the extensions the code graph indexes): the commit's own
   files for `git commit`, the files since the merge-base for a push or a pull request. A
   commit of documentation or a lockfile is not reviewed.
7. No automatic review of this HEAD against this merge-base ran or is running.

Anything else is one `code_review.auto_skipped` line in `hook.log` with the reason. The
review calls the server like `cognee-review.sh <base> --fail-on constraints,layers,intent`
does. Those three explainers grade what the repository itself declares: the rules under
`enola/constraints/` (`constraints`) and the layer order and intent of `enola-intent.yaml`
(`layers`, `intent`). A change that breaks one of them is a regression, and the next
prompt says so first (`!! Cognee code review FAILED: ...`) and names the rule. Everything
enola infers (dead code, hotspots, a layer order nobody declared) is below its confidence
floor and is only reported, and a repository that declares nothing cannot fail.
`COGNEE_AUTO_REVIEW_FAIL_ON` replaces the list (for example `constraints,cycles`; the
server refuses a name enola does not know, and the review is then one
`code_review.auto_failed` line); `none` turns failing off. A failing review never blocks
or undoes the git command that triggered it: it is reported at the next prompt.

The review's "Where to look" lines and suggested reviewers are shown once at the
next prompt, in the same notice and also when the status is clean; a clean review with
neither shows nothing. It never delays the agent's turn, and every failure is one
line in `hook.log` (`code_review.auto_failed`). `code_review.auto_finished` carries the
policy (`fail_on`) and the number of failing findings (`failures`).

The automatic review also writes the report file `cognee-review.sh --report` writes, to
the default place, and posts nothing. A notice that is shown ends with one line naming it
(`Report with diagrams (Markdown, nothing was posted): <path>`), after one line on the
graph's blind spots when the server reported any (`Blind spots of the code graph: 1
changed file(s) not parsed (native/fast.zig); 2 source file(s) not parsed; 6 relation(s)
not resolved. The report lists them.`); the full list is in the report. The areas are on
the place lines. `code_review.auto_finished` says whether the file was written (`report`)
and whether the server draws diagrams (`diagrams`).

Reviews, the rule proposals and the test plan below need a local Cognee server with the code analysis
API (`POST /api/v1/code/analyze`, cognee 1.6.11 or later) and a repository indexed by
path. "Where to look", the rule proposals and the test plan also need the server's
`review` (with a change), `rule_proposals` and `test_plan` code operations, which are
newer than that route. On an older server, on Cognee Cloud, or for a repository indexed
from a git URL (the server then holds a shallow clone of pushed commits), the scripts
answer with one line that says so. The plugin's own local server is pinned to an earlier cognee, so
today this needs a newer server at `COGNEE_BASE_URL`, started with
`ACCEPT_LOCAL_FILE_PATH=true`.

### Proposing rules

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-rules.sh" list [--limit <n>] [--min-confidence <0..1>] [--min-support <n>]
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-rules.sh" accept <id> [--name <file-name>]
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-rules.sh" reject <id> [<id> ...]
```

`list` has the server mine candidate rules from the repository's snapshot (regularities
most facts follow, with their exceptions) and store them, reads them back ranked in one
`rule_proposals` code search, and has each candidate shown linted as a draft. A
candidate that fails lint is shown as failing, with the reason; none is dropped. With
coding memory on, the search carries the project's stored `constraint` and `convention`
lessons: the server annotates a candidate with those that mention the same files or
symbols, and annotated candidates come first. The server stores candidates for a code
dataset that holds one repository; for a dataset of several the script says so. `accept` writes the rule to `enola/constraints/<name>.yaml` in the working
tree: it commits nothing and sends nothing to the server. `reject` records the candidate
in `~/.cognee-plugin/claude-code/code-review/` and its id is sent with the next `list`, so
it is not proposed again. The
`cognee-rules` skill accepts or rejects only on your say-so.

### Test plan for a change

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-test-plan.sh" [<base-ref>] [--report [<path>.md]] [--json]
```

Prints what to test for the working tree (uncommitted edits included) against its
merge-base with the base ref (default: the remote default branch), without an LLM:

1. the changed symbols and, for each, the test files that reference it, nearest first
   (`directly`, or the number of hops);
2. the changed symbols no test file references within 6 hops;
3. the endpoints that reach the change, with the client call sites of each when the
   graph has them;
4. the flows through the change (a route, a `main`, a framework hook);
5. what to run first: every referencing test file once, nearest first.

Each changed symbol's dependents are grouped by area, as in a review (`10 dependent(s)
across 3 area(s): app 8, (root) 1, tests 1`), a line under the heading does the same for
the change as a whole (each dependent once), and a `Blind spots` section ends the plan
when the server reports any. `--report` writes the plan as a Markdown file with the
server's diagram of the change (see [A report with diagrams](#a-report-with-diagrams);
the default file is `test-plan-<repository>-<head commit>.md` in the same directory) and
prints its path; nothing is posted.

The script re-indexes a working tree edited since the last index (the graph's line
numbers are those of the last index), then sends the diff in one `test_plan` code search:
the server computes the plan from the stored code graph, with no enola run. What the graph
cannot say is a line under `Not determined`, never "no test": a changed symbol whose name
another symbol of the repository shares reads `tests not determined` (or `may be
incomplete` when some tests were found), and a route whose handler the graph does not
resolve, a graph without flows and a working tree that could not be re-indexed are named
there too. No list is cut. Changed files the graph has no symbol for (test files,
documents, configuration), each with the reason, and untracked files are listed and
counted. A test references code by
name, so a test that reaches it through a router, a subprocess or a browser is not seen:
"no test references it" is not "untested". The script runs no tests. `--json` prints the
plan as data, with the order under `run_first`. Exit status: `0` printed, `1` bad
arguments, `2` the plan could not be built (the one line says why).

### What the graph reflects: working tree vs. pushed commits

**The freshness model differs by where the server runs.** This is a property of the
architecture, not a limitation to work around — but it is worth knowing which one you
are using, because the output looks identical either way.

| Server | Indexed from | Graph reflects | Updated by |
|---|---|---|---|
| **Local** (default) | The repository path on this machine | Your working tree, **including uncommitted and untracked changes** | Every turn that changes a file |
| **Cloud / remote** | A git URL the server clones | The **last pushed commit** on the cloned branch | Pushing, then re-indexing |

A remote server cannot read your disk. It only ever sees code you have pushed, so a
local edit — however recent — is invisible to it until it lands on the remote. The
plugin therefore does not re-submit URL-indexed repositories after local edits: doing
so would re-pull the same commits and change nothing.

The practical consequence on cloud: if you refactor locally and ask about the old
symbol, the graph answers from the pushed state and the answer *looks* authoritative.
**Push before relying on code answers about work in progress**, or use a local server
for branches you are actively editing. `{"operation": "delta"}` reports what the last
index actually changed, which is the quickest way to confirm what the graph currently
knows.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_CODE_AUTOINDEX` | `auto` | `auto`: auto-index new repositories only when the server is local (code never leaves the machine) · `always`: also auto-index against a remote server · `off`: never auto-index new repositories (explicitly indexed ones still refresh) |

Automatic indexing skips directories that are not git repositories, hold no source
files, or exceed 3000 source files. Explicit indexing has no size cap.

### File context on Read

Every `Read` of a source file inside an indexed repository is preceded by a
`PreToolUse` hook (`file-context.py`) that hands the model what the code graph knows
about that file *before* the contents arrive — a map, so it can jump to the right line
instead of scrolling, and see which other files the read one leans on:

```
## Cognee: about base_config.py
Symbols in cognee/base_config.py (name:line):
  classes: BaseConfig:22
  functions: _tracing_explicitly_disabled:15 (private), get_base_config:168
  methods: BaseConfig.validate_personalization_knobs:60, BaseConfig.validate_paths:78, BaseConfig.to_dict:156
Calls out to: cognee/root_dir (ensure_absolute_path, get_absolute_path); cognee/shared/logging_utils (get_logger)
Imports: base64, cognee.modules.observability.observers, cognee.root_dir, ...
(Cognee file context — from the code graph; for callers or impact use `cognee-search.sh "<symbol>" --code`.)
```

With [coding memory](#coding-memory-on-by-default) on, the lessons earlier sessions left about the
file are printed with the map. A lesson belongs to a file when it names the file or
has a stamped symbol in it; its line opens with those symbols, so it reads against
the symbol list above it:

```
Lessons from earlier sessions about this file:
  - [restock_report] restock_report lists items below the threshold; its docstring is stale. (session 2026-11-28, commit fdd16f4; inventory/store.py changed since)
```

At most five lessons are listed and the rest are counted. A lesson the session
already holds in full is one "shown earlier" line. The lessons are the ones the session
already read ([no request](#how-lessons-and-open-items-are-read); on a server without
`coding_memory_v1`, one dataset listing and the local lesson cache), and this lane also answers
for files outside an indexed repository.

The [findings](#findings-about-the-file) of the last index about the file come under
the lessons:

```
Findings about this file (code analysis, enola):
  - [cycles] Cyclic dependency detected (2 modules): shop/models, shop/services
  - [dead-code] Dead code candidate: function legacy_total:35 (confidence 0.8, may be wrong)
  - [performance] Performance risk (call-in-loop, O(n)): OrderService.list_orders:11 (confidence 0.6, may be wrong)
```

The context is additive (it never alters the read), deterministic (a
`query_facts` lookup filtered to the file and an `insights` lookup for its findings —
no LLM, no embedding call), and cheap: two requests against the repo's own dataset,
each typically ~100 ms warm, bounded by one budget.
Each file is served **once per session** (per `COGNEE_FILE_CONTEXT_TTL`) — the model
already has the map after the first read. It stays silent for files outside every
indexed repo, non-code files, sensitive paths (the capture deny list: `.env`, keys,
credentials), a server known to be down, or an open circuit breaker; every skip is
logged as `file_context_skipped` with its reason.

The hook speaks before a `Read`. Before an `Edit`, `Write` or `MultiEdit`, a second hook
prints the declared rules for the file: see [Rules before an edit](#rules-before-an-edit).

| Variable | Default | Effect |
|---|---|---|
| `COGNEE_FILE_CONTEXT` | `true` | `false` turns the hook off. |
| `COGNEE_FILE_CONTEXT_SCOPES` | `code,lessons` | Lanes to run. `lessons` needs coding memory. Add `graph` (`code,lessons,graph`) to also inject up to 3 knowledge-graph hits about the file (notes, decisions, prior-session facts) — a HYBRID_COMPLETION search over the session dataset, so it costs a graph round trip on every first read of a file. |
| `COGNEE_FILE_CONTEXT_BUDGET` | `3.0` | Seconds for the whole hook; a lane that cannot finish inside it is dropped. |
| `COGNEE_FILE_CONTEXT_TTL` | `1800` | Seconds before the same file is served again in the same session. |
| `COGNEE_FILE_CONTEXT_MAX_SYMBOLS` | `40` | Cap on listed symbols (the rest is summarised as a count). |
| `COGNEE_FILE_FINDINGS` | the [default explainers](#findings-about-the-file) | Comma list of the enola explainers whose findings are shown on `Read` and before an edit. `off` shows none. |

#### Findings about the file

When a repository is indexed, enola's explainers write findings: a database query in a
loop, a function nothing references, a cycle between packages. The `Read` hook and the
[hook before an edit](#rules-before-an-edit) print the ones about the file at hand, each
as one line: the explainer, the finding with the symbol and its line, and the
confidence when enola is not certain.

- **Which findings.** Those citing the file, a symbol declared in it, or the module that
  declares its symbols (a cycle cites modules). By default the explainers that are about
  code in the file and can be acted on while reading or changing it:
  `query-loops`, `performance`, `complexity-outliers`, `god-class`, `hotspots`,
  `dead-code`, `dead-methods`, `cycles`, `final-inheritance`, and the ones that report a
  broken architecture rule: `constraints`, `intent`, `layers`, `packwerk`. Left out by
  default: the repository-wide summaries (`package-metrics`, `exported-surface`,
  `coverage`, `import-closure`, `dependency-depth`, `domain`, `vendored-candidates`),
  the cross-repository reports (`crossrepo`, `unused-routes`, `messaging-coverage`) and
  `entry-points`, which marks symbols and reports no problem. `COGNEE_FILE_FINDINGS`
  takes any list of explainer names. Findings that only name the architecture
  (`informational`) are never shown.
- **Confidence.** A finding below 1 ends with `(confidence 0.8, may be wrong)`: it is an
  estimate (`dead-code` matches references by name). There is no confidence floor;
  nothing is hidden for being uncertain.
- **Once.** On `Read`, the findings come whenever the file gets its context (once per
  `COGNEE_FILE_CONTEXT_TTL`). Before an edit, a finding the session was already shown
  for the file is not repeated, except a finding about the code the edit replaces, which
  is shown once more before the first edit that touches it. The record is cleared by a
  compaction or `/clear`.
- **Order and limit.** Most confident first. Under the injection limit
  (`COGNEE_INJECT_MAX_CHARS`) the graph hits are cut first, then the symbol map, then
  the findings, and last the lessons and the findings about a broken rule (their own
  heading, `Architecture rule findings about this file`). Findings the limit cut are counted
  (`… 3 more finding(s) not shown (injection limit)`) and are shown before the next edit
  of the file. The server returns the first 50; more are counted too.
- **Age.** Findings and their line numbers are those of the last index. When the file
  changed since, the note under the symbol map says so.
- **Cost.** One `insights` request per file and session, inside what the hook's budget
  has left after the symbol map and the lessons. The answer is kept for the session, so
  an edit of a file that was read asks nothing. With no time left, or when the request
  fails, the section is left out and `hook.log` gets one `file_findings_skipped` line.
- **Older server.** The `file` filter of `insights` needs a cognee server that has it. A
  server without it shows no findings section: its first answer is recognised (it lacks
  the `file` key), discarded, and the server is not asked again for an hour.

#### Read gate

The same hook refuses one kind of Read: reading a large file in full a second time.
A whole-file read (no `offset` or `limit`) of a file of 32 KB or more is refused when
this session already read the whole file, the file has not changed since (size and
modification time), and the context was not compacted or cleared in between. The
model is told to read the part it needs, and that repeating the Read goes through.

- A refusal is never given twice in a row for a file: the second try reads it.
- A changed file, a read with a range, an image, a PDF and a notebook are never refused.
- Reads are kept per agent when the hook payload names one, since a subagent has its own context.
- Any failure lets the read through. Each refusal is logged as `read_gate_refused`.

| Variable | Default | Effect |
|---|---|---|
| `COGNEE_READ_GATE` | `true` | `false` turns the gate off. |
| `COGNEE_READ_GATE_BYTES` | `32768` | Smallest file size, in bytes, the gate applies to. |

### Rules before an edit

Before an `Edit`, `Write` or `MultiEdit` of a source file in a repository indexed by
path, a `PreToolUse` hook (`edit-guidance.py`) prints the declared architecture rules
that govern that file, each with its reason, and what uses the file from elsewhere. The
[review](#reviewing-a-change) reports a broken rule after the change is made; this is the
same rule before it:

```
## Cognee: rules for db.py

Declared architecture rules that govern app/store/db.py (component store). Keep this edit inside them:
  - store-never-calls-api (ratchet): store must not reach api via imports. Why: storage is below the API
  - util-stays-leaf (ratchet): util must not reach store via imports. Why: helpers must not know about persistence

Used from 3 place(s) outside this file: app/api/routes.get_item, app/api/routes.put_item, app/util/fmt.peek
(From the code graph's last index; changed since: 1 modified (e.g. app/api/routes.py).)
```

The [findings](#findings-about-the-file) about the file follow the rules, the ones about
the code the edit replaces first. That code is found by locating the edit's `old_string`
in the file and comparing its lines with the lines of the symbols each finding cites; a
`Write`, or text the file does not hold, lists the file's findings as on `Read`:

```
## Cognee: findings for orders.py

Findings about the code this edit changes (code analysis, enola):
  - [performance] Performance risk (call-in-loop, O(n)): OrderService.list_orders:11 (confidence 0.6, may be wrong)
… 7 other finding(s) about this file were shown earlier in this session
```

Findings need no rule file: a repository that declares no rules gets them too, under
`## Cognee: findings for <file>`. Under the injection limit, what uses the file is cut
first, then the other findings, then those about the edited code, and last the rules
and the findings about a broken rule.

The hook never blocks or changes the edit. For the rules it makes one request: the
server's `plan` analysis (`POST /api/v1/code/analyze`) for the one path, without the
radius re-evaluation. A file is asked about once per session. The findings cost one
`insights` request only when the session has not read the file; both fit in one budget.

What the answer is read from:

- **The rules and their reasons** are read from `enola-intent.yaml` and
  `enola/constraints/*.yaml` in the working tree, as they are at the time of the edit.
- **The components of the file** come from its path, so a file a `Write` is about to
  create gets its rules too. A component selected by a code property (`where`) is
  resolved over the last index.
- **The users of the file** come from the code graph's last index, not from the working
  tree. When the tree changed since that index, the line under them says what changed.
  The hook does not re-index first: a re-index reads the whole repository and does not
  fit the hook's time budget.

The hook prints no rules when (and, with no finding to show either, is silent and logs
`edit_guidance_skipped` with the reason):

- the repository has neither rule file (no `plan` request is made), or no rule governs
  the file;
- the file is not source code, is outside every repository indexed by path, or is a
  sensitive path;
- the server is down, or does not answer inside the budget (the next edit of the file
  asks again);
- the server cannot run the analysis: no `/api/v1/code/analyze` route, no `plan`
  analysis, a refused repository path. That answer is remembered for the session and
  not asked for again.

| Variable | Default | Effect |
|---|---|---|
| `COGNEE_EDIT_GUIDANCE` | `true` | `false` turns the hook off. |
| `COGNEE_EDIT_GUIDANCE_BUDGET` | `2.0` | Seconds for the whole hook; with no answer inside it the edit goes ahead without the rules. |
| `COGNEE_FILE_FINDINGS` | the [default explainers](#findings-about-the-file) | Comma list of the enola explainers whose findings are shown; `off` shows none. Shared with the `Read` hook. |

## Forget (delete) behavior

`cognee-forget` deletes memory the user asks to forget ("forget what we talked about
tennis"). The agent syncs the live session first (so unsynced content becomes a
deletable document), reads candidate documents' raw content to decide what matches,
confirms with the user, and deletes each matching document via `POST /api/v1/forget` —
which removes the raw data, its derived graph knowledge, and — best-effort — the session
Q&A turns whose answers cited the deleted graph elements (plus guidance derived from
them; agent trace entries are not matched). All server access goes through
`scripts/cognee-forget.sh`, which resolves the API key like the other wrappers (env →
`~/.cognee/.env` → the auto-minted local `api_key.json`) and always authenticates; it
refuses to run without a key rather than send requests that can only 401. Deletion is
irreversible; dataset-wide or delete-everything scopes require an explicit, unambiguous
user request.

## Claude observer: local mode on your Claude subscription

> **It spends your Claude usage.** With the observer on, every cognify/improve call the
> local server makes is a real `claude -p` run billed to your Claude subscription and
> counted against its usage limits — and building the graph is token-heavy. Session
> start announces it every time it is in use. Set `LLM_API_KEY` to use a provider of
> your own, or `COGNEE_LLM_OBSERVER=false` to turn it off.

Local mode needs an LLM for cognify, improve and graph completion. When no
`LLM_API_KEY` (and no `LLM_PROVIDER`) is configured, session start runs those calls
through **Claude Code itself** instead of asking for a key:

1. `_observer.py` decides, before the cognee install/boot, that this launch has no LLM
   of its own and the `claude` CLI is available. "Of its own" includes the `.env` the
   server itself loads (cognee's `load_dotenv(override=True)` finds the first `.env`
   walking up from the plugin venv: `~/.cognee-plugin/venv`, `~/.cognee-plugin`, `~`,
   …): an `LLM_API_KEY` or `LLM_PROVIDER` there keeps the observer off;
2. it points cognee's `custom` provider at a loopback OpenAI-compatible shim
   (`LLM_PROVIDER=custom`, `LLM_MODEL=openai/claude-observer`,
   `LLM_ENDPOINT=http://127.0.0.1:8017/v1`) and, unless you configured an embedder of
   your own, sets embeddings to a local model (`EMBEDDING_PROVIDER=fastembed`,
   `BAAI/bge-small-en-v1.5`, 384 dims — installed into the plugin venv like any other
   provider extra);
3. it starts the shim, `claude-observer.py`, detached. Every `/v1/chat/completions`
   the server sends becomes one `claude -p --safe-mode --output-format json` run —
   `--json-schema` carries cognee's structured-output schemas, `--safe-mode` keeps
   your OAuth login but disables hooks, plugins and CLAUDE.md in the child so the
   plugin never re-enters itself (every hook also exits at once when
   `COGNEE_OBSERVER_CHILD` is set). The child keeps your Claude Code login
   (`CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN`, Bedrock/Vertex settings) but not
   `ANTHROPIC_API_KEY`, so the calls stay on the subscription. The shim retires itself
   a few minutes after the cognee server is gone.

The shim listens on loopback only and requires a bearer token on every route but
`/health`: `~/.cognee-plugin/observer/token` (created once, mode 0600), which cognee
receives as its `LLM_API_KEY`. Requests carrying an `Origin` header are refused, so a
web page cannot drive it.

A running server keeps the LLM config it booted with. The server's pidfile records
whether it was started on the observer, and a session joining it follows that record:
a server booted on the observer keeps the shim running (and keeps using the
subscription) even after you set a key, until it restarts — it stops on its own once
every session using it has closed.

**Embeddings and datasets.** Vectors from different embedding models cannot be
compared, so a dataset is tied to the embedder that built it. Turning the observer on
switches embeddings to fastembed (384 dims), and turning it off (by setting
`LLM_API_KEY`) switches them back to your provider's model. Either way, switch to a
new dataset (`/cognee-memory:cognee-switch-datasets`, or `COGNEE_PLUGIN_DATASET`)
rather than reusing one built with the other embedder. Session start and `doctor.py`
repeat this whenever the observer is in use.

Session start says so in its system message (`⚠ LLM: Claude Code (observer) …`),
`doctor.py` shows it in the `LLM` row, and the status line's key check asks the shim
instead of litellm: a Claude login problem shows as `✕ (claude_not_logged_in)`, not as
an incorrect key. The tokens are billed to your Claude subscription (`haiku` by
default); each completion is logged with model, duration and token count in
`~/.cognee-plugin/observer/observer-events.log`, the shim's own log is
`observer.log` next to it. The server still needs the local runtime, so the
requirements above (a Python 3.10–3.14 on the machine for the venv) are unchanged.

Setting `LLM_API_KEY` in `~/.cognee/.env` switches back to a provider of your own on
the next launch; cloud mode never uses the observer (the remote server owns its LLM).

| Variable | Default | Effect |
|---|---|---|
| `COGNEE_LLM_OBSERVER` | `auto` | `auto`: observer when no `LLM_API_KEY`/`LLM_PROVIDER` is configured (in the environment, `~/.cognee/.env` or the server's `.env`) and `claude` is found. `true`: always (a missing CLI is reported at session start). `false`: never — local mode then needs a key as before. |
| `COGNEE_OBSERVER_MODEL` | `haiku` | Claude model for the server's LLM calls (`haiku`, `sonnet`, `opus`, or a full model id). A value that cannot be a model name (spaces, a leading `-`, shell characters) is ignored with a warning at session start and in `doctor.py`, and `haiku` is used. |
| `COGNEE_OBSERVER_CLAUDE` | found on PATH | Path to the `claude` executable. |
| `COGNEE_OBSERVER_PORT` | `8017` | Loopback port of the shim. |
| `COGNEE_OBSERVER_CONCURRENCY` | `2` | Parallel `claude -p` runs the shim allows. |
| `COGNEE_OBSERVER_TIMEOUT` | `240` | Seconds per completion before the shim answers 504. |

`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/claude-observer.py" status|probe|stop` inspects
the shim, checks that `claude` can actually answer (one tiny real call), or stops it.

## Visible Cognee searches

The search, code-graph and architecture skills ask Claude to name Cognee in its
normal user-visible progress text before a search, for example “Searching Cognee
for the earlier decision…”. Session-start guidance also asks for a natural
acknowledgement when supplied memory actually informs the response. This uses
assistant progress text; it does not add a native host chip or change the
host's private reasoning display. It is model guidance, not a guaranteed host UI
event. Irrelevant background recall does not require an announcement.

## Status line

> **Where it is drawn.** The row sits **above the prompt**, on every surface, with
> the dataset name as a picker, drawn by the plugin's hooks module (Claude Code
> 2.1.287+) from the plugin's own renderer. On a Claude Code that does not load
> the module (older versions, `--safe-mode`, an organisation that allows only
> its own mods) the same renderer draws the line below the prompt instead,
> through a settings-file `statusLine` that session start installs there; see
> [A line below the prompt](#a-line-below-the-prompt). One or the other, never
> both. Everything in this section describes the row's content, which is the
> same either way.

The status row highlights `cognee` between the connection glyph and a purple
square, with bold dataset and location and what memory is doing. As a text
line it can read:

```text
● cognee manual · cloud · 3 memories used
```

The glyph in front of `cognee` is the connection: a green `●` once the server is
confirmed up and authenticated, a dim `○` while nothing is known yet (warming up),
and on a failure the line leads with the red `✕ (<reason>)`; see the health
rules below. The wordmark is bold in the brand purple, the dataset plain and the
mode purple, the same row the mod draws above the prompt.

- **No counters.** What the latest prompt recalled is the activity segment's
  (`3 memories used`); a session total, a per-prompt hit count and a turn
  ratio are deliberately not shown. The classic line keeps its own counters.

The renderer only reads local counters; measurement happens in the existing
recall hook without additional requests.

The palette is xterm 141, or xterm 93 with `COGNEE_STATUSLINE_THEME=light`.
Failures remain red, update notices amber, and credits retain their semantic
colours. Unknown connection health appears as a dim `○` before the wordmark.

When `COLUMNS` is set, the line is fitted to that width; Claude Code does not
normally export it, and then the full line is shown as in classic mode. When
fitting, the highlighted brand stays visible: token units shorten, then the
spacing compacts, before the estimate is dropped. Credit warnings and update notices are
never dropped: the narrowest form keeps health plus the notices, and only very
narrow lines are clipped. Output is UTF-8 in both styles; ASCII (`#`, `-`, `[x]`)
is used only if stdout cannot be switched to UTF-8. A renderer error falls back
to classic output.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_STATUSLINE_STYLE` | `tetris` | `classic` restores the byte-compatible 1.6.21 presentation |
| `COGNEE_STATUSLINE_THEME` | from Claude Code's `theme` | `light` uses the darker purple palette, `dark` the brand lavender; unset, a `light` or `light-daltonized` Claude Code theme picks the darker one (`auto` cannot be told apart, so set this or the theme on a light terminal) |
| `COGNEE_STATUSLINE_COUNTS` | `true` | Classic line only: its memory-hit counters; `full` shows per-scope recall/saved diagnostics; `false` hides them |

`<dataset>` is the active Cognee dataset. `<mode>` is `local` for localhost and
`cloud` for a remote `COGNEE_BASE_URL`; an exported `COGNEE_BACKEND` /
`COGNEE_CLAUDE_BACKEND` overrides it. The dataset and location are bold, using the same purple as the brand. Sections
use wider spacing where it fits, then compact spacing before dropping fields.

**Classic presentation and shared health rules.** The examples below describe
`COGNEE_STATUSLINE_STYLE=classic`: its green dot, cyan/magenta mode labels and
verbose counters remain available unchanged. The same connection and credential
rules apply to the default presentation, using a purple square for healthy state.

A connection glyph precedes the line:

```
● cognee: agent_sessions · cloud          # connected (server up and authenticated)
✕ (incorrect_cognee_api_key) cognee: … · cloud   # server reachable, but COGNEE_API_KEY was rejected
✕ (unreachable) cognee: … · cloud         # server positively absent (connection refused / DNS)
✕ (server_error) cognee: … · cloud        # server returned a 5xx
✕ (missing_cognee_base_url) cognee: … · cloud   # COGNEE_BACKEND=cloud is exported, but no COGNEE_BASE_URL is configured
```

`●` shows once the server is confirmed up **and** authenticated. On a failure the glyph flips to `✕ (<reason>)` — `incorrect_cognee_api_key` (a missing, wrong, or expired `COGNEE_API_KEY`), `unreachable` (server positively absent: connection refused or DNS failure, including a server that dies mid-session), `server_error` (5xx). Recall timeouts are recorded as latency diagnostics; even repeated timeouts do not mark the server down or block the next prompt. Legacy `not_responding` markers no longer gate recall. One reason is special: `missing_cognee_base_url` means the terminal was pinned to cloud with the `COGNEE_BACKEND` switch but no `COGNEE_BASE_URL` is configured anywhere — a misconfiguration the renderer proves directly from the environment, shown immediately rather than after a failed connection attempt. `cognee_needs_python_3_10` is proven the same way: local mode, and the last session start found no Python 3.10–3.14 for the Cognee server to run on (the plugin does not download one) — install an interpreter and start a new session; see [Install](#install). The state is recorded by the hooks that already talk to the server (SessionStart, and the per-prompt recall), so the line stays green until a failure is actually observed, and clears back to `●` on the next success. The glyph is read from local state only — no network on refresh. It is **colour-coded**: a bold green `●` when the connection is confirmed good, and a bold red `✕ (<reason>)` — reason included, so the whole verdict reads as one unit — when it is confirmed bad. The LLM-key failure is red as well — the two are told apart by the reason itself (`incorrect_cognee_api_key` for the key this plugin uses to reach the server, `incorrect_llm_api_key` for the key the local server uses to reach the LLM) rather than by colour.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_READY_PROBE_TIMEOUT` | `3.0` | Seconds the per-prompt readiness probe waits before giving up and skipping recall for that turn. It sits on the keystroke→answer path, so the default is deliberately tight; raise it on a slow or loaded server that is otherwise healthy. |

**Local-mode LLM key.** In local mode the plugin also surfaces problems with `LLM_API_KEY` (the key the local server uses to call the LLM) **in that same leading glyph slot**, with its own reasons:

```
✕ (incorrect_llm_api_key) cognee: agent_sessions · local   # missing, or rejected by the provider
```

The slot holds one sign, by precedence: a server-connection failure wins (if the server can't be reached or authenticated, its LLM key isn't the actionable problem), otherwise an LLM-key failure is shown **in place of** the green `●` — the `llm_*` reason already tells you the server side itself is fine, so you never see a contradictory `●` and `✕` side by side.

Both cases show the same reason — the fix is the same either way, and `llm-state.json` still records which of the two it was. Both verdicts come from a single authority: the background idle watcher (never the prompt path). It resolves the key exactly as the server does — Cognee's own config, so a key in `LLM_API_KEY`, a `.env`, or Cognee's config file all count — and validates it with one tiny `max_tokens=1` call through the same LLM stack Cognee uses. That makes it **provider-agnostic**: a rejection is caught for **any** provider (OpenAI, Anthropic, Gemini, Azure, Bedrock, …), not just OpenAI. Only a `401`/`403` counts as a key failure — providers authenticate before validating anything else, so any other response (including the `400` that reasoning models return when one token is too few to finish a message) proves the key works. A transport failure with no HTTP status is inconclusive and leaves the previous verdict alone. It runs once per idle-watcher launch — at session start, and again on any prompt that finds no live watcher — never more often than once per `COGNEE_LLM_CHECK_INTERVAL` seconds; there is no periodic timer. The verdict clears once the key checks out, and expires after 30 minutes, so one left behind by a session that has ended never haunts the bar. See **Per-terminal status** below for how two terminals that disagree about the key each show their own truth. Local mode only (in cloud the LLM key lives on the remote server), and only for a server the plugin started: a docker or systemd cognee on a loopback URL reads its own key, so the check is skipped when `COGNEE_MANAGED_ENDPOINT` is set or when a server answers on the port without the plugin's pidfile. Disable with `COGNEE_LLM_KEY_CHECK=false`.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_LLM_KEY_CHECK` | `true` | Background, provider-agnostic `LLM_API_KEY` validation (local mode) surfacing `✕ (incorrect_llm_api_key)` |
| `COGNEE_LLM_CHECK_INTERVAL` | `300` | Minimum seconds between LLM-key checks |

**Activity.** The line ends with what memory is doing right now, and once it is done,
what it did:

```
● cognee agent_sessions · local · recalling…
● cognee agent_sessions · local · 3 memories used
● cognee agent_sessions · local · saving…
● cognee agent_sessions · local · ✓ memory saved
● cognee agent_sessions · local · learning from this session…
○ cognee agent_sessions · local · setting up memory · starting memory server…
```

(`COGNEE_STATUSLINE_STYLE=classic` keeps the activity segment too, at the end of
its line.)

While an operation runs the segment is present tense and coloured (`connecting…`,
`recalling…`, `saving…`, `learning from this session…` for the automatic improve pass,
`indexing repository…`, `preserving context…` before compaction, `saving session…`
at exit). When it finishes, the result replaces it in plain words with its number
(`3 memories used`, `✓ memory saved` for this turn's tool calls and answer,
`✓ learned`, `memory ready`, `✓ repository indexed`, `✓ context kept`,
`✓ session saved`); a recall that found nothing says `nothing relevant` rather
than counting to zero. Work that failed is never ticked: a recall the server
could not answer says `recall failed`, a write dropped for good `save failed`,
one spooled for replay after a transport error `save queued`, an exit sync
that did not finish `session sync failed`, a compaction anchor that could not
be built `context not kept`. The number is recall's alone, since that is what helped
this turn; the save side shows a tick, because what it stored (the captured
prompt, tool calls and answer of the turn) is bookkeeping nobody can act on. A
result stays until the next operation begins, turns faint after a minute and
leaves the line after five, so a fresh `3 memories used` and one left over from
ten minutes ago never read the same.

The hooks write one activity marker per session,
`~/.cognee-plugin/claude-code/phase/<session>.json`, at the start and end of every
operation (`phase_begin` / `phase_end` in `_plugin_common.py`), so the renderer
stays network-free and a second terminal's activity never shows up here. An
operation left marked active for more than 90 seconds (a hook that died) is
ignored rather than shown forever. The per-session recall counts are still written
to `recall/<session>.json` for `cognee-plugin metrics`.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_STATUSLINE_ACTIVITY` | `true` | `false` hides the activity segment |
| `COGNEE_STATUSLINE_ICON` | unset | `brain` puts a 🧠 in front of the name (`🧠 cognee: …`). Off by default: the emoji is double-width and some terminal fonts misrender it. |

**Per-terminal status.** Every signal in the line answers *for this terminal*, not for the machine. That matters because terminals legitimately disagree: one shell exported `LLM_API_KEY` and another didn't, or two hold different `COGNEE_API_KEY`s against the same server. Both sessions show the truth at the same time:

```
terminal A (key exported)  →  ● cognee: agent_sessions · local
terminal B (no key)        →  ✕ (incorrect_llm_api_key) cognee: agent_sessions · local
```

Each writer keeps two records: the machine-wide marker (`server-ready.json`, `llm-state.json`) which stays **coordination** state — it gates recall and is shared with the Codex plugin, since both talk to one server — and a per-session copy under `conn-state/<session_key>.json`, `llm-state/<session_key>.json`, and `recall/<session_key>.json`, which is the **display** state the bar reads. Without the split, a single file meant the last writer decided what every other bar showed: a keyless launch's `not_set` reddening a healthy session, or a healthy one's `ok` hiding a genuinely missing key.

Resolution, in order: this session's own record wins; **except** that a fresher **server-wide** failure in the shared marker takes precedence — `unreachable` or `server_error`, because the server really is shared and a just-observed outage applies to everyone. `incorrect_cognee_api_key` is deliberately **not** propagated: it describes the credential the other session used, not the server, so a keyless cloud terminal starting up can't red a healthy local one. Nor does a fresher shared `ready` clear your own failure — their working key says nothing about yours. With no record of your own, the shared marker is used only when it is unattributed (an older writer, or a write made before the session key was known); a record belonging to another session is ignored and no glyph is drawn, exactly as during warm-up.

**Internal variables — do not set these.** A few `COGNEE_*` names in the environment
are the plugin's own inter-process plumbing, written by one hook and read back by the
detached workers it spawns: `COGNEE_USER_ID` (the resolved Cognee user for this
launch), `COGNEE_SESSION_KEY` (the host session key every hook of a launch resolves
through), `COGNEE_AGENT_SESSION_NAME`, `COGNEE_PLUGIN_IN_VENV` (the re-exec guard),
and `COGNEE_SYNC_DATASET` / `COGNEE_SYNC_SESSION_ID` (arguments to the final-sync
worker). Setting them yourself does not configure anything — the plugin overwrites
them during startup — and a stale value can misroute identity or session resolution.
Use `COGNEE_SESSION_ID` to pin a session and `COGNEE_PLUGIN_DATASET` to seed the dataset
(a mid-session `/cognee-memory:cognee-switch-datasets` overrides both for that launch).

#### A line below the prompt

The renderer behind the row, `scripts/cognee_statusline_render.py`, is also a
complete Claude Code `statusLine` command, through `scripts/cognee-statusline.sh`.
Session start writes it into your settings in a session where the hooks module
does not draw the row, and removes it again in a session where the module does:
Claude Code keeps a status-line row reserved under the prompt for as long as the
entry exists, even when the command prints nothing, so an entry left over from
before the module would show as a blank row. Only the plugin's own entry is ever
written or removed; one you set yourself is left alone either way. The last
session to start decides: a terminal that cannot load the module (an older
Claude Code, `--safe-mode`) installs the line again, and the next session with
the module removes it. `COGNEE_STATUSLINE=0` stops the plugin touching the entry
at all. You can also add it yourself, for instance if you prefer the line below
the prompt:

```json
"statusLine": {
  "type": "command",
  "command": "[ -x \"<plugin dir>/scripts/cognee-statusline.sh\" ] && exec \"<plugin dir>/scripts/cognee-statusline.sh\" || true",
  "refreshInterval": 2
}
```

`<plugin dir>` is the folder holding this README (`/plugin list` prints it as
"Read from"). `refreshInterval: 2` re-runs the network-free renderer every two
seconds while the session is idle, so a connection change shows without a prompt.
In a session where the hooks module draws the row above the prompt, this line
prints nothing (the module marks its session, see below), so the two never show
together. The renderer removes the entry itself when the plugin is disabled or
uninstalled but its files linger.

The status line reads only local state — no network calls on every refresh:
1. Dataset: this launch's record (`sessions/<host id>.json`, written at SessionStart and by a dataset switch), otherwise `COGNEE_PLUGIN_DATASET`, otherwise `agent_sessions`
2. Mode: `COGNEE_BACKEND` / `COGNEE_CLAUDE_BACKEND` switch, then `COGNEE_BASE_URL` env var
3. Default mode: `local`
4. Connection glyph: `conn-state/<session>.json`, then `server-ready.json` + `recall-breaker.json`
5. LLM key: `llm-state/<session>.json`, then `llm-state.json`
6. Activity: `phase/<session>.json`
7. Counts: `recall/<session>.json`, then `last_recall.json`; cumulative entries from `sessions/<host id>/stats.json`

### Desktop app and the hooks module

The plugin's hooks module, `hooks/register.ts` (a
[Claude Code mod](https://code.claude.com/docs/en/plugins/mods/overview)), draws
the status row **above the prompt**, in the Code tab of the Claude Desktop app and
in a terminal alike:

```
● cognee [agent_sessions ▾] · local · 3 memories used
⠹ cognee [agent_sessions ▾] · local · recalling…
```

On the desktop the row leads with cognee's waveform mark, the official icon
itself (an inline SVG from `assets/icon-lavender.svg`, read once at session
start), then the wordmark in the brand lavender. A terminal gets the wordmark
alone: no character looks like the mark, so none stands in for it, there or
after the spinner or in toasts (the credit line under an answer is the one
place a terminal draws the display logotype). The `icon` row in `/config`
(`wave` or `none`) switches both off; the text line has no mark either, only the
glyph and the wordmark. The module runs the plugin's own
renderer in `--json` mode and lays the result
out: the dataset, mode, credits,
connection reason and update nudge are the renderer's, so the row and a
[line below the prompt](#a-line-below-the-prompt) cannot drift. While an
operation runs a braille spinner leads the row; a failure leads it with the red
`✕ (<reason>)`, and unknown health with a dim `○`, as on the text line. The module
marks its session (`~/.cognee-plugin/claude-code/band/<session>.json`) and the
renderer, run as a settings-file status line, prints nothing for a marked session,
so the row is never shown twice.

The row is laid out in segments that are never split: in a terminal too narrow
for all of them, the least useful go first (a healthy credit balance, then what
memory did last), and what must stay (the
badge, the dataset, the mode, an exhausted balance, an update notice) wraps
onto a second line as whole segments rather than breaking a word in two. The
dataset name is a picker whenever the server listed any writable datasets;
the listing waits for the SessionStart hook (which writes the launch record it
reads) and is retried a few times while a server is still starting, so a slow
start means a late picker, not a missing one. A server that session start hands
to its bootstrap worker shows `setting up memory · starting memory server…`
for as long as the boot runs, and `memory ready` once the session is
registered; the row never says `memory unavailable` while the connection
marker says the server is up.

Credits read as on the text line, green, red once exhausted or a request was
refused; where the text line prints `top up: <url>`, the row draws **top up** as a
link to billing instead, an anchor in the Desktop app and a terminal hyperlink
where the terminal supports one (`COGNEE_BILLING_URL` overrides the target). To
see that state without an empty balance, set `COGNEE_STATUSLINE_CREDITS=exhausted`
(in `~/.cognee/.env`, or exported): the renderer then shows a preview balance of
`-$0.40` with the link, reading no marker and writing nothing; `false` hides the
credits segment altogether.

The dataset name in the row is a **picker**: it lists the datasets you can write to
(one `switch-dataset.py --list` when the band is first drawn, not awaited, and again
after each switch), and choosing another one switches the session there at once,
with no model turn, the way `/cognee-dataset <name>` does. Its first entry, `auto
(best-matching dataset)`, puts recall back on auto and leaves saves where they are
(`switch-dataset.py auto`). Picking a dataset, the active one included, restricts
recall to it (the active one as `switch-dataset.py pin`, with no new session). While recall is auto the name reads `auto (<active dataset>)`. Its last entry, `+ new
dataset…`, turns the picker into a text field: Enter with a name switches to that
dataset, creating it (the same rules as a typed switch: no spaces or dots), and
Enter on nothing or the `✕` brings the picker back. The row says `switching
dataset…` while it runs and a toast reports the outcome, errors included. Until the
listing lands, or when it fails (no launch record, server down), the name is plain
text. In a terminal the picker shows the selected name (`agent_sessions`, or
`auto (agent_sessions)` while recall is auto) and lights under the pointer; a
click or `ctrl+x tab` gives it the focus, which opens its list and lists the
datasets afresh. Arrows move, Enter picks; a click on an entry only moves the
focus. Escape returns to the prompt and the picker shows the name again.

The module also adds, on both surfaces:

- **After the spinner, while Claude works:** `Thinking · recalling…`, `· saving…`.
  On the desktop for every phase; in a terminal only for the phases whose hooks run
  in the background (saving, learning from the session, indexing, session sync), because the
  recall and compaction hooks already show their own status message there.

The credit inside an answer that used memory (`> Cognee memory: …`) is the
agent's own, asked for by the recall hook; see [Credit in the answer](#credit-in-the-answer).
The module only redraws that line: the wave mark on the desktop, the display
logotype in a terminal (see [Dataset picker and tools](#dataset-picker-and-tools)).

**A `see fix` button beside every red ✕.** When the row shows a failure, a small
`[ see fix ]` button right after `✕ (<reason>)` opens a dialog above the prompt
(Escape closes it) that says in plain words what is wrong and what to do, for each
reason the row can show:

| Reason on the row | The dialog says |
|---|---|
| `incorrect_cognee_api_key` | the server rejected the plugin's key; cloud: paste the key from your account (saved to `~/.cognee/.env`); local: delete `~/.cognee-plugin/api_key.json` and start a new session |
| `incorrect_llm_api_key` | the local server cannot reach its LLM; paste a provider key, or remove `LLM_API_KEY` to run on your Claude subscription |
| `missing_cognee_base_url` | cloud is forced but no URL is set; paste the URL, or `unset COGNEE_BACKEND` |
| `cognee_needs_python_3_10` | install a Python 3.10–3.14 and start a new session, or use Cognee Cloud |
| `unreachable` | local: a new session restarts the server, `hook.log` says why it died; cloud: check the URL and the network |
| `server_error` | the server answers 5xx; restart locally, retry on cloud |
| `not_responding` | the server is busy; wait, or raise `COGNEE_READY_PROBE_TIMEOUT` |

Every dialog has a **run doctor** button that runs `scripts/doctor.py` (read-only)
and shows its report in the dialog. Where one value is the fix (a key, a URL) the
dialog has a field for it: Enter appends `NAME="value"` to `~/.cognee/.env`,
where the last value of a key wins, with no shell history involved; a new session
applies it. The dialog never edits anything else.

**First-run tour.** The first session on a machine gets three short hints under
the row, each about what is right above it, with `next` and `skip` buttons:

```
cognee [agent_sessions ▾] · local
The dataset name ↑ is a picker: pick another dataset, or "+ new dataset…" to create one  [ next ] skip
```

then that the dot means memory is connected, local/cloud where it lives and the
end of the row what memory is doing, then that Claude uses the memories Cognee
recalls on every prompt, and the two commands. `done` or `skip` ends it and it is not shown again:
the plugin's own store (Claude Code keeps it per plugin, across sessions) records
that this version of the tour was seen. `/cognee-tour` replays it any time. In a
terminal, focus the band with `ctrl+x tab` to press the buttons, or click them.

Four rows in `/config` switch each piece: `icon` (`wave` or `none`), `band` (off,
no row is drawn and no session is marked, so a line you added below the prompt
shows again), `spinner`, `tour` (a fifth, `tools`, is described below).

The module never calls the Cognee server and runs nothing on a timer while the
session is idle. It reads the activity marker when the hooks fire (session start,
each prompt, each tool call, the end of a turn, compaction), polls it once a second
only while an operation is running or for thirty seconds after one started in the
background, and runs the renderer (a local process, no network) at session start
and after each recall. For two minutes after a session starts, while the row still
shows the connection as unknown (`○`), it retakes that snapshot every five seconds,
since the SessionStart hook writes the connection marker only once it has
connected. Server traffic is exactly what the hooks produce without it.
It hooks only Claude Code's native events, never the `classic.*` mirrors of the
settings hooks, which the built-in guard withholds from a user-installed mod for
Team and Enterprise sign-ins.

Needs Claude Code 2.1.287 in the terminal or 2.1.286 in the Desktop app. On an
older version, with `--safe-mode`, with `disableAllHooks`, or where an organisation
allows only its own mods, the module does not load and everything else in this
README works unchanged: the settings hooks run the memory pipeline. The status row
is the module's, so there it is not drawn; add the
[line below the prompt](#a-line-below-the-prompt) yourself if you want one.

### Dataset picker and tools

The module also gives the dataset a control of its own and a direct line for
Claude. All of it runs the scripts in this folder, with the same server traffic as
the skills.

**The dataset picker.** The dataset name in the status row above the prompt is a
picker of the datasets you can write to, with `auto (best-matching dataset)` first
and `+ new dataset…` last for a name that does not exist yet. While recall is auto
the row reads `auto (<active dataset>)` and the auto entry is selected. Picking
another dataset runs `switch-dataset.py <name>` at once, with no model turn: the
session it leaves is synced first, a new Cognee session starts on the chosen
dataset, recall is restricted to it, and the row follows. Picking the active
dataset runs `switch-dataset.py pin`: it only restricts recall to it; picking `auto` lifts that
(`switch-dataset.py auto`), with no new session either way. `switching dataset…` shows while it
runs; a toast reports the outcome in the script's own words (its `message`, the same sentences
`switch-dataset.py` prints), for example `Recall is now pinned to 'agent_sessions', the active
dataset; saves go there too.`, or the script's error (`✕ Selected dataset is not writable`).

The list is read once when the row is first drawn, again after each switch
and, in a terminal, each time a click gives the picker the focus; nothing polls. `/cognee-dataset <name>` (or `/cognee-dataset pin`, `/cognee-dataset auto`) does the same from the prompt
on every surface, and `/cognee-dataset` alone prints the list and the script's sentence about the recall mode.

**Two tools Claude calls directly.** At session start the module registers
`mcp__cognee-memory__search` and `mcp__cognee-memory__remember`. Both sit behind
tool search, so they cost nothing on the turns Claude does not reach for them, and
Claude loads the schema when it needs one. They replace the skill-file read and the
Bash row the `cognee-search` and `cognee-remember` skills need, with typed
arguments instead of a command line; the skills remain for every Claude Code that
does not load mods and for the judgement the skill text carries.

| Tool | Arguments | Runs | Returns |
|---|---|---|---|
| `search` | `query` (required), `top_k` (1–50, default 10), `scope` (`graph` default, or `code` for the indexed repository), `dataset_id` (read another readable dataset by UUID; the session stays on the active one), `user_picked` (the person chose that dataset; required for another dataset while recall is restricted) | `cognee_search.py "<query>" <top_k> --graph\|--code [--dataset-id <id> [--user-picked]]`, its output trimmed by `recall-trim.py` the way the prompt hook trims a graph hit | `N results from memory.` (`from the active dataset.` once recall is restricted to it) then each hit as `### n. <source>` and its text. An empty list from a reachable server is `No memories matched.`; an unreachable server is an error result, never an empty answer. |
| `remember` | `content` (the text, up to 16,000 characters) or `file` (a path, stored under its real name so code rides the code path, up to 64,000 bytes), `category` (`user` default, `project`, `agent`) mapped to the node set the skill documents. Past either cap, or past the session's allowance of 5 calls and 64,000 bytes in all, the call is refused with a pointer to the `cognee-remember` skill, which has neither: each call runs a cognify on your key. The description tells Claude to store only what you asked to remember, never its own working notes | `cognee_remember.py "<content>" --node-set <set>` or `--file <path> --node-set <set>` | One line: stored and already in the graph, stored and still being built, or an error (the server unreachable, the write rejected, the cognify failed). |

The credit line the model writes under an answer that used memory
(`> Cognee memory: …`) is drawn as the mark and the note alone, the
label left to the stored line: the engine still draws the reply,
with the line taken off its text, and the mod draws the row under it. The mark
is the wave on the desktop; a terminal draws no vector image, so there it is
the display logotype from the brand resources, which is built on a grid of
squares, in two rows of braille (11 columns, one dot a square), bold in the
darker brand purple so the thin dots read on light and dark backgrounds, the
letters in the logotype's own proportions. Other surfaces keep the line as
written. The stored message is
never changed, so ctrl+o shows the original and the Stop hook's credit check
reads what the model wrote. The `icon` row in `/config` turns the mark off
here as in the band.

While a tool runs the spinner says `· searching memory…` or `· remembering…`
on both surfaces, as it says `· switching dataset…` during a switch. The
`tools` row in `/config` turns the registration off; the skills are unaffected.

Everything here hooks only Claude Code's native events, as the band does: no
`classic.*` mirrors, nothing on a timer, and no system-prompt or skill-text
rewriting (which the built-in guard withholds from a user-installed mod for Team
and Enterprise sign-ins anyway).

## Logs and state

Claude Code-specific plugin state and logs are written under:

```bash
~/.cognee-plugin/claude-code/
```

Useful logs:

```bash
tail -f ~/.cognee-plugin/claude-code/hook.log
tail -f ~/.cognee-plugin/claude-code/subprocess.log
tail -f ~/.cognee-plugin/claude-code/watcher.log
tail -f ~/.cognee-plugin/claude-code/exit-watcher.log
tail -f ~/.cognee-plugin/claude-code/recall-audit.log
```

Every log is capped: when one passes `COGNEE_PLUGIN_LOG_MAX_BYTES` (default 20 MiB) it
is rotated to `<name>.1` and started fresh, so a log is never bigger than twice
the cap and the stretch just before a failure survives in the `.1` file. Set the
variable (in `~/.cognee/.env` or the shell) to change the ceiling; `0` disables
rotation. The local server's own log lives under `~/.cognee/logs/` (rotated by
cognee, ten files kept); `bootstrap.log` holds only the plugin's bootstrap
worker output, and `server-console.log` the first megabyte of the server's
console output for the current boot (previous boot in `server-console.log.1`) —
where a boot that failed before the server could open its own log explains itself.

At every SessionStart the plugin also sweeps its own state directory: per-session
files whose session is over (status markers, bridge caches and pending buffers
untouched for a week; launch records a week after their host process died, or
after 30 days), improve-state files untouched for a week, and files and
directories older versions left behind (such as `improve-locks/`). It
never touches another plugin's subdirectory. One `state_sweep` line in
`hook.log` records what was removed.

Shared state (used by both Claude Code and Codex plugins):

```bash
~/.cognee-plugin/api_key.json     # cached API key
~/.cognee-plugin/venv/            # shared Cognee virtualenv
```

## Usage metrics

For an offline usage rollup compiled purely from the local files above — no
network, no `cognee` import — run:

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-plugin" metrics          # readable rollup
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-plugin" metrics --json   # JSON
```

It reports sessions, recalls and hit-rate, saves (prompt/trace/answer), the
local-vs-cloud mode split, and how often an open recall breaker skipped recall.

## Session trace

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-plugin" trace [--follow] [--session <id>]
```

Prints one session's hook events (from `hook.log`) and the server's pipeline runs for it
(`GET /api/v1/activity/pipeline-runs`), one line per event in time order. An improve
that reports its stages prints one line per stage, with its status, the reason it was
skipped and its duration. `--session` takes the host session id or the Cognee session
id; the default is this launch, else the newest. `--follow` polls every two seconds
until interrupted. Nothing is written. A hook process's lines are counted to the session
when one of them names it, so a line of a process that never logged a session is left
out.

## Updating

The plugin is versioned with [semver](https://semver.org/) — see
[`CHANGELOG.md`](./CHANGELOG.md). Claude Code offers an update only when the
plugin's `version` changes (it's pinned in the marketplace entry), so a plain
reinstall of the same version reuses the cached copy.

**Update on demand:**

```
/plugin marketplace update cognee     # refresh the marketplace catalog
/plugin update cognee-memory@cognee   # apply a newer version if one exists
```

`/plugin update` reports "already at the latest version" when your installed
version matches the published one.

**Automatic updates (recommended):** Claude Code can refresh marketplaces and
update installed plugins in the background after startup, then prompt you to run
`/reload-plugins`. Auto-update is **enabled by default only for official
Anthropic marketplaces** — for the third-party `cognee` marketplace you must opt
in via Claude Code's per-marketplace auto-update setting (see the "Configure
auto-updates" section of the Claude Code plugin docs). With it on, new releases
land without any manual `/plugin update`.

**If updates still don't appear**, re-add the marketplace source and reinstall:

```
/plugin uninstall cognee-memory@cognee
/plugin marketplace remove cognee
/plugin marketplace add topoteretes/cognee-integrations
/plugin install cognee-memory@cognee
```

### Update notifications

When a newer version is published, the plugin surfaces it automatically — no
configuration needed to receive them:

- **Status line:** an amber `⬆ Cognee update available <installed>→<latest>`
  segment appears, and disappears once you update.
- **SessionStart:** a one-time message per new version, e.g. *"Cognee update
  available 1.0.0 → 1.1.0 — run `/plugin update cognee-memory@cognee`."* (the id
  names whichever marketplace you installed from, e.g. `@anthropic-plugin-directory`)

A background check in the idle watcher runs **at most once per day** and fetches a
single public file — the marketplace manifest on the tracked git ref, via
`raw.githubusercontent.com` — to read the published version. It sends no data and
no telemetry, uses a conditional (ETag) request, fails silently when offline, and
skips local-path (dev) installs. Turn it off with `COGNEE_UPDATE_CHECK=false`.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_UPDATE_CHECK` | `true` | Background "update available" check + status-line/SessionStart nudges |
| `COGNEE_UPDATE_CHECK_INTERVAL` | `3600` | Minimum seconds between checks |

## Remove

```
/plugin uninstall cognee-memory@cognee
```

## Troubleshooting

**Terminal connects to cloud when you wanted local (or the reverse)**
- The mode is routed by `COGNEE_BASE_URL`: configured anywhere (env file or shell) → cloud; otherwise → local. An exported `COGNEE_BACKEND=local` / `=cloud` overrides that for the terminal — see [Which mode wins](#which-mode-wins-and-how-to-switch).
- `unset COGNEE_BASE_URL` does **not** go local: the env file re-injects the URL at the next launch. Export `COGNEE_BACKEND=local` instead.
- Check what the terminal actually resolved: the status line's mode field shows it live, and `doctor.py` prints the decision with its cause (`Mode: Local — forced by COGNEE_BACKEND=local`).
- If a mode seems stuck, check for a forgotten `COGNEE_BACKEND` / `COGNEE_CLAUDE_BACKEND` export in the shell or in `~/.cognee/.env` — the plugin-specific name silently beats the shared one.

**Recall returns empty but data was ingested**
- Recall is auto (the server picks the best-matching dataset, or searches every readable one when it cannot narrow; routing needs a cognee 1.6.6 server, and an older one always searches every readable dataset) unless you restricted it to one by picking or pinning a dataset or by setting `COGNEE_PLUGIN_RECALL_MODE=pinned`; then it reads only that one (the one in the status line). `switch-dataset.py auto` lifts the restriction.
- Data written via the Python SDK or `client.py` goes to `default_dataset` by default, if dataset not otherwise specified.
- To verify, call the recall API directly without a dataset filter: `curl -X POST "$COGNEE_BASE_URL/api/v1/recall" -d '{"query":"..."}'`

**Session not resolving / wrong session shown**
- Check `~/.cognee-plugin/claude-code/sessions/<host_session_id>.json` — this is the map file for your terminal.
- If it's missing, SessionStart may not have completed; check `~/.cognee-plugin/claude-code/hook.log`.

**Unauthorized / key errors**
- Check `~/.cognee-plugin/api_key.json`. Delete it to force a re-mint.
- Relevant logs: `api_key_cached`, `api_key_minted`, `agent_register_result`.

**Missing session key at startup**
- If the payload session key is missing, SessionStart refuses registration.
- Relevant logs: `session_key_resolved`, `missing_payload_session_id`.

**Final sync diagnostics**
- Check `~/.cognee-plugin/claude-code/hook.log` and `~/.cognee-plugin/claude-code/exit-watcher.log`.
- Relevant logs: `sync_deferred_to_shutdown_worker`, `final_sync_once_*`, `agent_unregister_result`.

## Configuration reference

Config precedence:
1. env vars (shell exports)
2. `~/.cognee/.env` (one-time setup file, shared with the Codex plugin; loaded into the environment at process start, so every env var below can live here)
3. defaults

There is no `config.json`. Older versions wrote `~/.cognee-plugin/claude-code/config.json` and SessionStart read a `base_url` from it while the per-turn hooks did not, so a stale URL there could point the two halves of the plugin at different servers. SessionStart now deletes a leftover file; put everything in `~/.cognee/.env` instead.

One exception sits above all three layers: the `COGNEE_BACKEND` / `COGNEE_CLAUDE_BACKEND` mode switch. When exported, it pins the mode regardless of where the connection variables are defined — forced local ignores a configured `COGNEE_BASE_URL` entirely (it is scrubbed from the process environment), and forced cloud stays cloud even when the URL is missing. See [Which mode wins](#which-mode-wins-and-how-to-switch).

`~/.cognee/.env` is created with a commented template on first session start (permissions `0600`; the path can be overridden with `COGNEE_ENV_FILE`). Run `doctor.py` to see which keys the file defines, which are overridden by shell exports, and — in the mode row — whether a backend switch forced the mode decision.

### Managing the env file

`~/.cognee/.env` is a plain dotenv text file. Every env var in the table below can live in it, and you can manage it entirely from the command line — or open it in any editor.

**Add or change a variable without an editor** — append it. When a key appears more than once, the **last value wins**, so appending the same key again with a new value is also how you *change* it:

```bash
echo 'COGNEE_PLUGIN_DATASET="my-project-memory"' >> ~/.cognee/.env
```

```powershell
Add-Content "$env:USERPROFILE\.cognee\.env" 'COGNEE_PLUGIN_DATASET="my-project-memory"'
```

For secrets (`COGNEE_API_KEY`, `LLM_API_KEY`), prefer the editor route below — an `echo` puts the key into your shell history.

**Edit the file manually** — open it in any editor:

```bash
nano ~/.cognee/.env          # or vim, code, open -e (macOS)
```

```powershell
notepad "$env:USERPROFILE\.cognee\.env"
```

Since the file starts as a commented template, editing usually means uncommenting a line and filling in your value. The format:

```bash
# Comments start with '#'; blank lines are ignored.
COGNEE_BASE_URL="https://your-instance.cognee.ai"
COGNEE_API_KEY=ck_abc123                # quotes are optional
export LLM_API_KEY="sk-..."             # a leading 'export ' is tolerated, so
                                        # shell profile lines paste verbatim
```

Keys are letters, digits, and underscores. Values are taken literally — no `$VAR` interpolation, no multi-line values. Malformed lines are skipped silently, never fatal, and process-critical variables (`PATH` and friends) are ignored by design.

**Remove a variable** — delete (or comment out) its line in the editor. To switch modes you usually don't need to remove anything: keep both modes' variables in the file and export the switch instead — `export COGNEE_BACKEND=local` (see [Which mode wins](#which-mode-wins-and-how-to-switch)). Remove the `COGNEE_BASE_URL` line only when you want local to become the permanent default for every terminal.

**Apply and verify** — changes take effect on the next `claude` launch: the session registers on its server at start. Hooks re-read the file in every process, so a `COGNEE_BASE_URL` edited mid-session is detected: the next prompt shows a one-time notice naming the old and new server, and a new session applies the change. If a value seems to be ignored, check whether the same variable is `export`ed in your shell: real exports always win over the file. The doctor's **Env File** row lists which keys the file defines and flags any that a shell export is overriding.

| Key | Env var(s) | Default | Notes |
|---|---|---|---|
| `dataset` | `COGNEE_PLUGIN_DATASET` | `agent_sessions` | Dataset for writes at launch. It does not restrict recall (see `COGNEE_PLUGIN_RECALL_MODE`). `auto` is reserved: the default dataset. `/cognee-memory:cognee-switch-datasets` changes it mid-session (config value is informational-only) |
| — | `COGNEE_PLUGIN_RECALL_MODE` | `auto` | The recall mode a session starts in: `auto` (the server picks the dataset) or `pinned` (recall restricted to the session's dataset). Any other value is `auto`. `switch-dataset.py pin` / `auto` or a switch overrides it for the session |
| `session_id` | `COGNEE_SESSION_ID` | auto-generated per launch | Override to resume a named session |
| `session_strategy` | `COGNEE_SESSION_STRATEGY` | `per-directory` | `per-directory`, `git-branch`, `static` |
| `session_prefix` | `COGNEE_SESSION_PREFIX` | `cc` | Prefix for auto-generated session IDs |
| `base_url` | `COGNEE_BASE_URL` | unset | Set to enable managed endpoint mode |
| `managed_endpoint` | `COGNEE_MANAGED_ENDPOINT` | unset | `true` = the URL is an externally managed deployment: never boot a local fallback on its port; outages fail loudly |
| `api_key` | `COGNEE_API_KEY` | unset | API key; auto-minted if absent in local mode |
| mode switch | `COGNEE_BACKEND` | unset | `local` or `cloud` — pins the terminal's mode, overriding the URL rule; flips the Claude Code **and** Codex plugins |
| plugin-only mode switch | `COGNEE_CLAUDE_BACKEND` | unset | Same, for this plugin only; beats `COGNEE_BACKEND` |
| local URL override | `COGNEE_LOCAL_API_URL` | `http://localhost:8011` | Local API base URL |
| local LLM | `LLM_API_KEY`, `LLM_MODEL` | unset | Required for local mode runtime |
| idle watcher poll | `COGNEE_IDLE_POLL` | `10` | Idle watcher poll interval in seconds |
| improve cooldown | `COGNEE_IMPROVE_COOLDOWN` | `86400` (24 h) | Minimum seconds between auto improves of one session |
| auto-improve threshold | `COGNEE_AUTO_IMPROVE_EVERY` | `150` | Stored tool calls/stops between automatic improves (`0` disables) |
| improve submit timeout | `COGNEE_IMPROVE_SUBMIT_TIMEOUT` | `420` | Read timeout for the improve POST |
| learning-value judge | `COGNEE_LEARNING_JUDGE` | unset (`off`) | `observe` or `on`: [ask the judge after each request](#learning-from-a-request-right-away); `on` runs `improve` when it says `learn` |
| judge threshold | `COGNEE_LEARNING_JUDGE_THRESHOLD` | unset (the server's) | Probability from 0 to 1 at which the judge decides `learn` |
| judge improve gap | `COGNEE_LEARNING_JUDGE_IMPROVE_GAP` | `600` | Minimum seconds between judge-triggered improves of one session |
| recall minimum prompt length | `COGNEE_RECALL_MIN_PROMPT_CHARS` | `5` | Prompts shorter than this (surrounding whitespace not counted) skip the per-prompt recall. Values below `5` or non-numeric fall back to `5`. Capture is unaffected. |

### Per-operation timeouts

The `/api/v1/agents/connections/me` identity lookup has a 15-second client timeout
in both runtime resolution and the explicit-search fallback. Prompt recall resolves
its session locally and keeps its separate 45-second cloud budget.

Each operation has its own client timeout, tunable independently (all in seconds):

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_RECALL_BUDGET` | `45` cloud / `20` local | Whole-recall deadline in seconds for the per-prompt lookup; a scope that overruns contributes no hits |
| `COGNEE_RECALL_SLOW_BUDGET` | `5` | Per-prompt recall deadline after `COGNEE_SLOW_STREAK_THRESHOLD` (default `3`) consecutive timeout-only prompts. It lasts `COGNEE_SLOW_STREAK_WINDOW` seconds (default `600`) or until a recall answers; then one prompt tries the full budget again, and each re-test that times out doubles the window, up to an hour |
| `COGNEE_INJECT_MAX_CHARS` | `9000` | Maximum serialized hook output, including headers and notices. Values are clamped to `1024`–`9000` so the JSON envelope and visibility header fit; whole memory entries are dropped first. |
| `COGNEE_RECALL_PASSAGE_CHARS` | `1200` | Per-passage cap, cut at a paragraph break and marked with how much was cut; `0` disables this trimming. The final output still obeys `COGNEE_INJECT_MAX_CHARS`. |
| `COGNEE_RECALL_CONTEXT_CHARS` | `0` | Optional passage-trimming budget, disabled by default. The final `COGNEE_INJECT_MAX_CHARS` cap drops whole entries, including entities and facts when necessary; graph facts have priority over passages. |
| `COGNEE_RECALL_TIMEOUT` | `120` | Client timeout for an explicit search (`cognee-search`); the per-prompt lookup uses `COGNEE_RECALL_BUDGET` instead |
| `COGNEE_REMEMBER_TIMEOUT` | `120` | Client timeout for the explicit remember submit POST; with `COGNEE_REMEMBER_BACKGROUND` on (the default) it returns once the work is queued |
| `COGNEE_REGISTER_TIMEOUT` | `15` | Client timeout for the session register call (session start and dataset switch) |
| `COGNEE_REACHABLE_TIMEOUT` | `2` | Client timeout for the `/health` probe that gates a session sync; raise it for a backend whose `/health` is slow, or every sync is skipped as unreachable |

### Capture retry receipts

Cloud captures persist a unique `client_event_id` with each spool entry. When the
server advertises `capture_idempotency_v1`, the worker pins the complete request
before its first POST and reuses it after an uncertain response. It requires the
matching server receipt before removing the queued event. Separate identical
events keep separate IDs. A changed-payload conflict is retained in `spool/expired`
for inspection instead of being retried indefinitely.

This guarantee requires a server with the SQL capture-receipt contract. Older or
unsupported backends keep the existing best-effort verification path. Already
ambiguous legacy events cannot acquire server idempotency retroactively.

### Automatic capture controls

Bash capture excludes actual plugin/CLI invocations, not commands that merely
mention Cognee in a repository path, search pattern or Python import. Successful
read-only inspections are low signal; grep/rg exit 1 with no stderr is also an
inspection. Failures, tests/builds, changes, heredocs and compound pipelines are
retained. Ambiguous sed/awk programs and mutating options are retained conservatively.
`COGNEE_CAPTURE_DENY_TOOLS=Bash` opts out of Bash capture entirely.
`/cognee-report` shows per-session captured, skipped-self and skipped-low-signal
counts. Captured includes buffered writes; confirmed saves remain a separate metric.

Set these in `~/.cognee/.env` or the host environment. Shell environment values
win over the shared file. Changes apply when a new hook process starts.

| Variable | Default | Effect |
|---|---|---|
| `COGNEE_CAPTURE` | `true` | Set `false` to disable automatic prompt, answer and tool capture, including buffered replay. Recall and explicit remember remain available. |
| `COGNEE_CAPTURE_TOOLS` | all registered tools | Pipe-separated allowlist of tool names, globs or `Tool(prefix:*)` command matchers, e.g. `Bash(git:*)\|Bash(pytest:*)\|Read\|Edit`; everything else is not captured. |
| `COGNEE_CAPTURE_DENY_TOOLS` | empty | Same syntax, applied after the allowlist: a matching call is not captured, e.g. `Bash(rg:*)\|Bash(grep:*)\|Bash(cat:*)` keeps every Bash call except search and inspection. |
| `COGNEE_CAPTURE_DENY_PATHS` | sensitive file patterns | Comma-separated patterns or a JSON array extending the built-in `.env`, credential and private-key exclusions. |
| `COGNEE_CAPTURE_REDACT` | `true` | Redacts common credentials, authorization values, database URLs and private-key blocks before truncation, persistence or upload. `false` turns these patterns off; `<private>` spans are removed regardless. |
| `COGNEE_CAPTURE_REDACT_PATTERNS` | empty | JSON array of additional regular expressions. Invalid expressions prevent the affected content from being captured. |

`Tool(prefix:*)` borrows Claude Code's permission spelling: `Bash(git:*)` matches a
Bash call whose command, after leading whitespace, is `git` or starts with `git `
followed by anything. It is a prefix test on the first word, not a shell parser, so
`gitx` does not match and `cd x && git status` is seen as `cd`. A bare name such as
`Bash` keeps matching every call of that tool, and `[...]` remains an fnmatch
character class. A pattern that is not understood (`Bash(rg)`, `Bash()`) switches
automatic capture off and is reported on the next prompt, instead of silently
matching nothing. Both variables also accept a JSON array of strings.

Redaction is best effort. The master switch is the strict control for repositories
where automatic content capture is inappropriate. Disabling capture does not erase
existing memory or retained buffers; use the forget workflow to remove stored data.
Sensitive-path exclusions inspect structured tool path arguments, not arbitrary
shell command syntax.

#### Private spans

Wrap anything you don't want remembered in `<private>…</private>`, in a prompt or in
text you ask Claude to remember:

```
Deploy with the staging key <private>the value is in 1Password under "staging"</private>.
```

The span is replaced with `[private]` before the text is written to a plugin file or
log, sent as a recall or search query, or stored, and the text around it is kept.
This applies to automatic capture and to explicit remember (`/cognee-remember`,
`/cognee-handoff`) alike, and neither `COGNEE_CAPTURE` nor `COGNEE_CAPTURE_REDACT`
turns it off. Spans don't nest: each `<private>` ends at the next `</private>`, so an
opener inside a span is hidden with it, and text between two spans is kept. A span may
cross lines and its tags may carry attributes (`<private reason="x">`). An opener with no
closing tag is left as plain text, so close every span you open. The secret patterns
above then run on what is left.

Two limits: Claude itself still sees the span in the live turn, and a `--file` upload
(`cognee-remember.sh --file`) is sent byte for byte.

### HTTP backend compatibility

The memory data plane uses `/health` for reachability. A 404 from optional agent
registration/unregistration is logged as an unsupported lifecycle API and does not
prevent session startup. Authentication errors (401/403), transport failures and
server errors remain failures. Prompt recall has an elapsed-time deadline in
addition to socket timeouts; late read results are discarded.


### Project tags and companion sessions

`COGNEE_PROJECT_NODE_SET=auto` tags captured QA and traces with a readable project
name plus a hash of the canonical path; a fixed value provides an explicit tag.
The setting is pinned for the session, including buffered writes and detached
improve workers. The backend must expose `node_set` on typed QA/trace entries and
preserve it through improve. Older backends leave capture queued with an explicit
`project_memory_prepared` error instead of silently losing the tags. When the check
gets no answer (a timeout, a connection error, a reply that is not JSON, HTTP 408,
429 or 5xx), capture stays queued and the next hook that writes, drains or
recalls checks again after 30 s, 2 min, then every 10 min; nothing is sent
untagged, and session start says once that the session's memory is queued. Any
other HTTP status on the check (a server that hides `/openapi.json`, say) is an
answer: capture stays queued with an explicit `project_memory_prepared` error.
The check only ever runs after session setup has: a hook never runs it first,
so a session is never bound to a key or dataset that is not final yet.

When a session names a project, **graph recall is scoped to it**: every prompt's
graph lookup sends `node_name=[<project>, <shared sets>]` (OR-joined), so other
projects' documents and sessions stop crowding the hits. Session and trace
recall are keyed by session and stay unfiltered, and the code lane is never
filtered. Scoping needs nothing new from the backend, so a recall-only project
name works where capture tagging is not available yet.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_RECALL_PROJECT_NODE_SET` | unset | Names the project for **recall only**, without tagging capture. `COGNEE_PROJECT_NODE_SET` wins when both are set; `auto`, `off` and blank are ignored. |
| `COGNEE_RECALL_SHARED_NODE_SETS` | `global,user_context` | Comma-separated node sets every project may read. `user_context` keeps what `cognee-remember` saved about you (preferences, facts) recallable in every project. |
| `COGNEE_RECALL_PROJECT_SCOPE` | `true` | Set `false` to keep project tagging on capture but leave recall unfiltered. |

`COGNEE_SESSION_COMPANION_DATASET=true` asks the backend to provision
`<primary>-agent_sessions`. Writes and improve use the companion only after the
server attests its permission snapshot. Graph recall reads both datasets in
separate requests so primary graph reads do not conflict with the session binding.
Unsupported routes, insufficient rights, collisions and permission mismatches
fall back to the primary. The client never reads local SQL tables for remote ACLs.

These options require the server project-tags/session-companion extension. The
companion endpoint currently requires the primary owner and copies an ACL snapshot;
later sharing changes must be reconciled explicitly. Connection credentials are
hashed in the local decision record, and a changed principal cannot reuse it.
Defaults remain off. Start a new host session when changing project routing policy.

Cloud sessions read a distilled project digest from `context-cache/<dataset-id>.json` at
startup without a network request. The worker refreshes it after confirmed improve and
at most every 30 minutes while active. Caches older than 24 hours or from another tenant
or credential are ignored. Resuming a conversation skips the digest. The digest is capped
at 6,000 characters and seeds the injection ledger. Its sources are the `agent` guidance
profile and graph node sets `session_learnings` and `project_docs`; raw turns are excluded.

Discovery on the configured 1.6.3 tenant found both guidance and distilled graph context,
but no `session_summaries` records. Structured last-session prose therefore depends on
the WS7 server release; measured prior-session statistics are available independently.

Cloud trace capture skips Read, Grep and Glob plus successful Bash commands with empty
output. These skips remain visible as `traces_skipped` in session statistics. Bash errors and
nonempty output remain eligible for capture under the configured capture policy.

Structured summaries and guidance usage tracking require a server release advertising
`session_summary_v1` / `context_usage_v1` in `/health`. The cache records the actual server
version and checks capabilities before using those fields; it does not assume a future
version number guarantees deployment. Current 1.6.3 tenants fall back to distilled facts
and measured session statistics. After deployment, manually review ten sessions for
usefulness; the extractor keeps its five-lesson per-batch cap. The seven useful entries per session
criterion is measured across batches and remains a manual rollout acceptance check.

### Telemetry

The plugin sends anonymous usage telemetry, the same way the cognee SDK does: on by
default, to the same endpoint, and off with the same switch.

**Turn it off:** set `TELEMETRY_DISABLED=1` in `~/.cognee/.env` or in your shell. It is also
off when `ENV` is `test` or `dev`. The local cognee server the plugin starts reads the same
variable, so one setting covers both.

**What is sent.** Two events, `Plugin Session Started` and `Plugin Session Ended`, each with:

- the plugin version, the host (`claude-code`), the operating system and the Python version;
- a random machine id (`~/.cognee/.persistent_id`, shared with the SDK) and a random plugin
  id (`~/.cognee-plugin/.anon_id`), neither derived from anything about you;
- at start: how the session began (`startup`, `resume`, `clear`, `compact`), whether the
  server is `local` or `cloud`, and whether coding memory is on;
- at end: the session's counters (recalls, hits, entries injected, saves, improves landed
  and the others in `_session_stats.COUNTERS`). Numbers only.

**What is never sent:** prompts, answers, tool calls, file paths, repository, dataset or
session names, memory text, API keys. The code accepts only numbers, booleans and a fixed
list of words as event values (`scripts/_telemetry.py`), so a new event cannot carry text
by accident.

**How.** A hook never waits on the network: it appends the event to
`~/.cognee-plugin/claude-code/telemetry/queue.jsonl` and starts a detached process that
posts the queue. Events that could not be posted are tried again at the next session start
or end; they are dropped after seven days or when the queue passes 256 KB, oldest first.

### Evaluating memory delivery

Ask “evaluate Cognee”, “how is Cognee performing”, “is Cognee worth it” or
“did the update help” to use `/cognee-report`. Standup and digest requests retain
their activity-summary skills. Matching evaluation prompts receive one short
report hint within the existing injection budget; `COGNEE_REPORT_HINT=false`
disables it.

The report leads with **What Cognee did for you**, per-session delivery evidence,
quality bars for reliability, usefulness, cost and hygiene, the measured scorecard,
then the unchanged grade. There is no latency bar or "Needs attention" section;
latency measurements remain in the scorecard.
`report --full` shows the original complete recommendation layout;
`report --ascii` uses #/- score bars; `--format markdown` fences the bars.
Delivery segments classify each recall once (zero hit, fully in transcript,
fully repeated, then new graph/session context). Missing evidence is explicitly
unmeasured. Historical clipped text gives a lower-bound novelty estimate.
Each session also gets a `receipts:` line counted from the recall receipts recorded
inside the window: injected, already in context, over budget and unavailable entries,
plus scope failures such as `graph timed out on 1 of 3 recalls`.
Delivery does not prove that memory changed an answer. Failed gates and low-n
metrics are never hidden or converted to a positive grade.
The internal team-skills `cognee-eval` is retained only for legacy Notion export.
