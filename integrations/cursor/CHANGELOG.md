# Changelog

All notable changes to the **cognee-memory** Cursor plugin are documented here.

The version here matches the `version` field in `.cursor-plugin/plugin.json` and the
`cursor` entry in `integrations/inventory.yml`.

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
  the session for the project apart, and the request carries `[<project>, <shared sets>]`. The
  filter also holds while the session's project state is pending or holds an error. A recall that
  names no session (the recap) still reads all projects.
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

## [0.1.5]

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
  not ask for it, the session start shows one line: Cursor's memory learns less
  while that server runs. It does not learn from feedback on its answers (unless the server
  reports that `AUTO_FEEDBACK` is on), and it adds new lessons only when a session ends. The
  line says how to change that: set `COGNEE_CODING_MEMORY=false` in `~/.cognee/.env` and close
  every session that uses Cognee. The plugin reads the mode from the server's `GET /health`
  (`modes`, in newer cognee), and from the server pidfile when the server does not report it.
  It never restarts or stops the server.
- **`hook.log` records every hook run (SDK-2022).** `hook_runner.py` appends one
  `hook_run` line per run: the hook, when it started (to the millisecond) and how long
  it took, how it ended, the line shown and the text added for the model (cut at
  64 KiB), with `<private>` spans removed and secrets masked. Never the prompt or the tool input; it stays in the local log. Same runner
  as Claude Code.

### Changed
- **Claude Code now starts the shared local server in coding mode by default.** This
  plugin and Codex still start it in normal mode. With default settings, whichever session starts
  the server sets its mode for every plugin, and when it is coding mode, Cursor session start
  says that its memory learns less. `COGNEE_CODING_MEMORY=false` in `~/.cognee/.env` puts every
  plugin back in normal mode (the previous behaviour), and `COGNEE_CODING_MEMORY=true` puts every
  plugin in coding mode; see the README.
- **Bundled cognee is 1.6.19** (was 1.6.13; `_PINNED_COGNEE_VERSION`). The shared
  `~/.cognee-plugin/venv` is upgraded on the next cold boot, which runs the two
  migrations added since 1.6.13 (memory withdrawals and the OMP revision store).
  No route was removed from the server's API, and the `postgres-binary`, `neo4j`,
  `fastembed` and `ollama` extras the plugin probes for are unchanged. The Claude Code, Codex, Antigravity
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
  unchanged. The Claude Code, Codex and Antigravity plugins move to 1.6.13 at the same time. **Update every Cognee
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
- The telemetry notice and the line shown when a hook fails start with `Cognee · `, as
  in the Claude Code and Codex plugins (SDK-2022).
- **The plugin now sends usage telemetry, on by default (SDK-1798).** Earlier
  versions sent none, and the README said "Nothing is sent anywhere else". `Plugin Session Started` is sent when a session starts, resumes, is
  cleared or compacted, and `Plugin Session Ended` when it ends. They carry the plugin
  version, the app running it, the operating system and Python version, local or cloud
  mode, feature switches, a random id of your Cognee plugins, a token for the session, and
  the cognee SDK's machine id when the SDK has created one, which links these events to
  the SDK's own telemetry; never a prompt, an answer, a path, a name or memory text. The
  first session gives a notice once, through the agent's context because Cursor cannot
  show a hook message to the user; nothing is sent before it or for that session. Turn
  it off with `TELEMETRY_DISABLED=1` in `~/.cognee/.env` or your shell. See "Telemetry"
  in the README.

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

## [0.1.4]

### Fixed

- **A key the workspace refuses is paused for 24 hours (CLO-1938).** When Cognee Cloud
  answers 401 with `WWW-Authenticate: ApiKey error="api_key_rejected"`, the plugin records
  that this workspace refuses that key (a hash under `~/.cognee-plugin/rejected-api-keys/`,
  never the key) and sends nothing more with it for 24 hours: recall, saves and code-graph
  calls all stop, and the writes that were buffered stay buffered. Requests resume at once
  when the key resolved from your configuration changes; otherwise the key is tried once
  more after 24 hours, and another refusal starts a new day. Captures queued while the key
  is refused wait up to 30 days for it; those of a key you replace are not sent with the new
  one, which may belong to another account, and are dropped after 7 days. A plain 401 without the marker behaves as before. A refused key of
  your own is reported once per host, at session start and on the next prompt; a refused
  per-machine agent key is replaced with your key at session start, with no message. On a
  Cognee Cloud address the plugin never tries a password login.
- **The dataset list is asked for at the address each server answers.** Cognee Cloud routes
  `/api/v1/datasets/` and the open-source server `/api/v1/datasets`, and each answers the
  other spelling with a redirect, a second request. The spelling now follows the server.

## [0.1.3]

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

## [0.1.2]

