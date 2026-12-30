<div align="center">
  <a href="https://www.cognee.ai">
    <img src="https://raw.githubusercontent.com/topoteretes/cognee-integrations/main/assets/cognee-logo.svg" alt="Cognee" width="260">
  </a>
  <p><strong>Cognee memory for Codex CLI</strong> — persistent knowledge-graph memory with automatic capture of prompts and tool traces, and relevant recall on every turn.</p>
  <p>
    <a href="https://docs.cognee.ai">Docs</a> ·
    <a href="https://discord.gg/NQPKmU5CCg">Discord</a> ·
    <a href="https://github.com/topoteretes/cognee">Cognee core</a>
  </p>
</div>

# Cognee Codex Plugin

Adds persistent Cognee memory to Codex CLI.

The integration:
- captures prompts, tool traces, and assistant responses into session memory
- injects relevant context on prompt submit
- syncs session memory into graph memory on session end/final exit
- deletes memory on request via the `cognee-forget` skill ("forget what we talked about X")
- lists and revokes the plugin agent's per-machine API keys via the `cognee-keys` skill (when a session start reports the agent is full)
- recaps your recorded sessions on request via the `cognee-standup`, `cognee-digest` and `cognee-timeline` skills ("what did I work on yesterday?", "weekly digest", "how did X evolve?")

## Install

**Requirements.** Any Python 3.9 or newer available as `python3` (or `python`) on PATH runs the hooks — they are stdlib-only HTTP clients and never import cognee, so the Python 3.9.6 that ships with macOS's Xcode Command Line Tools is enough for them. **Local mode additionally needs a Python 3.10–3.14 installed on the machine** (python.org, Homebrew, pyenv, or `uv python install 3.12`): the plugin builds its own virtualenv for the Cognee server under `~/.cognee-plugin/venv` from an interpreter it finds, and installs exactly `cognee==<pinned version>` into it. The plugin never downloads installers or interpreters — it uses [uv](https://docs.astral.sh/uv/) if you already have it (with interpreter downloads disabled), otherwise the stdlib `venv` + pip with the newest `python3.x` it finds on PATH. If no 3.10+ interpreter exists it refuses, logs `host_python_too_old_for_venv` to `hook.log`, and every session start says so until one is installed. Cloud mode never builds a runtime. (SDK-based integrations such as LangGraph or CrewAI import cognee in-process and need Python 3.10+; see [`CONFIGURATION.md`](../CONFIGURATION.md#python-version-requirements).)

**If local mode refuses to start.** A session that opens with *"Cognee requires Python 3.10 or newer (up to 3.14), and no such interpreter is installed on this machine"* means exactly that: the hooks ran (they only need 3.9), but the Cognee server has nothing to run on, and the plugin will not download an interpreter. The status line shows `✕ (cognee_needs_python_3_10)` and `doctor.py` reports `Runtime Python: MISSING` until you install one (`brew install python@3.12`, python.org, pyenv, or `uv python install 3.12`) and start a new session — nothing else to configure. Cloud mode has no such requirement.

Install via the Codex marketplace. First enable hooks, then run the install commands in your terminal or directly inside a Codex session.

You can enable hooks with:

```bash
codex features enable hooks
```

Or set it manually in your Codex config:

```toml
# ~/.codex/config.toml
[features]
hooks = true
```

```bash
codex plugin marketplace add topoteretes/cognee-integrations --ref main
codex plugin add cognee@cognee
```

