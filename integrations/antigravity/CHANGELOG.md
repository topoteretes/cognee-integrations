# Changelog

All notable changes to the Cognee Antigravity plugin are documented in this file.
The version must match `plugin.json` so Antigravity can identify the installed
package version.

The format is based on [Keep a Changelog](https://keepachangelog.com/), and this
project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- **Windows requirement for every local server start (#812).** Install
  [Python 3.14.11](https://www.python.org/downloads/release/python-31411/#files)
  or a newer 3.14 release before updating, then restart your computer.
  Python 3.14 is also found through the `py` launcher when it is not on PATH.
  This prevents a dropped connection from disabling the server. The plugin switches
  automatically after the running server exits. Without a compatible Python the next
  local start is blocked. Cloud users are unaffected.
- **On Windows, a running local server is no longer taken for gone (#812).** The plugin read its
  command line with `ps -o`, which Git Bash's `ps` does not have, so it could delete the server's
  pidfile and start another server next to it. It now looks up the name of the process in
  Windows itself.
- **A local server that shuts down no longer waits forever for a request that never ends.** After
  5 minutes it cancels the requests that are still running and exits.
- **A session that starts while the local server shuts down gets memory.** The plugin does not
  start a server next to one that is still running. It now starts one as soon as the old one
  has exited, instead of giving up until the next session.
- **The recall on every prompt is filtered to the project again (#807).** This concerns a session
  that has a project node set (`COGNEE_PROJECT_NODE_SET`) and gets the recall on every prompt. Its
  graph request is sent without the session id, so that the session's own conversation does not
  come back with it. The project was looked up by that id, none was found, and the request went
  out without `node_name`: memory of other projects was added to the prompt. The hook now names
  the session for the project apart, and the request carries `[<project>, <shared sets>]` as the
  README says. The filter also holds while the session's project state is pending or holds an
  error. This is the recall over HTTP; in local SDK mode the recall on every prompt is still
  unfiltered.
- **A saved memory is tagged with the session's project (#807).** In a session with a project node
  set, a memory saved with the remember skill now also gets the project's tag as a second node
  set, whatever it is saved under. A project or agent memory (`project_docs`, `agent_actions`)
  then comes back in the project that saved it; with its one node set alone it was in neither the
  project nor the shared sets, and came back in no project. A memory under `user_context` is still
  read in every project. What a save is tagged with does not depend on
  `COGNEE_RECALL_SHARED_NODE_SETS`.
- **Memory saved before this version is not tagged afterwards.** What was saved under
  `project_docs` or `agent_actions` before has no project tag, and memory with no node set has
  none either. In a session with a project, the recall on every prompt does not return them.
  `COGNEE_RECALL_SHARED_NODE_SETS=global,user_context,project_docs,agent_actions` brings the first
  two back, in every project; new memory under those node sets is then read in every project too,
  for as long as they are listed. `COGNEE_RECALL_PROJECT_SCOPE=false` turns the filter off and
  keeps the tags on what a session captures.

## [1.6.10]

### Added
- **`COGNEE_CODING_MEMORY=true` starts the shared local server in coding mode.** Set it in
  `~/.cognee/.env` or your shell, and the local Cognee server this plugin starts gets
  `DISTILLATION_MODE=coding`, `AUTO_FEEDBACK=false` and `ACCEPT_LOCAL_FILE_PATH=true`, as
  the Claude Code and Codex plugins' coding memory does. A value you set yourself for any of
  the three still wins. Unset or any other value changes nothing: unlike Claude Code, this
  plugin never turns coding mode on by default. The server pidfile now records whether the
  server was started in coding mode (`coding_memory`).
- **A session start says when the shared server runs in coding mode.** In local mode, when
  the shared server runs in coding mode (a Claude Code session started it, where coding mode
  is the default, or a Codex session with `COGNEE_CODING_MEMORY=true`) and this plugin did
  not ask for it, the session start shows one line: Antigravity's memory learns less
  while that server runs. It does not learn from feedback on its answers (unless the server
  reports that `AUTO_FEEDBACK` is on), and it adds new lessons only when a session ends. The
  line says how to change that: set `COGNEE_CODING_MEMORY=false` in `~/.cognee/.env` and close
  every session that uses Cognee. The plugin reads the mode from the server's `GET /health`
  (`modes`, in newer cognee), and from the server pidfile when the server does not report it.
  It never restarts or stops the server.
### Fixed
- **The prompt hook no longer crashes after an empty recall on a local server.** On a
  recall that found nothing, the hook started a background thread that imported cognee to
  check whether the embedding model had changed, waited two seconds, and then exited
  while that import was still running. The interpreter then aborted (SIGABRT, exit status
  -6) after the hook had already printed its answer, so Antigravity saw a failed hook. The
  check is removed, as the Claude Code plugin did earlier: an empty recall says "no memory
  matches for this prompt" again, and no longer adds up to two seconds to the prompt. The
  `recall.lookup_dim_mismatch` and `dim.check_error` events are gone with it.

### Changed
- **Claude Code now starts the shared local server in coding mode by default.** This
  plugin and Codex still start it in normal mode. With default settings, whichever session starts
  the server sets its mode for every plugin, and when it is coding mode, Antigravity session start
  says that its memory learns less. `COGNEE_CODING_MEMORY=false` in `~/.cognee/.env` puts every
  plugin back in normal mode (the previous behaviour), and `COGNEE_CODING_MEMORY=true` puts every
  plugin in coding mode; see the README.
- **Bundled cognee is 1.6.19** (was 1.6.13; `_PINNED_COGNEE_VERSION`). The shared
  `~/.cognee-plugin/venv` is upgraded on the next cold boot, which runs the two
  migrations added since 1.6.13 (memory withdrawals and the OMP revision store).
  No route was removed from the server's API, and the `postgres-binary`, `neo4j`,
  `fastembed` and `ollama` extras the plugin probes for are unchanged. The Claude Code, Codex, Cursor
  and OpenClaw plugins, which share the venv, move to 1.6.19 at the same time. Hermes, which
  shares the database, needs 1.6.17 or later: 1.6.19 adds no migration to it.
  **Update every Cognee plugin on the machine together.**
  Since 1.6.17 the server splits remembered text at 2048 tokens (4096 before) when a request
  names no size, so a longer text can take more LLM calls; `DEFAULT_CHUNK_SIZE` in the
  server's environment sets another size.
- **Bundled cognee is 1.6.13** (was 1.6.6; `_PINNED_COGNEE_VERSION`). The shared
  `~/.cognee-plugin/venv` is upgraded on the next cold boot, which runs the four
  migrations added since 1.6.6 (pipeline run shards, integration sync policies, refresh
  tokens, and who revoked an integration credential). No endpoint the plugin calls was
  removed and no request field it sends was dropped or newly required; the
  `postgres-binary`, `neo4j`, `fastembed` and `ollama` extras the plugin probes for are
  unchanged. The Claude Code, Codex and Cursor plugins move to 1.6.13 at the same time. **Update every Cognee
  plugin on the machine together.** A Cognee plugin still on an older release (OpenClaw
  moves to 1.6.13 in its own change) can put 1.6.6 back into the shared venv when it
  starts the server. 1.6.6 cannot start on a database that 1.6.13 has migrated (Alembic
  reports `Can't locate revision`), so that plugin's local memory stays off until it is
  updated too.
- **The shared venv is never downgraded.** When `~/.cognee-plugin/venv` already holds a
  cognee newer than this plugin's pin, the install step keeps it instead of going back to
  the pin, and adds any drivers the configured providers need at that newer version. The
  events are `cognee.install_skipped_newer` and `cognee.extras_missing_at_newer`.
- This plugin still names a project by the path of its folder. The Claude Code and Codex
  plugins now name it by its git remote (SDK-2022) and still read the folder's tag, so
  they read what this plugin stores in the same folder; this plugin does not read what
  they store under the new tag.
- The telemetry notice starts with `Cognee · `, as in the Claude Code and Codex plugins
  (SDK-2022).
- **The plugin now sends usage telemetry, on by default (SDK-1798).** Earlier
  versions sent none. `Plugin Session Started` is sent when a conversation starts, and
  `Plugin Session Ended` when Antigravity exits. They carry the plugin version, the app
  running it, the operating system and Python version, local or cloud mode, a random id
  of your Cognee plugins, a token for the session, and the cognee SDK's machine id when
  the SDK has created one, which links these events to the SDK's own telemetry; never a
  prompt, an answer, a path, a name or memory text. The first conversation gets a notice
  once, in the agent's context; nothing is sent before it or for that conversation. Turn
  it off with `TELEMETRY_DISABLED=1` in `~/.cognee/.env` or your shell. See "Telemetry"
  in the README.
- **A message of the session-start hook now reaches the agent next to the status line.**
  The adapter dropped it whenever the hook also returned context, so the warnings about
  the key limit and the host Python never arrived. It is now added to the context as
  `[cognee notice] …`, which the telemetry notice also relies on.

### Fixed
- **Session start follows `COGNEE_LOCAL_API_URL`, and `COGNEE_BASE_URL` wins over it
  everywhere.** Session start booted, waited for and registered on `localhost:8011`
  whatever `COGNEE_LOCAL_API_URL` said, while the hooks followed it, so the session
  identity lived on one server and the hooks called another. Session start now falls back
  to `COGNEE_LOCAL_API_URL` before the default, and the hooks and the status line check
  `COGNEE_BASE_URL` first, as session start does: with both set, both halves use
  `COGNEE_BASE_URL`.
  **If you set both to different servers, the hooks now use the other one:** prompts and tool
  calls that went to the server in `COGNEE_LOCAL_API_URL` go to the one in `COGNEE_BASE_URL`.
  To stay on the local server, unset `COGNEE_BASE_URL` or set `COGNEE_BACKEND=local`.
- **A refused git URL is no longer reported as a credentials problem (SDK-2153).** cognee
  1.6.13 answers a git URL with HTTP 403 unless the server runs with
  `ALLOW_HTTP_REQUESTS=true`. Indexing reported that 403 as "unauthorized — check
  COGNEE_API_KEY"; it now quotes the server, which names the setting. The plugin still sets
  neither `ALLOW_HTTP_REQUESTS` nor `ACCEPT_LOCAL_FILE_PATH` on the server it starts.
- **Log lines are stamped to the millisecond (SDK-2022).** Every `ts` in the plugin's logs
  comes from one helper, `_logfiles.log_stamp` (`2026-12-09T10:43:15.482+00:00`), so lines
  written in the same second keep their order.
- **Two hooks that open a new lock file at once no longer fail on Windows (SDK-2025).** On
  Windows, `_file_lock.py` writes one byte into a new lock file and then locks that byte. When
  two processes opened the new file at the same time, Windows refused the second write,
  because the first process had already locked the byte, and Python raised `PermissionError`.
  The second process now skips the write and waits for the lock.

## [1.6.9]

### Fixed
- **Host notifications no longer trigger automatic recall (CLO-1866).** Prompts the host
  sends on its own (`<task-notification>`, `<system-reminder>`, `<scheduled-task>`,
  `<cross-session-message>`, slash-command metadata, an interrupted request, a "suggest the
  next message" request, a Codex file list with no request) were sent to recall as the
  question: each cost a recall and added unrelated passages to the context, and in coding
  memory mode used up the turn. The prompt hook now strips these envelopes from the start of
  the prompt and recalls only on what the user typed (slash-command arguments count), or
  skips recall when nothing is left and logs `recall.lookup_machine_prompt_skipped` with the
  tag name only. Explicit searches, session-start recall and prompt capture are unchanged.
- **`cognee-forget.sh sync` flushes the live session (#559).** Run from the agent's
  shell the sync gets no hook payload, so it did not know which session it belonged to:
  it synced a new, empty session and left the live one unflushed, and a forget could not
  find what was said in the current conversation. It now finds the launch the way a
  dataset switch does (the host's session id where one is exported, then the process and
  the working directory).
- **A graph recall without a session no longer sends an empty session id (CLO-1780).** The
  server took the empty string as a session, rejected it and logged a warning on every
  prompt; the key is now left out when there is no session.

## [1.6.8]

### Added
- **Recall is auto by default (SDK-1393).** Unless recall is pinned, the graph recall on
  each prompt, and a `cognee-search` that names no dataset, send no dataset: a cognee 1.6.6 server
  picks the readable dataset(s) most likely to hold the answer, or searches every readable one
  when it cannot narrow (dataset routing, SDK-1317; best effort). Routing needs a cognee 1.6.6 server;
  an older one searches every readable dataset. Pin a dataset to keep recall on one.
  Saves still go to the active dataset. Session history and guidance, the code
  lane and a `COGNEE_PLUGIN_READ_DATASET_IDS` read set keep their explicit scope; shared agent
  memory's dataset ids are dropped with the dataset under auto recall and kept while restricted; recap, evidence and file-context reads stay on the active dataset.
- **Picking a dataset restricts recall to it.** A switch restricts recall to the new dataset
  (stored as `recall_pinned` in the launch record); the new `switch-dataset.py pin` restricts
  recall to the active dataset without a new session, and so does naming the active dataset (by
  name or id, also when another principal owns it); `switch-dataset.py auto` lifts the
  restriction and leaves saves where they are. `--list` reports the mode in effect (`recall:
  auto|pinned`, and when pinned why: `dataset_picked`, `configured_pin` or `read_dataset_ids`). A
  session switched before this release stays restricted. `auto` is a reserved name: no dataset can
  be switched to or created as `auto`, and `COGNEE_PLUGIN_DATASET=auto` means the default dataset.
- **One message per result.** `switch-dataset.py --json` adds `message`, one or two plain
  sentences for the user, to the `--list` output (which recall is on and why) and to every switch,
  `pin` and `auto` result; the text output prints the same sentences.
- **`COGNEE_PLUGIN_RECALL_MODE` sets the recall mode a session starts in.** `auto` (the default)
  or `pinned` (recall restricted to the session's dataset, reason `configured_pin`), exported or
  in `~/.cognee/.env`; any other value is `auto`. A choice made in the session (`pin`, `auto`, or
  a switch) wins over it for that session. **Behaviour change:** a configured non-default
  `COGNEE_PLUGIN_DATASET` no longer restricts recall: it only names the dataset saves go to. Set
  `COGNEE_PLUGIN_RECALL_MODE=pinned` to keep recall on it. Session start says so once per machine
  and dataset, in the message the user sees, when a non-default dataset is configured,
  `COGNEE_PLUGIN_RECALL_MODE` was never set and the session has not pinned recall itself.
- **`cognee-search`'s CLI fallback follows the recall mode.** With the server unreachable, the
  `cognee-cli` fallback sends no dataset under auto recall and the active dataset when pinned.
  In local-SDK mode recall stays on the active dataset.

### Changed
- **Local mode installs cognee 1.6.6** (was 1.6.5), the first release with dataset routing.
- **The status says when recall is auto.** The status at the top of the injected context and
  `cognee-statusline.sh` read `cognee: auto (<dataset>) · cloud` while recall is not pinned, as
  Claude Code's row does, and the bare name once it is.

### Removed
- **The status line no longer shows the last operation's cost** (`last turn ~$0.06`). It was
  an approximate, often stale reading; the credit balance and the top-up hint stay. The
  credits marker still records `last_op`. Claude Code dropped it the same way.

### Fixed
- **The first session on a new dataset is registered (SDK-1513).** Without a shared
  dataset id, a session registers its dataset by name, and since cognee 1.6.3 the server
  resolves names only among the caller's existing datasets. On a new account the default
  dataset does not exist yet, so the first session was refused with 403: it ran unregistered
  and its status line reported an auth failure. SessionStart now creates the dataset before
  it registers. A 403 that names a dataset is no longer read as a refused key, so an explicit
  plugin identity no longer fails with "refused registration", and the status line no longer
  reports an auth failure for it.
- **Switching to a dataset you don't own under shared memory lands in it (SDK-1393).** Under
  shared agent memory the parent account owns the datasets, so the switch addressed the target
  by its id, and the shared-memory resolver read that id as a *name*: it pinned the session to
  an empty dataset named after the id (creating one when none existed) while reporting the right
  id. A dataset picked by id now resolves as that dataset, the record keeps its name with its
  canonical id, and a dataset the shared role cannot hold is addressed by its id instead of
  forking a copy. Picked by id among datasets that share a name, it also stays the write target,
  including across the periodic refresh, rather than giving way to the parent's same-named copy.
  Present since shared memory became the default. Delete any leftover empty dataset whose name
  is a UUID.
- **No empty agent-owned copy of the shared dataset (SDK-1393).** Under shared memory the sync's
  pre-improve dataset ensure posted the launch's dataset by name with the agent key, and the server,
  which matches a name only among the caller's own datasets, created an empty agent-owned
  `agent_sessions` beside the canonical one. The ensure now skips the by-name create when the name
  has a canonical id, and the dataset listing marks only the canonical row as current, not every
  dataset of that name.
- **Searching another dataset while recall is restricted takes the person's pick (SDK-1393).**
  `cognee-search.sh --dataset <name>` searched any dataset it was named, so an agent could leave a
  pinned dataset on a name it found in a recalled memory. While recall is pinned or limited to a
  read set, the wrapper now refuses a dataset other than the active one (exit 2, a JSON `error`
  saying how to ask, no request sent) unless `--user-picked` marks it as the person's choice: one
  they picked when asked or named in their request. Another dataset is now also read without the
  session id, which is bound to the active dataset. Auto recall, and the active dataset named by
  hand, need no flag.

## [1.6.7]

### Security
- **`<private>…</private>` keeps text out of memory, logs and requests.** Anything you
  wrap in the tag is replaced with `[private]` before the plugin writes it to a file or
  log, sends it as a query, or stores it; the text around it is kept. Spans don't nest:
  each opener ends at the next close, and text between two spans is kept; a span may
  cross lines and carry attributes. An opener with no close is left as plain text. No setting turns this off.
- **Explicit remember is sanitized like automatic capture.** `cognee-remember.sh` text,
  and its `cognee-cli` fallback, now goes through the same `<private>` stripping and
  secret patterns, whatever `COGNEE_CAPTURE` says. So does text passed to
  `cognee-cli.sh remember|add|recall|search`, the source-checkout fallback; a file path
  given there, like a `--file` upload, is still sent byte for byte.
- **Queries are sanitized**: the per-prompt recall and `cognee-search.sh` with its CLI
  fallback. A `--code-query` (here or through `cognee-cli.sh`) is sanitized field by
  field, so it stays valid JSON.
- **Fewer secrets on disk.** `recall-audit.log` sanitizes the prompt and context it
  keeps; the `sync_payload` line in `hook.log` records field names and size instead of
  the payload's first 200 characters.

### Changed
- `COGNEE_CAPTURE_REDACT=false` still turns the secret patterns off, but no longer
  affects `<private>` spans.

## [1.6.6]

### Changed
- **Plugin identity provisioning no longer waits on cognee#4942** (SDK-1002). Effective
  write permissions are computed on the plugin side from routes released servers already
  have, and `create_only` is replaced by per-machine keys (cognee#6113):
  - **Every machine holds its own key; provisioning never logs another one out.** The
    plugin provisions only against a server whose provision route adds keys and revokes
    none (`x-cognee-additive-plugin-keys` in its OpenAPI; cognee#6113). Released servers
    rotate every key on provision, so against them the plugin runs as the principal
    (`auto`) or raises (`true`) instead of provisioning. A key the server rejects (401) is
    replaced in the same session start. A full agent (409) runs as the principal and is
    not silent: every session start warns that this machine is on the personal key and
    points at the `cognee-keys` skill, and the doctor's Memory Sharing line names the key
    limit, until the machine gets its own key.
  - **New `cognee-keys` skill and `scripts/plugin-keys.py`.** Lists the plugin agent's
    keys most recently used first (this machine's marked; `--all` covers every plugin
    agent of the user) and revokes the one the user chooses — the way to free a slot.
  - **Shared-memory registration works on cognee 1.6.3.** The agent registers its session
    with the canonical dataset by UUID only. Since 1.6.3 the server resolves dataset names
    among the caller's own datasets, and the canonical dataset belongs to the parent, so
    sending the name too made every agent registration fail with 403 and the launch fall
    back to the principal.
  - **A refused registration (403) never discards a working key.** Only a 401 marks the
    key dead; blocking it on 403 would make every launch mint another key.
  - **Reverting a fresh identity revokes only that key** (by id), never the plugin's other
    machines' keys.
  - **Effective write permissions.** The dataset picker and the dataset readiness check
    union the identity's direct grants with the shared role's and the tenant's, asked for
    from the server (`GET /permissions/principals/{role|tenant}/datasets`), instead of
    trusting the marker's memo of attempted grants.

- New hook events: `plugin_identity_blocked` (a rejected credential set aside),
  `plugin_identity_reprovisioned` (replaced in the same launch), `plugin_key_revoke_failed`
  and `plugin_capability_probe_failed` (the server's OpenAPI could not be read; no
  provisioning in that launch). `plugin_disconnect_failed` is gone: the plugin no longer
  disconnects itself.

### Fixed
- **A failed venv build logs why.** `cognee_install_failed` now carries the last 300
  characters of what `uv` / `pip` printed, next to the exception. The exception alone
  was the command and its exit status, which could not distinguish a missing
  interpreter from a full disk when the runtime failed to build on Ubuntu 26.04.

## [1.6.5]

### Changed
- **Bundled cognee is 1.6.5** (was 1.6.3; `_PINNED_COGNEE_VERSION`). The shared
  `~/.cognee-plugin/venv` is upgraded on the next cold boot, which runs that release's
  one new migration: additive columns that count embedding tokens apart from LLM tokens.
  1.6.5 lets typed QA and trace entries carry a `node_set`, so `COGNEE_PROJECT_NODE_SET`
  now works against the bundled server: captures are tagged with the project and keep
  the tag through improve. On 1.6.3 the plugin's capability check failed and every
  capture of the session stayed queued
  ([#442](https://github.com/topoteretes/cognee-integrations/issues/442)); a session
  that already recorded that error keeps it, and the next session recovers. 1.6.5 also
  refuses a typed entry that names a different dataset than the one its session is bound
  to. The `postgres-binary`, `neo4j`, `fastembed` and `ollama` extras the plugin probes
  for are unchanged. The Claude Code, Codex and OpenClaw plugins, which share the venv,
  move to 1.6.5 at the same time, so they never reinstall over each other.
- **Shell commands that mention "cognee" are captured again.** Automatic capture used to
  drop any shell command containing the word, which lost most real work inside Cognee
  repositories. Only commands that actually run the plugin or the Cognee CLI are now
  skipped, together with successful read-only lookups (`cat`, `ls`, `grep`, `git log`,
  …). Failures, builds, tests, edits and pipelines are kept. Skips are logged without
  the command text.

### Fixed
- **Reading a secret file through the shell no longer stores it in memory.** Automatic
  capture skipped `.env`, SSH keys, `~/.aws/credentials`, `.npmrc` and the other
  secret-file globs only when the file arrived as a structured path (`Read`,
  `Edit`, …). A shell call such as `cat ~/.aws/credentials`, `less ~/.ssh/id_rsa`,
  `source .env.local` or `grep KEY .env` was captured with its output. A shell
  command is now split into words (quotes removed, `$HOME` / `${HOME}` read as `~`,
  words cut at `|`, `;`, `&`, `<`, `>`, parentheses and backticks) and is not captured
  when any word matches the same globs, `COGNEE_CAPTURE_DENY_PATHS` included. A path
  reached through another variable or a glob (`cat ~/.aws/cred*`) is not recognised.
- **Redaction missed AWS and npm credentials.** The credential rule only fired when a
  secret word ended the name, so `aws_secret_access_key = …`, `aws_access_key_id = …`,
  `SECRET_KEY = …`, `SecretAccessKey` / `SessionToken` in AWS JSON and the
  `.npmrc` `_authToken=` / `_auth=` lines passed through. These names are now
  redacted, as are AWS access key ids anywhere (`AKIA…`, `ASIA…`, … plus 16
  characters), `npm_…` tokens and `pypi-…` upload tokens.

## [1.6.4]

### Changed
- **Local mode no longer downloads anything but the pinned `cognee` package.** Plugin
  directories admit only code that is in the reviewed repository or a
  package pinned to an exact version, and the bootstrap broke that rule twice: when uv
  was missing it ran `curl https://astral.sh/uv/install.sh | sh`, and it let uv fetch a
  standalone Python 3.12 from GitHub when none was installed. Both are gone.
  `session-start.py` now builds the runtime venv only from tooling already on the
  machine: an existing uv (invoked with `UV_PYTHON_DOWNLOADS=never` and a `>=3.10,<3.15`
  interpreter request, so it picks whatever compatible Python is installed instead of
  one it would have to download), otherwise the stdlib `venv` + pip. The only network
  install left is `cognee==1.6.1` from PyPI.
- **The stdlib fallback looks past the hook's own interpreter.** Previously it built the
  venv from `sys.executable` and refused when that was older than 3.10 — on macOS that
  is `/usr/bin/python3` 3.9.6, even with a Homebrew 3.12 beside it. It now probes
  `python3.14` … `python3.10`, `python3`, `python` on PATH, newest first, and uses the
  first inside cognee's supported range (3.10–3.14; a newer Python is skipped too). If uv is present but finds no suitable interpreter, the
  same fallback runs instead of giving up.
- **Local mode has a stated prerequisite: a Python 3.10–3.14 installed on the machine.**
  The hooks themselves still run on 3.9+. Machines with only the macOS 3.9.6 and no uv
  used to be zero-setup through the downloaded interpreter; they now get the existing
  `host_python_too_old_for_venv` refusal at every session start, reworded to name the
  interpreters checked and how to install one, until a 3.10+ Python exists. Cloud mode
  is unaffected. README and `CONFIGURATION.md` updated accordingly.
- **Per-prompt readiness probe sized for a loaded cloud tenant.** Gateway logs from a
  production tenant showed half of the 1 s readiness probes timing out against a
  server whose normal answer takes 0.3 s. `COGNEE_READY_PROBE_TIMEOUT` is now `3.0`
  (was `1.0`). A ceiling, not a cost: a fast server answers exactly as before.
- **Idle/auto improves of one session run at most every 90 minutes.**
  `COGNEE_IMPROVE_COOLDOWN` defaults to `5400` (was `1800`). The session-end final
  sync ignores the cooldown as before.

### Added
- **The missing-interpreter case is now visible in three places, and names the cause.**
  The session-start message opens with *"Cognee requires Python 3.10 or newer (up to
  3.14), and no such interpreter is installed on this machine"*, lists what was
  checked, and says cloud mode is exempt. The status line shows
  `✕ (cognee_needs_python_3_10)` — proven from the SessionStart marker like
  `missing_cognee_base_url`, so it appears at once rather than as a misleading
  `unreachable`. `doctor.py` gained a `Runtime Python` row: the venv's interpreter once
  built, otherwise the 3.10+ interpreter the next session start will use, otherwise
  `MISSING - Cognee needs Python 3.10-3.14`. All three clear on the first session after
  an interpreter is installed.

### Fixed
- **Warm-up buffer mutex lost an append on Windows.** `_buffer_lock` treated a
  `PermissionError` from `O_CREAT|O_EXCL` as a broken lock and fell open without it.
  On Windows that error is what a lock file in the *delete-pending* window answers
  with (the holder unlinked it while another waiter still had a stat handle on it), so
  under contention one writer skipped the mutex and clobbered another's entry — the
  `test_concurrent_appends_do_not_lose_entries` failure on the Windows CI runner. It is
  now treated as a busy signal and retried until the existing deadline.

### Removed
- `_install_uv()` and the `https://astral.sh/uv/install.sh` constant. uv found under
  `~/.cognee-plugin/uv` from an earlier plugin version, or on PATH, is still used.

## [1.6.3]

### Added
- **`COGNEE_CAPTURE_TOOLS` filters Bash by command, and `COGNEE_CAPTURE_DENY_TOOLS`**
  ([#423](https://github.com/topoteretes/cognee-integrations/issues/423)). The
  allowlist accepts Claude Code's permission spelling, `Bash(git:*)`, which matches a
  Bash call whose command starts with that word, so a Bash-heavy session can keep
  `git`, build and test commands while dropping `rg`, `grep`, `cat` and `sed`
  traffic, which was most of what reached the server. The new deny variable uses the
  same syntax and runs after the allowlist, so "everything except search" is one
  line. Bare names and globs behave as before.

### Changed
- **The prompt hook injects the retrieved context only — no conversation history,
  no question template (SDK-904).** With `only_context=true` and a session id, a
  cognee >= 1.6.0 completion recall returns the full prompt its own LLM would have
  received, and the hook injected that string whole: the session's last ten Q&A
  pairs in full (the agent's own previous turns, already in its context window),
  the user's prompt echoed back inside an "answer using this context" template,
  then the retrieved context. On a real install the injected block was a median
  45k characters (~11k tokens) per prompt; the history alone was ~60% of a
  mid-session payload, and 4 of the 5 retrieved passages were that same session's
  own bridged turns. Now:
  - the graph recall (`scope=["graph"]`, `HYBRID_COMPLETION`, `only_context`,
    `top_k` unchanged) is sent **without** the session id, so no history comes back;
  - a second, parallel `scope=["session_context"]` request with the session id
    fetches the server-rendered guidance block (capped server-side), injected under
    `=== Active agent guidance ===` as before SDK-741;
  - `_recall_text.py` (new, shared verbatim by the hook suites) cuts the question
    template away — anchored on the prompt the hook itself sent and the final
    backtick, so it holds for every server template — and shrinks the context:
    passages that are this session's own bridged chunks are dropped, each remaining
    passage is capped at `COGNEE_RECALL_PASSAGE_CHARS` (default `2000`, cut at a
    paragraph break and marked), entity bullets that say nothing (`X is a concept.`,
    `X belongs to set …`) are pruned, facts are kept, and `COGNEE_RECALL_CONTEXT_CHARS`
    (default `12000`) trims passages from the end as a last resort. An item the
    trimmer cannot read is injected whole (fail-open) and logged.
  - Measured on captured server output: 44.6k → 3.2k characters on a mid-session
    prompt whose turns were already bridged; 34.7k → 6.9k when every passage came
    from another session.
  - New events: `recall.context_trimmed` (with the per-step counters),
    `recall.context_unparsed`, and `recall.guidance_absent` for a 404 on the
    guidance request (no guidance exists yet — an answer, not an error).
- **The code lane injects only when it found something.** A `query_facts` payload
  with an empty `facts` list — 36 of 57 armed turns on a real install — is a miss,
  not a hit, and is no longer injected as raw JSON. Non-empty facts render one line
  per symbol (`name [kind] file:line`, then `→ relation target`) instead of JSON.
- `pre-compact.py` is unchanged: at compaction the conversation history is about to
  be dropped, so the full item is still the right anchor there.

### Fixed
- **A misspelled capture pattern no longer disables capture in silence.** `Bash(rg)`,
  `Bash()` and the like used to match nothing, which switched off capture for every
  tool with no message anywhere. They now raise in the policy: the store hook skips
  the trace and logs `capture_tools_invalid`, the warmup drain leaves its buffer
  untouched instead of consuming it, and the recall hook repeats the problem to the
  user on every prompt until the value is fixed.

## [1.6.2]

### Changed
- **Bundled cognee is 1.6.1** (was 1.6.0; `_PINNED_COGNEE_VERSION`). The shared
  `~/.cognee-plugin/venv` is upgraded on the next cold boot, which runs that
  release's migrations. 1.6.1 is a patch release: chunks carry their document's
  external metadata into hybrid retrieval, provenance is scoped to the caller's
  readable datasets, and `dlt` is now a core dependency, which the venv install
  pulls in on its own. The `postgres-binary`, `neo4j`, `fastembed` and `ollama`
  extras the plugin probes for are unchanged in 1.6.1.

### Fixed
- **No false `✕ (incorrect_llm_api_key)` for a server the plugin did not start**
  ([#371](https://github.com/topoteretes/cognee-integrations/issues/371),
  [#377](https://github.com/topoteretes/cognee-integrations/issues/377)). The idle
  watcher validated the LLM key for every loopback `COGNEE_BASE_URL`, but a docker or
  systemd cognee published on `127.0.0.1` reads its key from its own environment. With
  no key in the plugin's environment the check wrote `not_set`, and the status line
  showed a permanent ✕ while the server answered LLM calls normally. The check now
  runs only against a server the plugin started. It is skipped, and any earlier
  verdict withdrawn, when a server answers on the port without the
  plugin's pidfile. When nothing answers yet (the plugin's own server still booting),
  the check runs as before.
- **Explicit remember no longer loses every save after the first on cognee >= 1.6.0**
  ([#444](https://github.com/topoteretes/cognee-integrations/issues/444)). Inline
  text was uploaded as `{node_set}.txt`, and cognee 1.6.0 treats an upload's
  filename as its identity in the dataset: a known name arriving with different
  content is refused with a 409. So after the first `user_context` remember in a
  dataset, every later one was refused, and with the default background write the
  failure only reached the server log. Inline text now uploads as
  `{node_set}-{sha256[:32]}.txt`: distinct texts get distinct names, and the same
  text reuses its name, which the server's content-hash dedup keeps a no-op.
  `--file` uploads keep their real basename, since the extension selects the
  server-side loader.
  A background remember that the server refuses for another reason can still
  report `queryable: true`; that half of #444 is still open.
- **Session sync no longer skips a backend whose `/health` is slow**
  ([#443](https://github.com/topoteretes/cognee-integrations/issues/443)). Every
  session sync first checks the backend with a `/health` probe that gave up after a
  hard-coded 1.5s, so on a tenant slower than that each sync was recorded as
  `unreachable`, nothing was submitted, and the replay backlog never drained, while
  `cognee-doctor`, which waits 5s, reported the same backend as reachable. The probe
  now waits 2s by default and reads `COGNEE_REACHABLE_TIMEOUT` (seconds); `0`,
  negative, non-finite and unparsable values fall back to the default.

## [1.6.1]

### Added
- **`COGNEE_RECALL_MIN_PROMPT_CHARS` — skip recall on short prompts.** The
  per-prompt context lookup ran on every prompt of five or more characters, so
  acknowledgements and one-word nudges ("Try again", "approved") each cost a
  lookup and an injected context block. Raising the floor (surrounding
  whitespace not counted) skips recall for shorter prompts; values below `5` or
  non-numeric fall back to the stock gate, and unset nothing changes. Prompt
  capture keeps its own five-character floor, so short replies still enter the
  session record. Contributed by @nagelm (#403).
- New event: `recall.lookup_short_prompt`.

- **Graph recall is scoped to the session's project.** Every prompt's graph
  recall searched the whole dataset, so on a shared graph other projects'
  documents and sessions dominated the hits. A session that names a project
  (`COGNEE_PROJECT_NODE_SET`, or the recall-only `COGNEE_RECALL_PROJECT_NODE_SET`)
  now sends `node_name=[<project>, <shared sets>]` with the `OR` operator on the
  graph scope. `COGNEE_RECALL_SHARED_NODE_SETS` (default `global,user_context`)
  names the sets every project may read, so preferences saved with
  `cognee-remember` stay recallable everywhere; `COGNEE_RECALL_PROJECT_SCOPE=false`
  turns scoping off. Session, trace and code recall stay unfiltered, and nothing
  changes without a project name. In the author's A/B over 18 judged prompts
  across five projects, cross-project bleed fell from 0.72 to 0.06 and injected
  context shrank by 20%. Contributed by @nagelm (#402).

- **Per-operation timeouts for remember and register.** Only recall was
  tunable; the explicit remember submit and the session register call had
  hardcoded client timeouts. `COGNEE_REMEMBER_TIMEOUT` (default `120`) and
  `COGNEE_REGISTER_TIMEOUT` (default `15`) now set them independently, falling
  back to those historical values when unset, malformed, zero, negative or
  non-finite; an explicit caller timeout still wins. The README's new "Per-operation timeouts" table also
  documents `COGNEE_RECALL_BUDGET` and `COGNEE_RECALL_TIMEOUT`. Originally
  contributed by @RajdeepKushwaha5 (#167), reworked by @rshkarin (#259).


### Fixed
- **Capture hooks no longer wait on identity lookups in HTTP mode.**
  `store-to-session.py` resolved the session with `load_resolved()`, which
  queries `/agents/connections/me` and then `/users/me` (10s timeout each) on
  every PostToolUse and Stop. Only the local SDK path uses the user id, so the
  lookup now runs only in that mode; on a slow backend HTTP mode no longer
  waits up to ~20s before an entry is written or buffered. Diagnosed by
  @Zozi96 (#270).

- **A mid-session `COGNEE_BASE_URL` change is reported.** Hooks re-read
  `~/.cognee/.env` in every process, so editing the URL during a session reached
  later hooks while the session stayed registered on the server SessionStart
  connected to, and it half-applied silently. SessionStart now records the
  launch's server; when a later prompt resolves a different one, the recall hook
  shows a one-time notice naming both servers and asking for a new session
  (events `endpoint.base_url_changed_mid_session`). Nothing is re-registered
  mid-session. Prompted by #262 by @rshkarin (a rework of #192 by @SaviPandey).

- **Dataset names are sanitized for cognee.** cognee rejects a dataset name
  containing a space or a dot, and a `COGNEE_PLUGIN_DATASET` like `my project`
  or `team.v2` used to reach the server unchanged and fail every write. The
  configured name now has spaces and dots replaced with `_` (logged as
  `config.dataset_name_sanitized`); nothing else changes, so every name the
  server already accepts stays exactly as it is. The switch-datasets command
  refuses such a name and suggests the sanitized form instead of rewriting it.
  Code-graph datasets for repositories with a dot in their name (`foo.js`) are
  now `codebase-foo-js-…` and can be indexed. The rule is shared across
  integrations in `integrations/conformance/dataset_name_cases.json`. First
  implemented by @eiza763 (#226).
- **A dataset switch whose sync times out fails cleanly.** The pre-switch sync's
  timeout escaped as a crash, so `--force` could not continue past it; it is now
  reported as a sync failure (exit code and `switch.sync_timeout` event), and a
  malformed or non-positive `COGNEE_SWITCH_SYNC_TIMEOUT` falls back to 900s.

## [1.6.0]

### Changed
- **Bundled cognee is 1.6.0** (was 1.5.4; `_PINNED_COGNEE_VERSION`). The shared
  `~/.cognee-plugin/venv` is upgraded on the next local-mode session start, which
  runs that release's migrations. 1.6.0 made `fastembed` and `onnxruntime` core
  dependencies (the `fastembed` and `codegraph` extras are now empty shims), so the
  venv grows and a cold install takes longer. Search and recall now answer an
  unresolvable dataset name, or a dataset without a graph yet, with `404` instead
  of an empty list; the explicit search path (`cognee-search.sh`) treats that as an
  empty result rather than an error, as the prompt hook already did.
- **One recall request per prompt, and the memory block is what the LLM would have
  been given (SDK-741, cognee #5085).** With `only_context=true`, a completion search
  type on cognee 1.6.0 returns one item per dataset whose `text` is the full LLM
  input: the conversation history for the session, the question with the retrieved
  graph context rendered through the retriever's template, and the session guidance
  block (a separate `system_prompt` field carries the task template and is ignored).
  `session-context-lookup.py` therefore no longer fans out over the `session`,
  `trace`, `session_context` and `graph` scopes, in HTTP mode and in the in-process
  `cognee.recall` mode alike: the single request is `scope=["graph"]`,
  `HYBRID_COMPLETION`, `only_context=true`, with the session id — kept explicit
  because the server's `auto` scope would add raw session entries next to the prompt
  (or short-circuit the graph on a session hit) and an unpinned type lets the router
  pick `CHUNKS`, which builds no prompt. The item's `text` is injected whole under
  `=== Cognee memory ===` (label `[cognee-memory]`, formerly `[graph-snapshot]`); the
  1500-character cap is gone, since the context sits in the middle of that string and
  the guidance at its end, so a cut removed exactly what memory is for — `top_k`
  bounds the size server-side. The header keeps its hit-count wording;
  `last_recall.json` keeps all five `hits` keys, the retired ones at zero, and
  `per_scope` lists only the scopes dispatched. The optional code-graph lane is
  unchanged and still runs only on identifier-shaped prompts. Against a pre-1.6.0
  server the item holds the bare retrieval context and is rendered the same way; the
  session layers are then not injected.

- **Automatic improves run at most every 30 minutes** per session (was 10):
  `COGNEE_IMPROVE_COOLDOWN` now defaults to `1800`. The idle and auto triggers honour
  it, and a failed attempt arms the same window as a backoff; the session-end sync,
  the sync skill and a dataset switch still improve regardless.
- **Search is graph and code only.** `cognee-search.sh` no longer has a `--session`
  mode and no longer defaults to session-then-graph; every search is a graph-scope
  recall (or `--code`). The session cache is written and bridged, never searched:
  on cognee 1.6.0 the graph item's prompt already carries this session's history.
- **The "from past sessions" count is gone** from the memory header, the status
  line and `last_recall.json` (`cross_session_hits`). It guessed provenance by
  looking for the session id inside each graph passage; the 1.6.0 memory item is one
  rendered prompt that mixes history, retrieved context and guidance, so no substring
  can say where a fact came from, and memory is graph-only recall now anyway.

### Fixed
- **Fresh installs against cognee 1.6.0 could not mint their owner API key
  (SDK-740).** cognee 1.6.0 stopped baking `default_password` into the default user:
  the server creates that user at startup only when `DEFAULT_USER_PASSWORD` is set,
  sets the password once, and never rewrites a stored one. The owner-key bootstrap
  logs in as `default_user@example.com` / `default_password`, so on a fresh venv the
  login answered `400 "This user does not have a password"` and the plugin never got
  a key. The server this plugin boots is now started with
  `DEFAULT_USER_EMAIL=default_user@example.com` and
  `DEFAULT_USER_PASSWORD=default_password` (the literals every Cognee plugin shares,
  since they all share one server and one database), `setdefault` so an operator's
  own `DEFAULT_USER_*` export wins. Existing installs are untouched: their user row
  already holds that password. `COGNEE_USER_EMAIL`/`COGNEE_USER_PASSWORD` still pick
  the user the plugin logs in as, and a non-default user must already exist. Against
  a server the plugin did not start, the two 400 answers now produce an actionable
  message (start the server with `DEFAULT_USER_PASSWORD` matching
  `COGNEE_USER_PASSWORD`, or set `COGNEE_API_KEY`) instead of the generic "set the
  credentials correctly". README gains a paragraph on where the default user's
  password comes from and what to set for an externally managed server.

## [1.5.2]

### Added
- **The status bar says when credits are not enough, and where to top up.** Until now a
  cloud tenant that ran out of credits saw nothing: every recall, save and improve came
  back `HTTP 402 Payment Required`, the plugin logged it as a generic `recall_error` and
  moved on, and the credits segment kept showing the last balance it had read — or
  nothing at all on a tenant whose billing overview could not be fetched. Now a 402 from
  any billable route (recall, trace/answer save, `/remember`, improve) is recorded on the
  tenant's credits marker as `payment_required: {op, at}`, and the segment renders it:
  - balance above a dollar but refused: `credits: $2.04 (not enough for recall)`;
  - a dollar or less left: `credits: $0.61 · top up: https://platform.cognee.ai/billing` —
    the cloud refuses requests before the balance reaches zero, so the threshold is a
    dollar, not zero;
  - refused with no balance reading at all (the platform fetch itself failed): `credits: not enough for recall`, with the top-up link.

  The top-up link is the production billing page; staging and dev sessions set
  `COGNEE_BILLING_URL` (the web frontend's host is not derivable from the tenant host).
  The platform API host the balance is fetched from IS derived from the service URL:
  beside a `tenant-<id>.<env>.cognee.ai` data plane it is `api.<env>.cognee.ai`, so a dev
  tenant asks the dev platform instead of production (which answered `401` and left the
  segment blank). A non-tenant URL falls back to the production platform;
  `COGNEE_PLATFORM_API_URL` overrides.

  The next billable operation that succeeds clears the note, so a top-up shows through
  on the following prompt. The note is written under the same per-tenant lock as the
  balance and survives the balance refresh: a small positive balance can still be "not
  enough", and only a successful operation knows otherwise. New events:
  `credits_payment_required`, `credits_payment_cleared`, `credits_marker_write_failed`.

### Removed
- **The `· switched` status-line tag.** After `/cognee-switch-datasets` the bar appended
  a faint `· switched` after the mode. The dataset name beside it already says which
  dataset the session is on, so the tag added nothing, cluttered the line, and read
  as a state that wanted acting on. Gone; the launch record still carries
  `switched_at` for the hooks.

### Fixed
- **The recall header no longer reports buffered writes as saved (SDK-467).** The
  store hook bumped the same save counter whether a trace or answer reached the
  server or was diverted to the warmup buffer, so an outage read as a normal run
  of saves — `saved last turn 1 prompt / 6 trace / 1 answer` on every prompt
  while nothing reached the server. Buffered writes now have their own counter
  kinds (`trace_buffered`, `answer_buffered`) and the header shows them as their
  own segment, followed by what still waits for replay across every session on
  the machine and how long the oldest entry has waited:

  ```
  Cognee memory: 0 memory hits · memory warming up (3 turns) · saved last turn 1 prompt / 0 trace / 0 answer · buffered last turn 6 trace / 1 answer (not saved yet) · 7 awaiting replay, oldest 20d
  ```

  Nothing is added when nothing was buffered and nothing awaits replay, so the
  healthy header reads exactly as before. To make the age visible, every buffered
  entry now carries a `_buffered_at` stamp in `~/.cognee-plugin/antigravity/bridge/`;
  like the ambiguous-replay marker it is stripped before the entry is sent, so
  nothing new reaches the server. Entries buffered before this release take their
  file's mtime, a lower bound on their age.
- **A prompt whose recall is skipped because the server is known bad now gets a
  header too.** It used to return nothing — no header, no sign that memory was
  off — and because the save counter was only read on a successful recall, the
  first header after recovery presented weeks of buffered writes as one turn's
  saves. The header now reads `Cognee memory: recall skipped (server unreachable)`
  (or `auth failed` / `server error` / `server not responding`), followed by the
  saved, buffered and awaiting-replay segments, and the counter is read and reset
  on every prompt. The model receives the same line as its context.
- **`cognee-plugin metrics` reports buffered writes apart from saves.** The
  offline rollup added warmup-buffered writes to the saved totals and ignored the
  after-error buffering entirely. It now has a `buffered` section (`trace` /
  `answer`) fed by `store_buffered_warming`, `trace_buffered_after_error` and
  `store_buffered_after_error`, and `saves` counts only what the server received.
- **Skills reached for the `cognee-cli` before the server, and the CLI paths were
  unreachable anyway (SDK-622).** The `setup` and `local-ui` skills — shipped
  identically to the Codex plugin's — declared `uv run cognee-cli ...` the
  "primary interface"/"primary launcher", contradicting `memory`'s own
  server-first rule. Both assumed a cognee **source checkout**:
  `scripts/cognee-cli.sh` exits 64 anywhere else, and bare `uv run cognee-cli`
  bypassed even that wrapper while never using the plugin's own venv, which in
  cloud mode is never built at all.
  - `setup` is now **Cognee Connection And Status**, answering from
    `scripts/doctor.py --json` and an HTTP `/health` probe, with the CLI demoted
    to a last resort gated on *local mode plus a checkout*. Dropped `uv sync
    --dev --all-extras --reinstall` and `serve --logout`.
  - `local-ui` **checks the mode first and stops on cloud**, and no longer
    competes with `setup` for "is Cognee running?".
  - Every remaining CLI invocation routes through `scripts/cognee-cli.sh`.
- **The recommended "server-first" `curl` 401'd in local mode**, because
  `${COGNEE_API_KEY:-}` is empty there — the key is minted into
  `~/.cognee-plugin/api_key.json` and never exported. Recall now goes through
  `scripts/cognee-search.sh`, and the raw-endpoint form resolves credentials with
  `eval "$(scripts/cognee-forget.sh env)"` first.
- **`memory`'s Forget section was CLI-only.** It offered only `cognee-cli forget
  --dataset ...`, despite the plugin shipping `scripts/cognee-forget.sh`. It now
  walks the guided server-side flow (sync, resolve dataset id, judge candidates
  by raw content grouped by session, confirm, delete) with the CLI as fallback.
- **A local server's redirect broke every by-name dataset switch (SDK-622).**
  `switch-dataset.py` failed with a bare `307` for any dataset named rather than
  addressed by UUID, so the dataset picker could not switch at all. Real Cognee
  servers disagree about the trailing slash on `/api/v1/datasets` and answer 307
  to the spelling they do not serve — in **opposite** directions: cloud tenants
  redirect the bare path to the slashed one, a local server redirects the slashed
  path to the bare one. The clients hard-coded the slash for the cloud's benefit,
  and urllib's `HTTPRedirectHandler` refuses to replay a POST across a 307 (it
  raises `HTTPError` instead), so the create surfaced as a 307 the caller treated
  as a failure. Because `ensure_dataset_ready_via_api` runs unconditionally on the
  by-name path, an *existing* dataset failed exactly like a new one.

  Both HTTP helpers (`_json_http_request` and `config._cloud_http_request`) now
  replay a 307/308 themselves, preserving method and body, so either spelling
  works against either server shape. The replay is **same-origin only** — these
  requests carry `X-Api-Key`, which must never be sent to another host — and
  bounded to two hops, so a redirect loop cannot spin a hook. A cross-origin
  target, a missing `Location`, or any other status leaves the original error
  untouched. The two `# trailing slash on purpose` workarounds are gone.

  The suite missed this because the mock server accepted both spellings
  unconditionally. It can now redirect either way
  (`set_collection_redirect`), and the regression tests assert dataset creation
  through both helpers in both directions, plus the same-origin gate and the
  refusals.
- **Repo indexing submitted the repository under a field the server had stopped
  reading, so every index 400'd ([#420](https://github.com/topoteretes/cognee-integrations/issues/420)).**
  cognee 1.5.4 renamed the form field that carries the repository spec on
  `POST /api/v1/remember` with `content_type=code` from `repositories` to
  `raw_data`. The plugin still sent the old name, and an unrecognised multipart part is
  dropped by the server rather than refused — so each request arrived naming no
  repository at all and came back `HTTP 400: content_type='code' requires at least
  one repository path or git URL in 'raw_data'`. Local paths and git URLs failed
  alike. The spec now goes in `raw_data`. The bundled server has been pinned to 1.5.4
  since the previous release, so a fresh install hit this on its first
  `/cognee-code`.
- **A 400 the server could explain was reported as "your server is too old".** The
  error branch treated any 400 whose body mentioned `content_type` as a server
  predating `content_type='code'`. Every 400 the server's code branch raises names
  that field — including the one above — so the actionable message was overwritten
  with advice to upgrade a deployment that was already new enough, and the reporter
  of #420 spent the session chasing the wrong problem. Only the server's own
  "Unsupported content_type" wording counts as a version problem now; every other
  400 is passed through verbatim.

## [1.5.1]

### Fixed
- **Hotfix: the hooks run on Python 3.9 again (SDK-617).** Every hook script
  failed at import time under a 3.9 `python3` — the one macOS ships with the
  Xcode Command Line Tools — with `TypeError: unsupported operand type(s) for |`,
  because `X | None` annotations are evaluated when a function is defined.
  Nothing in the hooks needs 3.10 at runtime: they are stdlib HTTP clients, and
  cognee runs in the uv-managed Python 3.12 venv the bootstrap builds. Every
  script now carries `from __future__ import annotations`, so the plugin works
  on any Python 3.9+ host; the shared suite runs on 3.9 in CI to keep it that
  way. Shipped in place, without a version bump.
- **The uv-less install fallback refuses a host python older than 3.10.** When
  uv is unavailable and cannot be downloaded, the bootstrap builds the runtime
  venv from the host interpreter, which then inherits cognee's 3.10+ floor.
  Instead of building a venv cognee cannot install into, it now logs
  `host_python_too_old_for_venv` to `~/.cognee-plugin/antigravity/hook.log`, prints the interpreter path and
  version to stderr, and leaves a marker that every following SessionStart turns
  into a systemMessage naming the fix (install uv or a 3.10+ python3) until a
  venv is built. README states the requirement up front: 3.9+ for the hooks,
  3.10+ only for that fallback.

### Changed
- **Per-prompt recall dispatches every scope at once.** The scopes (`session`,
  `trace`, `session_context`, `graph`, plus the `code` lane when it is armed)
  were requested one after another, so every cheap scope was a full round trip
  on top of the graph search — three of them against a cloud server — and an
  armed code lane could burn seconds before graph even started. All scopes are
  now in flight together and the prompt waits for the slowest one, not the sum;
  the results are folded into the same injected context, in the same order.
  With the graph search the only expensive call, a prompt's recall now costs
  about what the graph search alone costs.
  - The per-prompt recall now has one knob: `COGNEE_RECALL_BUDGET` (default
    4s) is the deadline every scope gets. With the scopes concurrent, a
    per-scope timeout and a whole-recall budget bounded the same interval, so
    `COGNEE_RECALL_TIMEOUT` is no longer read by this hook (it still bounds the
    explicit `cognee-search` path). `recall_budget_exceeded` fires only when
    the budget is too small for any request at all.
  - A refused connection or a 401/403 no longer cuts the fan-out short (every
    request is already in flight and fails in the same round trip); it is still
    recorded as one verdict per prompt, never one per scope.
  - `per_scope` in the `context_lookup_*` events keeps its canonical order and
    per-scope `elapsed_ms`, which now overlap rather than add up.
  - The `context_lookup_hit` / `context_lookup_empty` events now also carry the
    recall's aggregate `elapsed_ms` (previously Claude Code only): with the
    per-scope timings overlapping, the total is no longer their sum, so it is
    logged outright.

- **No background credits polling.** The exit watcher polled the billing
  overview every 5 minutes for the life of every open terminal so the
  status-line balance would not age out of its 15-minute TTL while idle. That
  was the plugin's only idle network traffic, and its throttle read a marker
  field that does not exist until a refresh has succeeded for the connected
  tenant — with no tenant binding (self-hosted remote server, unresolved
  connection lookup) it fell through to a refresh attempt every 2 seconds and
  ~14k `credits_refresh_skipped_no_tenant` log lines a day. The balance cannot
  move from this machine while it is idle, so the poll is gone: the hook-time
  refreshes (prompt start, turn end, remember, improve) are the whole cadence.
  The renderer no longer hides an old reading; past 15 minutes it appends an
  age hint (`credits: $14.23 (2h ago)`), and hides only once the entry is
  older than the marker's own 7-day prune. `COGNEE_CREDITS_CHECK_INTERVAL` and
  the `exit-watcher:credits_check_error` event are retired.

## [1.5.0]

### Added
- **Plugin identity: the plugin can now run as its own cognee agent sub-user.**
  Cognee servers that expose `POST /api/v1/integrations/plugins/antigravity/provision`
  mint a dedicated agent identity (sub-user + labeled API key) per plugin, so the
  dashboard attributes sessions, traces, and datasets to *this plugin* instead of
  the shared principal key. The provisioned key is cached per service URL at
  `~/.cognee-plugin/antigravity/agent_key.json` and outranks the env/cached
  principal for data-plane traffic; datasets the agent creates are auto-shared
  to the parent user.
  - **Identity policy is `COGNEE_PLUGIN_IDENTITY` = `auto` (default) / `true` /
    `false`.** `auto` provisions only in service of shared agent memory (below) and
    reverts to the principal when that cannot be wired, so nothing the principal
    owns is ever stranded; `true` is explicit and strict — provisioning is required
    and never falls back to the owner; `false` runs as the principal and ignores a
    cached identity.
  - **Safe create-only provisioning, credentials bound to server and principal.**
    Provisioning uses the SDK's `create_only` contract and never rotates an existing
    key; a credential the server rejected is blocked and never reused, and one bound
    to another principal is never used. Under `true` those stop with an error; under
    `auto` the plugin runs as the principal and logs why. Local startup is serialized
    with an OS lock; credential files are written atomically with owner-only
    permissions. Servers without `create_only` (or the provision endpoint) leave
    `auto` installs on the principal.
  - the doctor reports the new key source as **Plugin identity**.
- **Shared agent memory (default): one memory across all of your plugin
  agents.** A plugin identity is its own user, and cognee's grants flow
  child→parent only — left alone, per-plugin identities would silo memory
  (Antigravity could not recall what Claude Code stored). Session start now wires
  the agent into a shared `cognee-agent` role in your tenant (created for a
  tenant-less fresh install) with read+write on your datasets, backfilled on
  every launch and every ~60s by the idle watcher so a dataset another plugin
  creates shows up without a restart. The launch's dataset becomes a
  canonical, user-owned dataset addressed by UUID (`dataset_id`/`dataset_ids`
  on the launch record) — a name only resolves among datasets the caller owns,
  which would fork an empty per-agent copy — and recall, remember, the
  session-entry store, improve and the skills all address it that way;
  pre-existing same-named copies stay in the recall set.
  - **Opt out** with `"shared_agent_memory": false` in config.json or
    `COGNEE_SHARED_AGENT_MEMORY=false` for separated, per-plugin memory (the
    previous behaviour, name-addressed). The agent is removed from the
    shared role — it can no longer read or write your datasets — keeps its
    identity, and starts writing to its own, private dataset; what it shared
    before stays in your user's dataset (still yours, still visible in the
    dashboard). Re-enabling puts it back into the same role and dataset.
  - Degrades to separated memory — never fails a session — when the server
    has no permissions API or cannot store session entries by dataset UUID,
    when you are not the owner of your tenant, or when a tenant-less user
    already owns datasets (activating a tenant would hide them). Under
    `auto` an install that hits one of those stays on the principal.
  - Every tenant/role/grant call runs as the *principal*: an agent key can
    never widen its own access (server-enforced, owner-only).
  - the doctor shows **Memory Sharing** (`shared (role: cognee-agent)` /
    `separated (<reason>)` / `principal (...)`).
- **Dataset UUIDs throughout registration, remember, improve, recall, and
  switching.** A UUID-shaped dataset is addressed as an id; effective write
  permissions (not ownership alone) determine the datasets you can switch to,
  and a failed switch persistence keeps the previous session and unregisters
  the unused new connection.
- **Explicit graph read datasets** through `COGNEE_PLUGIN_READ_DATASET_IDS`
  (a JSON array of UUIDs): federated graph recall separate from the session's
  single write dataset; it takes precedence over the datasets shared memory
  resolved.
- **Agent connections now self-declare `type: "antigravity"`** at
  `POST /api/v1/agents/register` (previously the generic `"api"`). Note: the
  server's plugin registry does not list `antigravity` yet, so provisioning
  answers 404 and identity mode `auto` stays on the principal until it does.

## [1.4.3]

### Added

- Native Antigravity package metadata, four named hooks, and Cognee skills.
- A bounded transcript adapter that reads only the final 1 MiB of JSONL to map
  Antigravity invocations, tool output, and completed responses into Cognee memory
  events.
- Plugin-specific backend selection through `COGNEE_ANTIGRAVITY_BACKEND`, shared
  `~/.cognee/.env` configuration, and private hook state under
  `~/.cognee-plugin/antigravity/`.

### Changed

- Align the shared runtime with current Claude Code and Codex: provider extras,
  code-graph indexing, dataset-aware sync, bounded logs, stale-state cleanup,
  recall accounting, and persistent improve cooldowns.
- Remove legacy config-file routing and full-transcript sync fallbacks.
- Support documented `executionNum` Stop payloads, deduplicate retried tool
  steps, and correlate out-of-order tool results by their call identity.
- Renew bootstrap ownership when a conversation resumes after its host exits.

### Safety

- Installing with `agy plugin install` never edits Antigravity settings; the plugin
  is registered through its native manifest and hook declarations.