### Added
- **Recall is auto by default (SDK-1393).** Unless recall is pinned, the graph recall on
  each prompt, and a `cognee-search` that names no dataset, send no dataset: a cognee 1.6.6 server
  picks the readable dataset(s) most likely to hold the answer, or searches every readable one
  when it cannot narrow (dataset routing, SDK-1317; best effort). Routing needs a cognee 1.6.6 server;
  an older one searches every readable dataset. Pin a dataset to keep recall on one.
  Saves still go to the active dataset. While recall is auto, the credit line says "based on
  Cognee memory" instead of naming the active dataset. Session history and guidance, the code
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
  `pin` and `auto` result; the text output prints the same sentences, and the skills relay them.
- **The status bar extension's picker knows auto recall.** Its first entry, `auto (best-matching
  dataset)`, sets recall back to auto; the active dataset's row shows the recall mode (with the
  script's `message` saying why) and picking it runs `switch-dataset.py pin`, restricting recall to
  it instead of doing nothing; a dataset named `auto` is no longer offered (picking it ran
  `switch-dataset.py auto`). The notification after a pick is the script's `message`.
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

### Changed
- **Local mode installs cognee 1.6.6** (was 1.6.5), the first release with dataset routing.
- **The status says when recall is auto.** The status at the top of the injected context, the
  CLI status line and the IDE status bar read `cognee: auto (<dataset>) · local` while recall is
  not pinned, as Claude Code's row does, and the bare name once it is.
- **Recalled memory is marked with its dataset (SDK-1393).** Every graph item is marked
  `[dataset <name>]` instead of `[mN · origin]` (an item from a server that names no dataset,
  and every other item, keeps its origin mark); the logo-led credit line is unchanged. The
  per-session tags (`tags.json`) are gone: "Cognee found N memories" counts the marked items in
  the context, the recall hook records the turn it injected memory on (`injected_turn` in
  `credit.json`), and the answer check counts a credit only on that turn. The `memory_credit`
  event now carries `{injected, credited}`, and `memory_tags_write_failed` is now
  `memory_credit_write_failed`.

### Removed
- **The status line no longer shows the last operation's cost** (`last turn ~$0.06`). It was
  an approximate, often stale reading; the credit balance and the top-up hint stay. The
  credits marker still records `last_op`. Claude Code dropped it the same way.
- **The cross-dataset hint.** Auto-recall no longer appends the "Other Cognee datasets you can
  search" block or asks the user to pick a dataset. `COGNEE_RECALL_DATASET_HINT`,
  `COGNEE_DATASETS_CACHE_TTL`, `COGNEE_DATASETS_CACHE_RETRY` and the `readable-datasets.json`
  cache are gone. A one-off search of one dataset (`cognee-search.sh --dataset-id`,
  `list-datasets.py`) is unchanged.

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
  The skills already said to list the other datasets and ask before a one-off search of one, but
  `cognee-search.sh --dataset-id` searched any id it was given, so an agent could leave a pinned
  dataset on an id it found in a recalled memory. While recall is pinned or limited to a read set,
  the wrapper now refuses a dataset other than the active one (exit 2, a JSON `error` saying how to
  ask, no request sent) unless `--user-picked` marks it as the person's choice: one they picked
  when asked or named in their request. The skills carry the flag. Auto recall, and the active
  dataset named by hand, need no flag.
- **The status bar picker marks only the active row current.** Under shared memory the listing
  can hold two datasets with the active name (yours and another principal's copy); both showed as
  current, and picking the other one ran `switch-dataset.py pin` instead of switching to it. Only
  the row the switch script marks current is the active one now, and a dataset whose name another
  row shares is switched to by its id.

## [0.1.1]

### Security
- **`<private>…</private>` keeps text out of memory, logs and requests.** Anything you
  wrap in the tag is replaced with `[private]` before the plugin writes it to a file or
  log, sends it as a query, or stores it; the text around it is kept. Spans don't nest:
  each opener ends at the next close, and text between two spans is kept; a span may
  cross lines and carry attributes. An opener with no close is left as plain text. No setting turns this off. Cursor still sees the span in the live turn.
- **Explicit remember is sanitized like automatic capture.** `cognee-remember.sh` text,
  and its `cognee-cli` fallback, now goes through the same `<private>` stripping and
  secret patterns, whatever `COGNEE_CAPTURE` says. So does text passed to
  `cognee-cli.sh remember|add|recall|search`, the source-checkout fallback; a file path
  given there, like a `--file` upload, is still sent byte for byte.
- **Queries are sanitized**: the per-prompt recall, `cognee-search.sh` and its CLI
  fallback, and the timeline topic. A `--code-query` (here or through `cognee-cli.sh`)
  is sanitized field by field, so it stays valid JSON.
- **Fewer secrets on disk.** `recall-audit.log` sanitizes the prompt and context it
  keeps; the `sync_payload` line in `hook.log` records field names and size instead of
  the payload's first 200 characters.

### Changed
- `COGNEE_CAPTURE_REDACT=false` still turns the secret patterns off, but no longer
  affects `<private>` spans.
- The `cognee-forget` skill searches for what surrounds a secret, never the value itself.

## [0.1.0]

### Added
- The per-prompt memory block skips `Read` tool calls and arrives with the turn's
  next tool call: Cursor accepts a `Read`'s `additional_context` and then drops it.
- Credit in the answer, on by default as in Claude Code: recalled items are
  tagged `[mN]` and an answer that used one ends with a line led by the Cognee
  logo and naming the dataset ("…, based on the agent_sessions dataset."),
  without the tags or "Cognee memory" text. The answer check logs whether the
  line is there. `COGNEE_PLUGIN_CITE_MEMORY=false` turns it off, and the agent is
  then told credits are off, since memory still holds answers that had one.
  `cognee-search.sh` prints the instruction as the first line above graph hits,
  since Cursor shows a large result as a file, away from the hook's memory block.
- A save ends the answer the same way, with a receipt: `cognee-remember.sh`
  prints the instruction above a successful result ("Saved to the
  agent_sessions dataset: …"). The answer check does not count it as a credit.
- Credit lines, receipts and the instructions are cut from prompts, answers and
  tool traces before they are stored, and from recalled memory and search
  results before the agent reads them, so credits that Claude Code sessions
  store do not come back as examples to follow.
- Status bar extension for the Cursor IDE (`statusbar/`, classic windows only):
  the plugin's status line in the status bar, with a click that opens a
  dataset picker at once and lists the datasets as they load.
- First cut of the Cursor plugin: `.cursor-plugin/plugin.json`, `hooks/hooks.json`
  in Cursor's native format, and the Cognee skills, on top of the Codex plugin's
  hook runtime (Cognee 1.6.5 pin, HTTP-only hooks, local and cloud modes).
- `scripts/cursor_hook.py`, the payload adapter between Cursor's hook contract
  and the shared Cognee hook scripts: `conversation_id` → `session_id`,
  `generation_id` → `turn_id`, `workspace_roots` → `cwd`, Cursor tool names
  (`Shell`, `Task`, `MCP:<tool>`) → the names the capture policy knows, JSON
  string `tool_input` / `tool_output` decoded. The prompt/answer pair is stored
  from `afterAgentResponse` — the end-of-turn hook the Cursor IDE actually fires
  (its `stop` was never observed to launch, IDE 3.16.17 / CLI 2026.09.26) and
  the one carrying the answer `text`. `stop` is a fallback: it skips a turn
  `afterAgentResponse` already stored (marker under
  `~/.cognee-plugin/cursor/responses/`) and otherwise scrapes the answer from the
  tail of Cursor's JSONL transcript. Replies are translated to what Cursor
  documents per hook; `stop` never returns a `followup_message`, and every
  failure prints the neutral reply and exits 0.
- Hooks registered: `sessionStart`, `beforeSubmitPrompt` (recall + prompt park),
  `postToolUse`, `postToolUseFailure`, `afterAgentResponse`, `stop`, `preCompact`,
  `sessionEnd`. `beforeSubmitPrompt` replies only `{"continue": true}`, since Cursor
  documents no context field for it; the recall is held for the turn and returned
  as `additional_context` on its first `postToolUse` / `postToolUseFailure`.
  `sessionStart`'s context names the plugin root, which the skills need because
  Cursor does not export `CURSOR_PLUGIN_ROOT` to the agent's shell.
- `scripts/install-cursor-hooks.py`: writes the same hooks, with this checkout's
  absolute paths, into `~/.cursor/hooks.json` or a project's `.cursor/hooks.json`;
  idempotent, merges with existing hooks, `--uninstall`. It refuses (and leaves
  alone) a file whose shape it would otherwise corrupt, only treats a
  `run-cursor-hook` launcher running one of the plugin's scripts as its own, and
  keeps a symlinked file a symlink.
- One exit watcher per chat, keyed by Cursor's host process and the session, and
  stopped by that chat's `sessionEnd`. None is started when no Cursor process is
  found among the hook's ancestors (instead of watching the short-lived hook).
- Cursor CLI status line: `scripts/cognee_statusline_render.py` (the Claude Code
  renderer on Cursor's state: health glyph, dataset · mode, credits, recall hits and
  session activation, update nudge) behind `scripts/cognee-statusline.sh`;
  `scripts/_statusline_config.py` registers it in `~/.cursor/cli-config.json` on
  `sessionStart`, opt-in with `COGNEE_STATUSLINE=true` because it replaces the CLI's
  own footer, without touching a user's own `statusLine`. `session-context-lookup.py` writes the per-conversation recall marker
  (`recall/<conversation id>.json`) the bar reads, so several terminals each show
  their own counts. The plain-text `render_status_for_host` header stays for the IDE.
- `~/.cognee-plugin/cursor/adapter.log`: one JSON line per hook launch (Cursor event,
  inner script, conversation/turn, outcome, duration), written by the adapter itself so
  skipped and failed launches are visible too.
- Root `.cursor-plugin/marketplace.json` listing this plugin, so the repository can
  be imported as a Cursor (team) marketplace or submitted to the Cursor Marketplace,
  like `.claude-plugin/marketplace.json` for Claude Code; its version is checked by
  `scripts/check_version_consistency.py`.
- Plugin state under `~/.cognee-plugin/cursor/`; `COGNEE_CURSOR_BACKEND` pins the
  mode for this plugin only; the connection registers as type `cursor` with agent
  name `cursor-agent` and session ids `cursor_<conversation_id>`.