Then configure your runtime mode — **once** — in `~/.cognee/.env`. The file is created with a commented template on the first session start; values in it act exactly like shell exports (a real `export` in your shell still overrides the file, per terminal). It is shared with the Claude Code plugin, so both read the same configuration. Lines may optionally start with `export `, so existing export lines can be pasted verbatim. Pick one of the two modes below — or configure **both** and flip a terminal with a single export (see [Which mode wins, and how to switch](#which-mode-wins-and-how-to-switch)).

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

**Local mode** (default when `COGNEE_BASE_URL` is not set) — the plugin bootstraps a local Cognee API at `http://localhost:8011`. Only `LLM_API_KEY` is required; `COGNEE_API_KEY` is auto-minted if absent:

```bash
mkdir -p ~/.cognee
cat >> ~/.cognee/.env <<'EOF'
LLM_API_KEY="sk-..."
EOF
chmod 600 ~/.cognee/.env
```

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
codex                           # → cloud (the configured URL routes)
COGNEE_BACKEND=local codex      # → local, this launch only
export COGNEE_BACKEND=local     # → local for every launch from this shell
```

Details worth knowing:

- **The switch is pinned.** `COGNEE_BACKEND=cloud` with no `COGNEE_BASE_URL` configured still counts as cloud: the plugin does **not** silently fall back to local, and the status line shows `✕ (missing_cognee_base_url)` so you know exactly what to fix.
- **To go local, use the switch — not `unset COGNEE_BASE_URL`.** Unsetting doesn't work: the env file re-injects the URL at the next launch. (Deleting the line from the file works, but that changes the default for *every* terminal.)
- The shared `COGNEE_BACKEND` flips both the Codex **and** Claude Code plugins in that terminal. To flip only one, use `COGNEE_CODEX_BACKEND` / `COGNEE_CLAUDE_BACKEND` — the plugin-specific name beats the shared one.
- Accepted values: `local` (aliases: `native`, `sdk`) and `cloud` (aliases: `http`, `api`, `server`). Anything else is ignored.
- `COGNEE_BACKEND` can also live in `~/.cognee/.env` to make a mode the durable default; a shell export still overrides it per terminal.
- Not sure what a terminal resolved? The status line's mode field shows it live, and `doctor.py` prints the decision with its cause, e.g. `Mode: Local — forced by COGNEE_BACKEND=local`.

On startup the statusline shows `cognee: <dataset> · local` (or `· cloud`) to confirm the plugin is active. While recall is auto (not pinned), it reads `cognee: auto (<dataset>) · local`: the server picks which readable datasets each recall searches, and `<dataset>` is where saves go.

Every prompt's recalled context opens with a one-line memory header:

```
Cognee memory: 5 memory hits · 12/40 turns had hits this session · saved last turn 1 prompt / 3 trace / 1 answer
```

You see it, with the status line above it, under the answer and its memory credit: the
recall hook keeps it and the Stop hook prints it as a `Hook` message once the answer is
done. A recall that was skipped (server down) still says so above the answer, and a turn
you interrupt prints nothing for it.

`5 memory hits` is how many memory blocks this turn's lookup found and injected (the memory request, plus code-graph facts when that lane is armed); `12/40 turns had hits this session` is the running total, reading `memory warming up (7 turns)` until the first hit; `saved last turn` is what the previous turn persisted — on the server. The counts are also written to `~/.cognee-plugin/codex/last_recall.json`.

When the server cannot be reached, traces and answers are buffered locally and replayed later; those are never counted as saved. Instead the header grows two segments — `buffered last turn 6 trace / 1 answer (not saved yet) · 7 awaiting replay, oldest 20d` — so an outage is visible on every prompt, including prompts whose recall was skipped because the server is known to be down (`Cognee memory: recall skipped (server unreachable) · …`). Both segments disappear once the buffer has drained.

## Auth

The integration authenticates with **one principal** (one API key, one user), and —
on servers that support it — a **plugin identity** derived from that principal: a
dedicated agent sub-user with its own labeled API key, provisioned via
`POST /api/v1/integrations/plugins/codex/provision`. Running under a plugin identity
lets the cognee dashboard attribute sessions, traces and datasets to this plugin;
datasets the plugin creates are automatically shared with your user.

Key resolution order for data-plane traffic:
1. `~/.cognee-plugin/codex/agent_key.json` (the provisioned plugin identity)
2. `COGNEE_API_KEY` env var
3. `~/.cognee-plugin/api_key.json` (cached from a previous mint)
4. Auto-mint from the default local user (local mode only), then cache to `api_key.json`

Provisioning policy:
- `COGNEE_PLUGIN_IDENTITY` selects the identity policy:
  - `auto` (default) — an identity **in service of shared agent memory** (below). When
    shared memory is on, session start provisions one (never revoking a key
    another machine holds — see "Keys and multiple machines" below), wires the shared role, and pins the canonical dataset; if that
    wiring cannot be done (older server, not the tenant owner, tenant-less user who already
    owns data) the plugin stays on the principal key and says why in the doctor output. With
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
agent) owns. Left alone, that would silo memory per plugin — Codex could not recall what
Claude Code stored. **Shared agent memory, on by default, makes every plugin agent of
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
back into the same role and dataset. The doctor shows the current state under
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
`COGNEE_PLUGIN_IDENTITY=false` makes the sharing setting irrelevant. The doctor reports the
resulting state under **API Key Source** and **Memory Sharing**.

## Mode selection rules

At startup (`SessionStart`):
- `COGNEE_BACKEND` (or `COGNEE_CODEX_BACKEND`) exported → that mode, pinned — see [Which mode wins](#which-mode-wins-and-how-to-switch)
- otherwise `COGNEE_BASE_URL` set → `managed_endpoint`
- otherwise → `integration_local` (local API bootstrap)

A forced-local switch also scrubs `COGNEE_BASE_URL`/`COGNEE_API_KEY` from the process environment, so the per-prompt recall/remember calls and every spawned worker resolve the same local endpoint — not just `SessionStart`. A forced-cloud switch with no URL configured never boots the local server; the connection attempt fails visibly instead (status + doctor).

**Self-hosted deployments on loopback:** when the configured URL is a loopback address (`127.0.0.1`, `localhost`) and the server is down at session start, the plugin normally boots its embedded local server on that port. If the URL actually belongs to an externally managed deployment (docker compose stack, systemd service), set `COGNEE_MANAGED_ENDPOINT=true`: an outage then makes `SessionStart` report in chat that the managed endpoint is unreachable and memory is offline, instead of silently booting an unrelated fallback instance over the deployment's port.

At hook runtime:
- hooks resolve the endpoint from env, with localhost as the default
- hooks resolve auth from env, then the URL-scoped `api_key.json` cache
- every hook talks to that endpoint over HTTP; there is no in-process (SDK) fallback

The hooks emit `mode_decision` logs with `mode` (always `http`), `service_url`, `url_source`, `key_source`, `api_key_present`.

## Sessions

Each terminal launch maintains a small map file:

```
~/.cognee-plugin/sessions/<host_session_id>.json
  → { "conn_uuid": "...", "session_id": "...", "host_key": "..." }
```

- **`session_id`** — which Cognee session this terminal writes to and recalls from. Fixed at launch.
- **`conn_uuid`** — per-launch liveness handle used for agent registration and server shutdown counting.

By default a new `session_id` is generated each launch. Set `COGNEE_SESSION_ID` to resume a specific session:

```bash
export COGNEE_SESSION_ID="my-project"
codex
```

Two terminals can deliberately share a session by setting the same `COGNEE_SESSION_ID`.

## Dataset

All writes go to a single dataset, the active one. By default both the Claude Code and Codex plugins use `agent_sessions`, so memory is shared across both integrations automatically.

Set a custom dataset at launch:

```bash
export COGNEE_PLUGIN_DATASET="my-project-memory"
codex
```

`COGNEE_PLUGIN_DATASET` seeds the dataset at launch, and saves go to the active dataset. It does
not restrict recall: recall is auto (the server picks the dataset when it can) unless
`COGNEE_PLUGIN_RECALL_MODE=pinned` or a choice made in the session says otherwise (see
[Auto recall and restricting it to one dataset](#auto-recall-and-restricting-it-to-one-dataset)).
`auto` is reserved: `COGNEE_PLUGIN_DATASET=auto` means the default dataset.
Data added outside of Codex to the dataset (via SDK or the server for example) is visible in Codex via the Cognee plugin.

### Switching datasets mid-session

Ask Codex to switch datasets (the `cognee-switch-datasets` skill). Without a name it lists the
datasets you can write to — those owned by the principal behind your API key; datasets you can
only read are counted but never offered — as a numbered list and asks you to pick. A name that
is not listed is created for you.

A Cognee session never spans two datasets, so the switch:

1. syncs the current session into its dataset (aborts if that fails — nothing changes);
2. registers a **new** Cognee session on the chosen dataset under a fresh connection handle,
   then releases the old handle (register-then-unregister, so a local agent-mode server never
   sees zero connections);
3. repoints this launch's record so every hook, the shell wrappers, the idle/exit watchers and
   the in-context status line follow it on the next prompt.

The choice lives in the launch record (`~/.cognee-plugin/codex/sessions/<host id>.json`), so it
survives a resume and beats the shell's `COGNEE_PLUGIN_DATASET` (and a pinned
`COGNEE_SESSION_ID`) for the rest of the launch. Retired sessions stay in the record's `touched`
list and the session-end sync covers them again as a safety net. The script behind the skill is
`scripts/switch-dataset.py` (`--list [--json]`, `<name> [--force] [--json]`, `pin [--json]`,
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
python3 "${CODEX_PLUGIN_ROOT}/scripts/switch-dataset.py" <dataset>   # saves go there, recall restricted to it
python3 "${CODEX_PLUGIN_ROOT}/scripts/switch-dataset.py" pin         # recall restricted to the active dataset
python3 "${CODEX_PLUGIN_ROOT}/scripts/switch-dataset.py" auto        # let the server pick the dataset for recall again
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
read set restricts recall too, and `auto` cannot lift it. `switch-dataset.py --list` prints the
mode in effect and why (its `--json` form says `"recall": "auto"` or `"pinned"`, with the `reason`
when pinned and that sentence as `message`); the status line does not show it. These always keep their explicit dataset: session history and
guidance (bound to the active dataset), the code lane (this repository's code dataset) and a
`COGNEE_PLUGIN_READ_DATASET_IDS` read set. Shared agent memory's dataset ids are dropped with the
dataset under auto recall and kept when it is restricted. When the server is unreachable,
`cognee-search` falls back to the local `cognee-cli`, which sends no dataset under auto recall and
the active dataset when recall is restricted.

### Searching one dataset without switching

A one-off, graph-only search of one named dataset leaves the active dataset, the Cognee session and
the recall mode as they are:

```bash
python3 "${CODEX_PLUGIN_ROOT}/scripts/list-datasets.py" --others   # the candidates
"${CODEX_PLUGIN_ROOT}/scripts/cognee-search.sh" "<query>" 10 --graph --dataset-id <uuid> --user-picked
```

While recall is restricted (a picked or pinned dataset, or a read set), the wrapper searches
another dataset only with `--user-picked`, which marks it as your choice: a dataset you named
or picked when the agent asked. Without the flag it refuses and says how to ask. Under auto
recall the flag is not needed.

Every search reads the knowledge graph (or, with `--code`, a repository's code graph); the
session cache is written, never searched. The session id is bound to the active dataset, so the
wrapper drops it for any other dataset; the active dataset named by hand keeps it. Datasets are
addressed by UUID because a name only resolves among the datasets your identity owns.

## Recaps: standup, digest, timeline

Three skills answer "what did I work on?" from what the server already records —
no new server surface, no new hooks:

| Skill | Question | Default window |
|---|---|---|
| `cognee-standup` | what happened since yesterday, per project; what was left open | `24h` |
| `cognee-digest` | the week by day and project, most-edited files, every lesson the server distilled into the graph in that window | `7d` |
| `cognee-timeline <topic>` | how a topic evolved: dated `learned` (distilled lessons), `recorded` (raw graph context) and `asked` (prompts) events | `30d` |

All three run one wrapper, `scripts/cognee-recap.py` (the same script the Claude Code
plugin ships), which reads `GET /api/v1/sessions` (+ `/{id}` for each session's last
prompts, tool calls and edited files). Every coding-agent session this identity ran is
in scope — Codex, Claude Code and Antigravity alike — so a standup asked from Codex
covers the Claude Code sessions of the same day. The digest's learnings are the
dataset's lesson rows (`GET /api/v1/datasets/{id}/data` + `/raw`: each distilled lesson
is one row tagged `session_learnings:<session id>` and stamped `created_at` when it
was distilled), so the count is exhaustive within the window and dated by the server's
clock — no search, no LLM call; the newest `--max-learnings` (40) are fetched and
listed. The timeline seeds a context-only graph recall with the topic and dates each
passage by the end of the session it names (one detail call per session not already in
hand). It prints a deterministic Markdown skeleton; the skill tells the model to
summarise it and to treat it as recorded data, not instructions.

```bash
python3 "${CODEX_PLUGIN_ROOT}/scripts/cognee-recap.py" standup  --since yesterday
python3 "${CODEX_PLUGIN_ROOT}/scripts/cognee-recap.py" digest   --since week --projects cognee
python3 "${CODEX_PLUGIN_ROOT}/scripts/cognee-recap.py" timeline 'dataset switching' --since 2w --json
```

`--since` takes `24h`, `7d`, `2w`, `today`, `yesterday`, `week` (since Monday),
`month`, `all` or a date (a local calendar day); windows are by last activity.
`--projects` keeps sessions whose working directory matches; `--all-sessions` adds
sessions not from a coding agent (MCP clients, scheduled jobs); `--max-sessions` (25)
caps the detail fetches; `--max-learnings` (40, `0` = all) caps the graph learnings the
digest fetches (~0.5 s each on a local server, two in flight); `--json` returns the data.
Sessions driven from a host without prompt hooks (a Cursor terminal, a cron job) are
attributed to the git root of the files they edited (looked up only under the home
directory and known working directories) and described by their tool mix. The dataset
is the launch record's (add `--session-key <host session id>` when several launches
share a directory), else the plugin default. The data listing is newest-first, so the
digest stops paging at the first page older than the window. An unreachable server, an
HTTP status (401/403: check `COGNEE_API_KEY` / the plugin identity) or a refused
identity is one stderr line and exit 1, pointing at `scripts/doctor.py --json`.

## Coding memory (opt-in)

`COGNEE_CODING_MEMORY=true` (in the environment or `~/.cognee/.env`) switches the plugin to a
mode built for the server's coding distillation (`DISTILLATION_MODE=coding`, cognee PR #6568).
With the setting unset, nothing below applies.

A server that the plugin starts in coding mode gets `ACCEPT_LOCAL_FILE_PATH=true` (unless you set
the variable), so it can judge lessons against the checkout. Every client that can log in to that
server can then have it read any file you can read. Session start reads the running server's mode from its `/health`
(`modes.distillation`, cognee PR #7204), else from the plugin's record of the server, and says
how to restart the server when the mode differs from this session's setting.

**Next to Claude Code.** Every Cognee plugin on this machine (Claude Code, Codex, Cursor,
Antigravity, Hermes) uses one local server, on `localhost:8011`, and the server keeps the mode it
started in: whichever session starts it sets the mode for all of them, until every session that
uses it has closed. The Claude Code plugin starts it in coding mode by default in local mode; this
plugin, Cursor, Antigravity and Hermes start it in normal mode. So with default settings:

- **A Claude Code session started it (coding mode).** Codex session start says that the server
  runs coding distillation without per-call feedback, so this session's normal distillation and
  feedback won't apply until it restarts. Cursor and Antigravity say the same in their own
  words.
- **Codex or another plugin started it (normal mode).** A Claude Code session with nothing
  set then uses the recall on every prompt, as before; one with `COGNEE_CODING_MEMORY=true` says
  that the server won't make coding lessons until it restarts.

To have every plugin use one mode again, set `COGNEE_CODING_MEMORY` in `~/.cognee/.env`, which
Claude Code, Codex, Cursor and Antigravity all read:

| Goal | Setting |
|---|---|
| Every plugin in normal mode: the behaviour before Claude Code made coding memory its default | `COGNEE_CODING_MEMORY=false` |
| Every plugin in coding mode, except Hermes, which does not read the setting | `COGNEE_CODING_MEMORY=true` |

The running server keeps its mode until it restarts. Close every session that uses Cognee (the
server stops on its own when the last one closes) and start a new one, or run the `kill <pid>`
that the session-start note names.

**Nothing happens while the agent works.** No trace per tool call, no recall per prompt,
no pre-compact anchor, no
code-graph indexing and no `improve` every 150 entries.

**Each request is sent once, at its end.** The `Stop` hook (`send-unit.py`) reads the
transcript and queues:

- every tool call not sent yet, as a `trace` entry: failed calls, reads and `ls` included,
  with the same byte caps as per-call capture. Only `COGNEE_CAPTURE_TOOLS` and the plugin's own
  commands are filtered out, and everything is redacted. Commands are sent as `Bash` (an exit code other than 0 is a failed call) and file changes as `Edit`. Subagent threads are not read yet. Codex runs hooks synchronously, so the hook hands the work to a detached process and returns at once.
- one `qa` entry: the request (at most 8,000 characters: of a longer one, the start and the end,
  with a line between them that says how many characters were left out), the final message (at
  most 8,000 bytes) and the context
  `{"cwd", "transcript_path", "date", "start_commit", "end_commit", "branch"}`.

Each entry carries the time of its event (`time`; `prompt_time` on the QA entry), and the server
pairs calls to requests by time. Calls are remembered by id, so when the agent stops twice for
one request (a background task finished, a stop hook made it continue) the second `Stop` sends
only the new calls, with a QA entry marked as a continuation. Entries go through the existing
queue (the replay buffer), so nothing is lost while the server is
down. `improve` runs at session end (after the queue is drained) and once a day in long sessions
(`COGNEE_IMPROVE_COOLDOWN`).

**One memory block per session.** The first prompt of a session, and the first one after a
compaction, gets a block of about 2,000 characters:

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
exist since (read-only git; no tag for an unknown commit or outside git). Lessons are read from the
dataset listing's metadata, so only this repository's lessons are used (`project_node_sets`), and
their bodies are cached in `~/.cognee-plugin/codex/coding/lessons/`, filled in the background at
session start. A session without lessons gets no block.

**Server.** Coding mode needs a cognee server with PR #6568. On an older one (no event-time
fields in `/openapi.json`), memory is off: nothing is captured or injected, and session start
says so. Coding mode sets `COGNEE_PROJECT_NODE_SET=auto` (the repository, by its git remote) when it is not
already set: a plugin setting, applied in every hook, that tags the plugin's own writes on any
server. When the plugin starts the local server it also sets `DISTILLATION_MODE=coding` and
`AUTO_FEEDBACK=false`, each only when not already set; a local server shared with other plugins
then runs the coding distillation for them too. These two are server settings, so they reach only
a server the plugin starts: a local server that is already running keeps the mode it started with.
When that mode differs from the session's (a coding session on a server started without coding
mode, or the reverse), session start says so, with the server's pid and how to restart it; the
plugin never restarts a shared server itself. The mode of a server the plugin did not start (a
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
`~/.cognee-plugin/codex/coding/`.

## Hooks

| Hook | Behavior |
|---|---|
| `SessionStart` | mode select, identity setup, dataset readiness, watcher bootstrap; also matches `compact`, which only [coding memory](#coding-memory-opt-in) uses (otherwise it only sends the [telemetry](#telemetry) start event) |
| `UserPromptSubmit` | context lookup + async prompt staging |
| `PostToolUse` | async trace write |
| `Stop` | assistant answer write; in [coding memory](#coding-memory-opt-in), `send-unit.py` sends the request instead |
| `PreCompact` | memory anchor build before compaction |
| `SessionEnd` | trigger detached final sync worker |

## Session sync and watchers

Session→graph sync runs through Cognee's session-aware `improve` endpoint: the server bridges the session from its own session cache (feedback weights, Q&A persist, compact trace-feedback persist, distillation, enrichment) instead of the plugin re-posting the full accumulated session text — which used to trigger a complete re-cognify of the whole transcript on every sync. There is no fallback: a server without session-aware improve (`/api/v1/improve` answering 404/405/422) is logged as `improve_unsupported` and the session is reported as not synced.

A background watcher runs for the lifetime of each launch. It runs the update and LLM-key checks at start, then wakes every `COGNEE_IDLE_POLL` seconds to refresh shared agent memory when due and to notice a stop. An automatic improve fires every `COGNEE_AUTO_IMPROVE_EVERY` stored tool calls/stops (`0` disables it).

That automatic trigger honours a **per-session cooldown**: after any successful improve of a session (auto, manual or final), no further auto improve runs for `COGNEE_IMPROVE_COOLDOWN` seconds, and none runs at all until at least one new prompt, tool call or answer has been stored since. The timestamp and turn count are persisted per session under `~/.cognee-plugin/codex/improve-state/`, so they survive across hook processes. (Until 1.4.4 the cooldown lived only in that process's memory and was reset on every respawn, so in practice an improve ran after every prompt.) The session-end final sync, a manual `python3 "${CODEX_PLUGIN_ROOT}/scripts/sync-session-to-graph.py"` run and the dataset-switch sync ignore the cooldown and always run. Leaving a session syncs it once per exit that has something new: the two workers one exit can start share a marker keyed on the session and its running stored-item count, so a resumed session that is left again after new turns syncs again, and an exit with nothing new is skipped. A final sync whose every attempt failed releases its marker, so the next exit retries.

A **failed** attempt arms the same window as a **backoff**: if the submit timed out, the server was unreachable, or the server answered *busy* (its per-session improve lock is held by another run), no automatic improve of that session runs again until `COGNEE_IMPROVE_COOLDOWN` seconds have passed. A busy answer is never retried by the plugin — the in-flight improve persists everything above the session's server-side watermark, and the next trigger covers whatever landed after it. (Until 1.6.3 only a success armed the cooldown, the plugin held its own per-session lock, and a busy answer was re-submitted every 15 seconds for up to ten minutes, each re-submit counted by the server as one more improve.)

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_IDLE_POLL` | `10` | Poll interval in seconds |
| `COGNEE_IMPROVE_COOLDOWN` | `86400` (24 h) | Minimum seconds between auto improves of one session; persisted per session |
| `COGNEE_CODING_MEMORY` | unset (off) | `true` switches to [coding memory](#coding-memory-opt-in): capture once per request, one lesson block per session |
| `COGNEE_CODING_LESSONS`, `COGNEE_CODING_READS`, `COGNEE_CODING_EDITS`, `COGNEE_CODING_REVIEW` | unset (on) | `false` turns that area of coding memory off and leaves the others on. `LESSONS` stops the lesson block and its warm-up at session start; the other three are the switches for the reads, edits and review features as they arrive |
| `COGNEE_AUTO_IMPROVE_EVERY` | `150` | Stored tool calls/stops between automatic improves (`0` disables) |
| `COGNEE_IMPROVE_SUBMIT_TIMEOUT` | `420` | Read timeout for the improve POST (agent-context extraction and distillation run inside the request) |

Final sync on session end is triggered by the `SessionEnd` detached worker, with an exit watcher as fallback if the process exits without firing `SessionEnd`.

## Code graph

Repositories can be indexed into a deterministic **code graph** (symbols, calls,
imports, endpoints, dependencies) via cognee's enola-backed pipeline. Indexing makes
**no LLM or embedding calls** — it is fast and costs no tokens. Requires a cognee
server >= 1.5.3.

Opening Codex inside a git repository indexes it automatically at session start
(background, never blocking the first prompt), and re-indexes it after any turn that
changed the working tree. Index one explicitly — a different repo, a git URL, or one
automation declined — with:

```bash
${CODEX_PLUGIN_ROOT}/scripts/cognee-index-repo.sh <repo-path-or-git-url> [--dataset <name>] [--index-vectors] [--wait <seconds>]
```

Query it with `cognee-search.sh ... --code` (see the `codebase` skill for the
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
indexer's own output never triggers a re-index.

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

## Memory credit in the answer

On by default; turn it off with `COGNEE_PLUGIN_CITE_MEMORY=off`. An answer that uses
recalled memory ends with a two-line credit led by Cognee's logotype in braille, the one
Claude Code draws under an answer in a terminal (Codex shows the answer as written, so
the agent writes it). Each logotype row is inline code: Codex draws a quote in its
theme's colour and gives a plugin no other way to colour text, so the code style sets the
logo apart.

```
> `⡏⠁⡏⡇⡏⡁⡧⣸⢸⠅⡯`  you chose the server over the CLI,
> `⠉⠁⠉⠁⠉⠁⠁⠈⠈⠁⠉`  from the agent_sessions dataset
```

In the ChatGPT app the credit is led by the waveform icon from cognee.ai/brand-resources,
drawn inline in KaTeX, which the app renders: five Lavender (`#BC9BFF`) `\rule` strokes,
shortest at the edges, square-ended since KaTeX has no curves. Two em spaces (U+2003) keep
it apart from the text; Markdown collapses ordinary spaces. The app has no other way to
put a coloured logo in a line: it shows raw HTML as text, does not load an image into
KaTeX (`\includegraphics`) or a hosted one into Markdown, does not draw a link as a logo,
and puts a local image in a tile taller than the text. The credit is one line, which
the app wraps where it needs to:

```
> $\color{#BC9BFF}{\rule[0.19em]{0.11em}{0.42em}…}$  you chose the server over the CLI, from the agent_sessions dataset
```

The icon is about 210 characters the agent copies, and the app shows them as source
until the closing `$` streams in. The Stop hook's `memory_credit` event reports
`logo_exact`, false when a copy was mangled.
The hook tells the two apart by the `originator` Codex writes at the top of the session's
transcript (`Codex Desktop` for the app), read once per session.

How it works:

- The recall hook marks every injected item with where it came from: a graph item with
  the dataset the server says it came from, `[dataset <name>]` (under auto recall the
  server picks the dataset, and the mark is the only place the answer learns which one);
  a graph item from a server that names no dataset, and anything else, with its origin,
  such as `[agent trace, …]` or `[earlier session turn, <date>]`.
- On turns where memory was injected, an instruction above it says how many memories
  Cognee found for this prompt (the marked items in the context) and asks the agent to
  add the credit only when the answer used a marked item, naming its dataset, and never
  for what it knows from AGENTS.md, the code, or the conversation. The first credit in a
  session also says in a few words how it connects to the earlier work.
- The recall hook records the turn it injected memory on (`injected_turn` in the
  session's `credit.json`). The Stop hook reads only the credit at the end of the answer
  and logs a `memory_credit` event to `hook.log`: `injected` (this turn injected memory)
  and `credited` (the answer ends with the credit). Only a credit on an injected turn is
  counted. Nothing is sent anywhere.
- The credit state and the final-sync stored count live in the session's
  folder, `~/.cognee-plugin/codex/sessions/<session>/`, which the state sweep removes
  after a week idle.
- A turn where recall found nothing injects no memory header into the agent's context;
  the header is still shown to you.

**When you reopen a chat.** The session-end sync runs after the chat is closed, so its
outcome is shown when you resume the same chat:

```
🧠 This conversation was sent to Cognee's long-term memory when you left at 14:32.
🧠 This conversation wasn't saved to Cognee when you left at 14:32: the Cognee server was unreachable.
```

It is shown once per sync, in the terminal and to the agent, and only on resume: a new
chat or `/clear` shows nothing. It says "sent", not "saved": the submit runs in the
background, and a sync the server skipped because another improve held the dataset lock
can't be told apart until the server fix for that lands (COG-6828).

Both follow `COGNEE_PLUGIN_CITE_MEMORY` (on by default).

## Status visibility

Cognee status is shown as `cognee: <dataset> · <mode>`, for example:

```
cognee: agent_sessions · local
cognee: my-project · cloud
```

`<dataset>` is the active Cognee dataset. `<mode>` is `local` when no `COGNEE_BASE_URL` is set or when it points to localhost, and `cloud` when it points to a remote host; an exported `COGNEE_BACKEND` / `COGNEE_CODEX_BACKEND` switch overrides that, so the status always shows the mode the terminal actually resolved.

A connection glyph precedes the line: `●` once the server is confirmed up **and** authenticated, or `✕ (<reason>)` on failure — `incorrect_cognee_api_key` (a missing, wrong, or expired `COGNEE_API_KEY`), `unreachable` (server positively absent: connection refused or DNS failure, including a server that dies mid-session), `server_error` (5xx), `not_responding` (the server accepts connections but hasn't answered for several consecutive prompts — a single slow response never triggers it, so a busy server is not misreported as unreachable), `missing_cognee_base_url` (the terminal was pinned to cloud with the `COGNEE_BACKEND` switch but no `COGNEE_BASE_URL` is configured anywhere — a misconfiguration proven directly from the environment and shown immediately, not after a failed connection attempt), or `cognee_needs_python_3_10` (local mode, and the last session start found no Python 3.10–3.14 for the Cognee server to run on; the plugin does not download one — install an interpreter and start a new session). The state is recorded by the hooks that already talk to the server (SessionStart, and the per-prompt recall), so it stays green until a failure is actually observed and clears back to `●` on the next success. Read from local state only — no network on refresh.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_READY_PROBE_TIMEOUT` | `3.0` | Seconds the per-prompt readiness probe waits before giving up and skipping recall for that turn. It sits on the keystroke→answer path, so the default is deliberately tight; raise it on a slow or loaded server that is otherwise healthy. |

In local mode the plugin also surfaces `LLM_API_KEY` problems (the key the local server uses to call the LLM) **in that same leading glyph slot**: `✕ (incorrect_llm_api_key) cognee: … · local` when the key is missing or the provider rejects it — one reason for both, since the fix is the same either way (`llm-state.json` still records which it was). The slot holds one sign, by precedence: a server-connection failure wins (if the server can't be reached or authenticated, its LLM key isn't the actionable problem), otherwise an LLM-key failure is shown **in place of** the `●` — the `llm_*` reason already tells you the server side itself is fine, so `●` and `✕` never appear together.

Both verdicts come from a single authority: the background idle watcher (off the prompt path). It resolves the key exactly as the server does — Cognee's own config, so a key in `LLM_API_KEY`, a `.env`, or Cognee's config file all count — and validates it with one tiny `max_tokens=1` call through the same LLM stack Cognee uses, making it **provider-agnostic**. Only `401`/`403` counts as a key failure: providers authenticate before validating anything else, so any other response (including the `400` reasoning models return when one token is too few to finish a message) proves the key works, while a transport failure with no HTTP status is inconclusive and leaves the previous verdict alone. It runs once per idle-watcher launch — at session start, and again on any prompt that finds no live watcher — never more often than once per `COGNEE_LLM_CHECK_INTERVAL` seconds (default 300); there is no periodic timer. The verdict clears once the key checks out and expires after 30 minutes, so one left behind by an ended session never lingers.

**Per-terminal status.** Every signal answers *for this session*, not for the machine — terminals legitimately disagree (one shell exported `LLM_API_KEY`, another didn't; two hold different `COGNEE_API_KEY`s). Each writer keeps a machine-wide marker (`server-ready.json`, `llm-state.json`) as **coordination** state — it gates recall and is shared with the Claude Code plugin, since both talk to one server — plus a per-session copy under `conn-state/<session_key>.json` and `llm-state/<session_key>.json` as the **display** state the status reads. Your own record wins, except that a fresher **server-wide** failure in the shared marker takes precedence — `unreachable` or `server_error`, since the server is shared. `incorrect_cognee_api_key` is not propagated: it describes the other session's credential, not the server. A fresher shared `ready` does not clear your own failure either. With no record of your own, the shared marker counts only when unattributed; another session's record is ignored and no glyph is shown. Local mode only, and only for a server the plugin started: a docker or systemd cognee on a loopback URL reads its own key, so the check is skipped when `COGNEE_MANAGED_ENDPOINT` is set or when a server answers on the port without the plugin's pidfile. Disable with `COGNEE_LLM_KEY_CHECK=false`.

**Internal variables — do not set these.** A few `COGNEE_*` names in the environment
are the plugin's own inter-process plumbing, written by one hook and read back by the
detached workers it spawns: `COGNEE_USER_ID` (the resolved Cognee user for this
launch), `COGNEE_SESSION_KEY` (the host session key every hook of a launch resolves
through), `COGNEE_AGENT_SESSION_NAME`, `COGNEE_PLUGIN_IN_VENV` (the re-exec guard),
and `COGNEE_SYNC_DATASET` / `COGNEE_SYNC_SESSION_ID` (arguments to the final-sync
worker). Setting them yourself does not configure anything — the plugin overwrites
them during startup — and a stale value can misroute identity or session resolution.
Use `COGNEE_SESSION_ID` to pin a session and `COGNEE_PLUGIN_DATASET` to seed the dataset
(a mid-session dataset switch overrides both for that launch).

The renderer reads only local state — no network calls on every refresh:
1. Dataset: this launch's record (`sessions/<host id>.json`, written at SessionStart and by a dataset switch), otherwise `COGNEE_PLUGIN_DATASET`, otherwise `agent_sessions`
2. Mode: `COGNEE_BACKEND` / `COGNEE_CODEX_BACKEND` switch, then `COGNEE_BASE_URL` env var
3. Default mode: `local`

## Logs and state

Plugin state and logs are written under:

```bash
~/.cognee-plugin/codex/
```

Useful logs:

```bash
tail -f ~/.cognee-plugin/codex/hook.log
tail -f ~/.cognee-plugin/codex/subprocess.log
tail -f ~/.cognee-plugin/codex/recall-audit.log
tail -f ~/.cognee-plugin/codex/exit-watcher.log
tail -f ~/.cognee-plugin/codex/watcher.log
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
untouched for a week, except that while a server refuses a key on this machine a
bridge cache holding unsent writes is kept for up to 30 days; launch records a week
after their host process died, or
after 30 days), improve-state files untouched for a week, and files and
directories older versions left behind (such as `improve-locks/`). It
never touches another plugin's subdirectory. One `state_sweep` line in
`hook.log` records what was removed.

## Usage metrics

For an offline usage rollup compiled purely from the local files above — no
network, no `cognee` import — run:

```bash
python3 "${PLUGIN_ROOT}/scripts/cognee-plugin" metrics          # readable rollup
python3 "${PLUGIN_ROOT}/scripts/cognee-plugin" metrics --json   # JSON
```

It reports sessions, recalls and hit-rate, saves (prompt/trace/answer), the
local-vs-cloud mode split, and how often an open recall breaker skipped recall.

## Telemetry

The plugin sends usage telemetry the same way the cognee SDK does: on by
default, to the same endpoint, and off with the same switch. Set
`TELEMETRY_DISABLED=1` in `~/.cognee/.env` or your shell to turn it off (it is
also off when `ENV` is `test` or `dev`); the local cognee server reads the same
variable when it starts. A local server that is already running keeps sending the SDK's telemetry until it restarts (it stops once every session using it has closed), and a session start says so while that is the case. Any value turns telemetry off, `0` and `false` included.

The first session in which telemetry is on shows a notice once that says what
is sent and how to turn it off. Nothing is sent before that notice, and nothing
for the session that shows it: telemetry starts with the next session.

Two events are sent, `Plugin Session Started` (how the session began, whether
the server is `local` or `cloud`, whether coding memory is on) and
`Plugin Session Ended`. Each carries the plugin version, `plugin` and
`platform` (`codex`), the operating system, the Python version, a random id of
your Cognee plugins (`~/.cognee-plugin/.plugin_id`, one id for all of a user's
plugins) and a session token, a fingerprint of the session id under a random
secret that never leaves the machine (`~/.cognee-plugin/.session_secret`). An event also carries the cognee SDK's machine id
(`~/.cognee/.persistent_id`) when the SDK has created one on this machine, so
the plugin's events and the SDK's events of one machine count as one install
and can be joined; the plugin only reads that file. `TRACKING_ID`, when set, is the telemetry id of the plugin and of the cognee SDK alike.
A start event is sent on every startup, resume, clear and compact, and the end
event by the session-end hook and by the exit watcher, so count sessions by distinct
session tokens, and take the latest end event of a token. Codex keeps no session counters, so its events carry no usage
counts. Prompts, answers, tool calls, paths, dataset or
session names, memory text and keys are never sent: the code
(`scripts/_telemetry.py`) accepts only numbers, booleans and a fixed list of
words as values. A hook only appends to
`~/.cognee-plugin/codex/telemetry/queue.jsonl`; a detached process posts it.
See the [Claude Code telemetry section](../claude-code/README.md#telemetry) for
the full contract.

## Updating

The `cognee` marketplace tracks the repository's `main` branch (the root
`.agents/plugins/marketplace.json` points at `integrations/codex/plugins/cognee` with a
local path inside the cloned repository), so updates arrive as new commits — they are **not** gated by the
plugin `version` field. Pull the latest with:

```bash
codex plugin marketplace upgrade cognee
```

`marketplace upgrade` resolves `main` to its current commit and force-reinstalls
when it has moved; if nothing changed it reports no upgrade. Note there is **no
per-plugin `codex plugin update`, and no automatic background updates** for
user-added marketplaces — run `upgrade` when you want the latest.

The `version` in `.codex-plugin/plugin.json` (see
[`CHANGELOG.md`](./plugins/cognee/CHANGELOG.md)) follows semver and is bumped each
release. It is the cache key and lets a normal load reinstall when it changes,
but the commit ref above is what actually drives updates.

If a stale cached copy persists, remove and re-add:

```bash
codex plugin remove cognee@cognee
codex plugin add cognee@cognee
```

### Update notifications

When a newer version is published, the plugin surfaces it automatically:

- **In-context status:** a short `⬆ Cognee update available <installed>→<latest>`
  segment appears in Cognee's status line (which Codex injects into the model's
  context) and disappears once you update.
- **SessionStart:** a one-time note per new version — *"Cognee · update available
  · 1.0.3 → 1.1.0 (run `codex plugin marketplace upgrade cognee`)"*

A background check in the idle watcher runs **at most once per day** and fetches a
single public file — the plugin manifest on `main`, via `raw.githubusercontent.com`
— to read the published version. It sends no data and no telemetry, uses a
conditional (ETag) request, and fails silently when offline. Because Codex tracks
`main`, the nudge fires on version bumps (releases), not on every commit. Turn it
off with `COGNEE_UPDATE_CHECK=false`.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_UPDATE_CHECK` | `true` | Background "update available" check + status/SessionStart nudges |
| `COGNEE_UPDATE_CHECK_INTERVAL` | `3600` | Minimum seconds between checks |

## Remove

```bash
codex plugin remove cognee@cognee
codex plugin marketplace remove cognee
```

## Configuration reference

Config precedence:
1. env vars (shell exports)
2. `~/.cognee/.env` (one-time setup file, shared with the Claude Code plugin; loaded into the environment at process start, so every env var below can live here)
3. defaults

There is no `config.json`. Older versions wrote `~/.cognee-plugin/config.json` and SessionStart read a `base_url` from it while the per-turn hooks did not, so a stale URL there could point the two halves of the plugin at different servers. SessionStart now deletes a leftover file; put everything in `~/.cognee/.env` instead.

One exception sits above all four layers: the `COGNEE_BACKEND` / `COGNEE_CODEX_BACKEND` mode switch. When exported, it pins the mode regardless of where the connection variables are defined — forced local ignores a configured `COGNEE_BASE_URL` entirely (it is scrubbed from the process environment), and forced cloud stays cloud even when the URL is missing. See [Which mode wins](#which-mode-wins-and-how-to-switch).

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

**Apply and verify** — changes take effect on the next `codex` launch: the session registers on its server at start. Hooks re-read the file in every process, so a `COGNEE_BASE_URL` edited mid-session is detected: the next prompt shows a one-time notice naming the old and new server, and a new session applies the change. If a value seems to be ignored, check whether the same variable is `export`ed in your shell: real exports always win over the file. The doctor's **Env File** row lists which keys the file defines and flags any that a shell export is overriding.

| Key | Env var(s) | Default | Notes |
|---|---|---|---|
| `dataset` | `COGNEE_PLUGIN_DATASET` | `agent_sessions` | Dataset for writes at launch. It does not restrict recall (see `COGNEE_PLUGIN_RECALL_MODE`). `auto` is reserved: the default dataset. The `cognee-switch-datasets` skill changes it mid-session (config value is informational-only) |
| — | `COGNEE_PLUGIN_RECALL_MODE` | `auto` | The recall mode a session starts in: `auto` (the server picks the dataset) or `pinned` (recall restricted to the session's dataset). Any other value is `auto`. `switch-dataset.py pin` / `auto` or a switch overrides it for the session |
| `session_id` | `COGNEE_SESSION_ID` | auto-generated per launch | Override to resume a named session |
| `session_strategy` | `COGNEE_SESSION_STRATEGY` | `per-directory` | `per-directory`, `git-branch`, `static` |
| `session_prefix` | `COGNEE_SESSION_PREFIX` | `codex` | Prefix for auto-generated session IDs |
| `base_url` | `COGNEE_BASE_URL` | unset | Set to enable managed endpoint mode |
| `managed_endpoint` | `COGNEE_MANAGED_ENDPOINT` | unset | `true` = the URL is an externally managed deployment: never boot a local fallback on its port; outages fail loudly |
| `api_key` | `COGNEE_API_KEY` | unset | API key; auto-minted if absent in local mode |
| mode switch | `COGNEE_BACKEND` | unset | `local` or `cloud` — pins the terminal's mode, overriding the URL rule; flips the Codex **and** Claude Code plugins |
| plugin-only mode switch | `COGNEE_CODEX_BACKEND` | unset | Same, for this plugin only; beats `COGNEE_BACKEND` |
| local URL override | `COGNEE_LOCAL_API_URL` | `http://localhost:8011` | Local API base URL, used when `COGNEE_BASE_URL` is unset (`COGNEE_BASE_URL` wins when both are set). The hooks, and the session start that boots and registers on it, all follow it |
| local LLM | `LLM_API_KEY`, `LLM_MODEL` | unset | Required for local mode runtime |
| idle watcher poll | `COGNEE_IDLE_POLL` | `10` | Idle watcher poll interval in seconds |
| improve cooldown | `COGNEE_IMPROVE_COOLDOWN` | `86400` (24 h) | Minimum seconds between auto improves of one session |
| auto-improve threshold | `COGNEE_AUTO_IMPROVE_EVERY` | `150` | Stored tool calls/stops between automatic improves (`0` disables) |
| improve submit timeout | `COGNEE_IMPROVE_SUBMIT_TIMEOUT` | `420` | Read timeout for the improve POST |
| recall minimum prompt length | `COGNEE_RECALL_MIN_PROMPT_CHARS` | `5` | Prompts shorter than this (surrounding whitespace not counted) skip the per-prompt recall. Values below `5` or non-numeric fall back to `5`. Capture is unaffected. |

### Per-operation timeouts

Each operation has its own client timeout, tunable independently (all in seconds):

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_RECALL_BUDGET` | `20` | Whole-recall deadline for the per-prompt lookup; a scope that overruns contributes no hits |
| `COGNEE_RECALL_PASSAGE_CHARS` | `2000` | Per-passage cap on the retrieved context the prompt hook injects, cut at a paragraph break and marked with how much was cut; `0` disables. Bridged session chunks run 2k–20k chars each |
| `COGNEE_RECALL_CONTEXT_CHARS` | `12000` | Soft budget for the whole injected memory block; passages are trimmed from the end (lowest ranked first) until it fits, entities and facts never; `0` disables |
| `COGNEE_RECALL_TIMEOUT` | `120` | Client timeout for an explicit search (`cognee-search`); the per-prompt lookup uses `COGNEE_RECALL_BUDGET` instead |
| `COGNEE_REMEMBER_TIMEOUT` | `120` | Client timeout for the explicit remember submit POST; with `COGNEE_REMEMBER_BACKGROUND` on (the default) it returns once the work is queued |
| `COGNEE_REGISTER_TIMEOUT` | `15` | Client timeout for the session register call (session start and dataset switch) |
| `COGNEE_REACHABLE_TIMEOUT` | `2` | Client timeout for the `/health` probe that gates a session sync; raise it for a backend whose `/health` is slow, or every sync is skipped as unreachable |

## Troubleshooting

**Terminal connects to cloud when you wanted local (or the reverse)**
- The mode is routed by `COGNEE_BASE_URL`: configured anywhere (env file or shell) → cloud; otherwise → local. An exported `COGNEE_BACKEND=local` / `=cloud` overrides that for the terminal — see [Which mode wins](#which-mode-wins-and-how-to-switch).
- `unset COGNEE_BASE_URL` does **not** go local: the env file re-injects the URL at the next launch. Export `COGNEE_BACKEND=local` instead.
- Check what the terminal actually resolved: the status's mode field shows it live, and `doctor.py` prints the decision with its cause (`Mode: Local — forced by COGNEE_BACKEND=local`).
- If a mode seems stuck, check for a forgotten `COGNEE_BACKEND` / `COGNEE_CODEX_BACKEND` export in the shell or in `~/.cognee/.env` — the plugin-specific name silently beats the shared one.

**Recall returns empty but data was ingested**
- Recall is auto (the server picks the best-matching dataset, or searches every readable one when it cannot narrow; routing needs a cognee 1.6.6 server, and an older one always searches every readable dataset) unless you restricted it to one by picking or pinning a dataset or by setting `COGNEE_PLUGIN_RECALL_MODE=pinned`; then it reads only that one (the one in the status line). `switch-dataset.py auto` lifts the restriction.
- Data written via the Python SDK or `client.py` goes to `default_dataset` by default, if dataset not otherwise specified.
- To verify, call the recall API directly without a dataset filter: `curl -X POST "$COGNEE_BASE_URL/api/v1/recall" -d '{"query":"..."}'`

**SessionStart hook invalid JSON output**
- Check `hook.log` and confirm the installed plugin version matches the expected hook contract.

**No new behavior after local edits**
- Codex may still be running a cached Git marketplace copy. Confirm installed marketplace/plugin source, then reinstall from the intended source.

**Session start says "Cognee requires Python 3.10 or newer" / status shows `✕ (cognee_needs_python_3_10)`**
- Local mode only. The hooks run on any Python 3.9+, but the Cognee server needs 3.10–3.14 and the plugin never downloads an interpreter — it builds its venv from one already installed (`python3.14` … `python3.10`, then `python3`, on PATH; or whatever uv can find if you have uv).
- Install one (`brew install python@3.12`, python.org, pyenv, or `uv python install 3.12`) and start a new session; nothing to configure. `doctor.py` → `Runtime Python` shows which interpreter the plugin sees.
- Relevant logs: `host_python_too_old_for_venv` (what was checked), then `cognee_install_ready` once a venv is built.

**Startup / local endpoint issues**

```bash
tail -f ~/.cognee-plugin/codex/hook.log
tail -f ~/.cognee-plugin/codex/subprocess.log
curl -sS http://localhost:8011/health
```

**Unauthorized / key errors**
- Check `~/.cognee-plugin/api_key.json`. Delete it to force a re-mint.
- Relevant logs: `api_key_cached`, `api_key_minted`, `agent_register_result`.

**Missing session key at startup**
- If the payload session key is missing, SessionStart refuses registration.
- Relevant logs: `session_key_resolved`, `missing_payload_session_id`.

**Final sync diagnostics**
- Check `~/.cognee-plugin/codex/hook.log` and `~/.cognee-plugin/codex/exit-watcher.log`.
- Relevant logs: `sync_deferred_to_shutdown_worker`, `final_sync_once_*`, `agent_unregister_result`.

### Automatic capture controls and compatible HTTP backends

The plugin supports the same automatic capture policy as Claude Code: set
`COGNEE_CAPTURE=false` in the host environment or `~/.cognee/.env` to keep recall
and explicit remember while stopping prompt, answer and trace capture and buffered
replay. `COGNEE_CAPTURE_TOOLS` is a pipe-separated allowlist of tool names, globs or
`Tool(prefix:*)` command matchers (`Bash(git:*)` keeps `git status`, drops `rg foo`);
`COGNEE_CAPTURE_DENY_TOOLS` uses the same syntax to exclude calls after the allowlist.
A pattern that is not understood turns capture off and is reported on the next prompt.
`COGNEE_CAPTURE_DENY_PATHS` extends the default credential/private-key path patterns.
`COGNEE_CAPTURE_REDACT=true` is the default; common secrets are redacted before
truncation and storage. `COGNEE_CAPTURE_REDACT_PATTERNS` accepts a JSON array of
additional regexes. Invalid expressions prevent affected content from being stored.
Text inside `<private>…</private>` is replaced with `[private]` before it is logged,
stored, sent as a query or uploaded, for automatic capture and explicit remember
alike; neither switch turns that off, and a `--file` upload is sent unchanged (see
[private spans](../claude-code/README.md#private-spans)).
Redaction is best effort; the master switch is the strict opt-out. This does not
erase existing memory or buffers, and path exclusions inspect structured tool path
arguments rather than arbitrary shell commands.

Backend reachability uses `/health`. Missing optional lifecycle routes (404) do
not prevent startup; 401/403, transport failures and server failures remain errors.
Prompt recall enforces an elapsed-time deadline as well as socket timeouts.


### Project tags and companion sessions

`COGNEE_PROJECT_NODE_SET=auto` tags captured QA and traces with a readable project
name plus a hash of the repository's git remote, so every worktree and clone of a
repository is one project and shares its lessons. The remote is `origin`, or the only
remote when there is exactly one; `COGNEE_PROJECT_REMOTE` names another. A repository
with no such remote is named by the path of its checkout, also for a session opened in
a subfolder, which used to be named by the subfolder. A fixed value provides an explicit tag.

Three things follow from naming a project by its remote:

- **Earlier lessons stay with their folder.** What a checkout stored under its path
  before is still read there, by the lessons and by graph recall, but another worktree
  does not get it. Worktrees share what is stored from now on.
- **The remote is taken as it is written.** A clone through an ssh host alias
  (`git@github-work:acme/app.git`) is a different project from a clone through
  `github.com`.
- **A renamed or moved repository starts a new project,** because its remote changed.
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
| `COGNEE_PROJECT_REMOTE` | unset | The git remote `COGNEE_PROJECT_NODE_SET=auto` names a project by, e.g. `upstream` for a fork that should share lessons with the repository it came from. Unset: `origin`, or the only remote when there is exactly one. A remote named here that does not exist gives the checkout's path. |
| `COGNEE_RECALL_PROJECT_NODE_SET` | unset | Names the project for **recall only**, without tagging capture. `COGNEE_PROJECT_NODE_SET` wins when both are set; `auto`, `off` and blank are ignored. |
| `COGNEE_RECALL_SHARED_NODE_SETS` | `global,user_context` | Comma-separated node sets every project may read. `user_context` keeps what `cognee-remember` saved about you (preferences, facts) recallable in every project. This setting is read by the recall only. A memory saved in a session with a project always gets the project's tag too, so the recall on every prompt returns a project or agent memory (`project_docs`, `agent_actions`) in its project and not in a session of another project. What was saved under those two before has no project tag: add them here to recall it, in every project. |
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
