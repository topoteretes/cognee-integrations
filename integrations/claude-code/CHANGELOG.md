# Changelog

All notable changes to the **cognee-memory** Claude Code plugin are documented here.

The version here must match the `version` field in both `.claude-plugin/plugin.json`
and the plugin's entry in the repository-root `.claude-plugin/marketplace.json` — Claude
Code only offers an update when that string changes. Tag releases as
`cognee-memory-vX.Y.Z` (matching the repo's per-plugin tag convention).

The format is based on [Keep a Changelog](https://keepachangelog.com/), and this
project adheres to [Semantic Versioning](https://semver.org/).

## [1.9.0]

### Added

- **Review a change's effect on the architecture** (`cognee-review.sh`, the
  `cognee-architecture` skill). The server runs enola's `check` on the repository the
  checkout was indexed from, against a base ref (default: the remote default branch),
  and the script prints the status, new findings by explainer, edges added and removed
  by kind, what was reached outside the expected scope, and a prominent line when the
  change touches its own rule files. `--stored` prints the stored verdict and says when
  the graph was reloaded since.
- **A stored regression at the next prompt.** After a review, the next prompt in that
  repository reads the stored verdict and shows a short block once per verdict when it
  reports a regression or changed rule files. A repository with no pending review costs
  no request.
- **Rule proposals** (`cognee-rules.sh`, the new `cognee-rules` skill). The server mines
  candidate rules, returns them ranked (the `rule_proposals` code operation, which takes
  the rejected ids and the stored lessons) and lints each one as a draft; candidates are
  shown with their
  support, exceptions and lint result, those matching stored `constraint` or
  `convention` lessons first. `accept` writes `enola/constraints/<name>.yaml` in the
  working tree and commits nothing; `reject` keeps a candidate from being proposed again.
- **Learning from a request right away** (`COGNEE_LEARNING_JUDGE`, off by default). After
  each request a detached process asks the server's learning-value judge
  (`POST /api/v1/improve/learning-judge`, a server with `learning_judge_v1`) whether the
  session's new turns are worth a lesson. `observe` logs the decision; `on` also runs
  `improve` for the session when it says `learn`, so the lessons are there at a later
  prompt of the same session. The request names the session and the dataset and sends no
  text. A judge-triggered improve is not held by `COGNEE_IMPROVE_COOLDOWN`; it is held
  by a gap of `COGNEE_LEARNING_JUDGE_IMPROVE_GAP` seconds (default 600) since the last
  one, and a `learn` inside the gap is logged and counted. The session-end improve is
  unchanged. Local mode only. Off by default because the judge's probability is the
  model's own estimate and has not been validated on real sessions.
- **Symbol stamps in coding memory.** A request's context names the symbols its edits
  changed, with their body hashes, and a lesson that carries stamps is tagged by the
  stamped symbols that changed or are gone instead of by its files. Needs a server with
  the `locate` code operation and a repository indexed by path; otherwise nothing changes.
- **Coding memory reads while the agent works.** SessionStart lists up to five of the
  project's lessons (from the lesson cache, for the model and in the session-start
  message). Every prompt that gets no lessons block is recalled for as outside coding mode
  and gets a `Lessons for this prompt` list of at most five lessons relevant to it; a
  lesson already printed in full in the session is one `(shown earlier)` line. File context
  on `Read` is on again. Still off in coding mode: the trace per tool call (the
  end-of-request capture sends every call), the `improve` every 150 entries, the
  pre-compact anchor and the session-start steer and recap.
- **Where to look, in a review.** After the verdict, `cognee-review.sh` lists at most five
  symbols the change touched, with file, line and reason: how much depends on each,
  earlier fix commits that changed it (`touched`), a new finding, or that the change
  removed it; then resolved findings, removed symbols and, with `--target`, what was
  reached outside it. The places are one `review` code search with the change's diff
  (the server counts dependents over the stored graph and lists every place; the report
  shows five and counts the rest), and the fix history one `touched` analysis, within 60
  seconds; one that fails costs its part and a line saying so. `--json` carries the
  pieces under `where_to_look`; `--no-where` skips them. A symbol whose name others share
  is said to have a count that may be incomplete. The report ends with the reviewers enola suggests (`check --reviewers`),
  when it suggests any.
- **Automatic review** (coding mode, `COGNEE_AUTO_REVIEW`, on by default). After a Bash
  call that ran `git commit`, `git push` or `gh pr create` in a repository indexed by
  path, a detached review runs when the change holds code files, a base exists and this
  HEAD was not reviewed yet. Its "Where to look" lines are shown once at the next prompt,
  also when the status is clean. The gate is local and deterministic; anything else is one
  line in `hook.log`. The review fails when the change breaks a rule the repository
  declares (`--fail-on constraints,layers,intent`), and the next prompt then opens with
  `!! Cognee code review FAILED:` and names the rule; `COGNEE_AUTO_REVIEW_FAIL_ON` changes
  the list, and `none` makes the review report only.
- **Findings about the file, on Read and before an edit.** The code-analysis findings
  of the last index (a query in a loop, a function nothing references, a cycle the
  file's package takes part in) are printed with the file's symbol map on `Read` and
  before an `Edit`, `Write` or `MultiEdit`, where those about the code the edit replaces
  come first. One line per finding, with its explainer, symbol, line and, below 1, its
  confidence. One `insights` request per file and session, inside the hooks' existing
  budgets; an edit of a file that was read asks nothing. `COGNEE_FILE_FINDINGS` lists the
  explainers (default: the ones about code in the file) or turns the section off. Needs
  a server whose `insights` code operation takes `file`; an older server shows no
  findings. The hook before an edit now also speaks in a repository without rule files.
- **Test plan for a change** (`cognee-test-plan.sh`, the new `cognee-test-plan` skill).
  For the working tree against its merge-base with a base ref, the script prints the
  changed symbols, the test files that reference each (nearest first), the changed
  symbols no test references, the endpoints and flows through the change, and what to
  run first. No LLM and no enola run: the working tree is re-indexed when it changed and
  the server computes the plan in one `test_plan` code search with the diff. What the
  graph cannot say is listed, never shown as "no test".
- **Impact by area and blind spots, in a review and a test plan.** A place's and a changed
  symbol's dependents are grouped by area, a repository's first directory (`9 symbol(s)
  depend on it (2 directly) across 3 area(s): app 7, (root) 1, tests 1`), and a `Blind
  spots` section says what the code graph did not see of the repository: the files enola
  did not parse and why, the relations that could not be resolved, and each changed file
  that has no symbols because it was not parsed. Both are the server's; an older server
  prints the report as before.
- **A report with diagrams** (`cognee-review.sh --report [<path>.md]`,
  `cognee-test-plan.sh --report [<path>.md]`). The review or the plan is also written as
  a Markdown file with the diagrams the server draws as Mermaid: the change (changed
  symbols by test coverage, what depends on them, the test files, the endpoints) and, for
  a review, the declared components and rules with the violated ones in red. The server
  bounds the pictures and the report says what the bound left out. The default file is in
  `~/.cognee-plugin/claude-code/code-review/reports/`, one per repository and head
  commit, never in the working tree. Nothing is posted: the file ends with the `gh pr
  comment <n> --body-file <path>` command. The automatic review writes the same file and
  its notice names the path in one line, with one line on blind spots. A server older
  than the diagrams gets the report without them and one line saying so.
- **Import the project's memory files** (`cognee-import-memory.sh`, the new
  `cognee-import-memory` skill). The repository's hand-written agent memory (`CLAUDE.md`,
  `CLAUDE.local.md`, `AGENTS.md`, `GEMINI.md`, `.cursorrules`, `.cursor/rules/*.mdc`,
  `.github/copilot-instructions.md`, `MEMORY.md` and the notes under `memory/`,
  `docs/memory/` and `.claude/memory/`) is sent to the server, which stores each statement
  as a coding lesson of the project, stamped onto the code it names. The report lists per
  file what was found, stored, replaced, removed and dropped, each new lesson with how it
  was anchored (`explicit_symbol`, `searched`, ...), and under **Possibly out of date**
  every reference the code graph does not hold. Files git ignores, sensitive paths and
  symlinks out of the repository are never sent; the text is redacted first.
  `--include-user-memory` adds your own Claude Code auto-memory of the project,
  `--dry-run` sends nothing, `--no-llm` asks for no model call. Without a path index the
  lessons are stored unstamped and the report says how to get stamps. The lessons go to the
  repository's own dataset and project scope: a session lends its own only when it works
  in that repository. Needs a server with
  `POST /api/v1/datasets/memory-files`; an older one gets one line saying so.
- **Automatic import of memory files** (coding mode, `COGNEE_MEMORY_FILES`, on by default).
  SessionStart starts the import in the background when the repository's memory files
  changed since the last successful import; nothing is printed into the session and one
  `memory_files.*` line goes to `hook.log`. `COGNEE_MEMORY_FILES=off` or
  `COGNEE_CAPTURE=false` turns it off.
- **`cognee-plugin trace [--follow] [--session <id>]`** prints a session's hook events
  and the server's pipeline runs for it in time order, with one line per improve stage
  when the server reports them.

### Changed

- **A project's lessons and open items come from one request.** On a server that lists
  `coding_memory_v1` in `/health`, SessionStart, each prompt and the background warm read
  the project's lessons (with their text) and open worklist from
  `POST /api/v1/datasets/coding-memory` instead of paging through the dataset listing and
  downloading each lesson. The last answer is kept per server, dataset and project under
  `coding/read/` with its `revision`; a later request sends it and an unchanged project
  downloads nothing. A file read makes no request once the session has read the lessons.
  Per-lesson text is no longer cached for such a server: `coding/lessons/` is not read or
  written, and files already there are left in place (safe to delete). A lesson stored
  without a project is no longer shown in every project. A server without the capability
  is read through the dataset listing as before. A failed read shows nothing and logs one
  `coding_read_failed` line.
- A server that lists `coding_distillation_v1` in its `/health` capabilities is known to run
  coding distillation, so a coding session joining a server it did not start is no longer
  told to shut it down.

- **Coding memory is on by default.** `COGNEE_CODING_MEMORY` unset now means on; set it to
  `false` to keep per-call capture. A server the plugin did not start
  must run with `DISTILLATION_MODE=coding`, and session start says so when it cannot tell.

- **The plugin's own local server is started with `ACCEPT_LOCAL_FILE_PATH=true`** unless
  you set the variable. cognee 1.6.10 and later refuse a local repository path named
  over the API without it. A server the plugin did not start is not affected.
- **Change detection ignores `.enola-<dataset id>/`** as it ignores `.enola/`. cognee
  writes its cluster snapshot there for a repository that shares its dataset, which
  re-indexed that repository after every turn.
- In coding mode, a request that edited files in a repository indexed by path re-indexes
  it at the end of the request (the symbol stamps read the edited code). Coding mode ran
  no code-graph indexing before.

### Requirements

- Reviews and rule proposals need a local Cognee server with `POST /api/v1/code/analyze`
  (cognee 1.6.11 or later) and a repository indexed by path. An older server, Cognee
  Cloud and a repository indexed from a git URL get one line saying so.
- "Where to look", the rule proposals and the test plan need a server with the `review`
  (with a change), `rule_proposals` and `test_plan` code operations. A server without
  them gets one line saying it needs a newer Cognee server; nothing is composed on the
  client in their place. Rule proposals need the repository in a code dataset of its own.

### Fixed

- **A session's queued entries are delivered after it ends, and its improve follows
  them.** While the server was slow, a session's end made two drain passes, each
  stopping at the first write that timed out, submitted the improve with entries still
  queued, and after three such attempts left the queue where it was, with no line saying
  so; only the same session, resumed, ever drained it. Now a pass that delivered
  something is followed by the next one, so a slow server is waited out in the detached
  final sync and the improve is submitted after the last queued entry. A wait for another
  session's drain is no longer counted as a failed pass, and a long drain keeps its lock.
  SessionStart starts one background worker that delivers the queues of ended sessions
  of the same server, oldest first and one session at a time, and then submits the
  improve each is owed (none for a queue it could not move). A worker that gives up logs
  `delivery_gave_up` with the session, the count left and the reason. A healthy server
  sees the same requests as before.

## [1.8.11]

**This release takes back versions 1.8.2 to 1.8.10.** The plugin is the code on `dev`
again: 1.8.0 with the registration fixes released as 1.8.1 (SDK-1513, #594) and the
recall receipts below. It ships under a new version number so that installed clients
are offered it. The shared capture policy in the Codex, Cursor and Antigravity plugins
goes back with it.

### Restored

- **Credentials and connection settings come from the shell and `~/.cognee/.env`**,
  as in 1.8.1: `COGNEE_BASE_URL`, `COGNEE_API_KEY`, `COGNEE_PRINCIPAL_API_KEY`,
  `COGNEE_USER_EMAIL`, `COGNEE_USER_PASSWORD`, `LLM_API_KEY` and `EMBEDDING_API_KEY`.
  A value exported in the shell wins over the file.
- **Everything 1.8.2 to 1.8.10 changed or removed:** the hooks module as it was in
  1.8.1 (it can run the doctor and save a pasted value), its `search` and `remember`
  tools, `cognee-forget.sh env`, the `cognee-report` Notion export, `--server` check and
  outcome-trial harness, and the variable names `COGNEE_SESSION_KEY` and
  `COGNEE_LLM_KEY_CHECK`.

### Added

- **A recall receipt for every prompt** (SDK-1098). Each prompt that reaches recall
  appends one receipt to `sessions/<host id>/recall-receipts.jsonl`, with the status of
  each scope (ok, timeout, error, or skipped) and which entries were injected, already
  in context, over budget or unavailable. `cognee-evidence explain` prints the newest
  receipt, and `cognee-report` prints a `receipts:` line per session.
  `injection-receipt.json` is no longer written.

### Removed

- What 1.8.2 to 1.8.10 added: the server URL, API key, LLM and embedding key and login
  plugin options, the relay for the skills' scripts, `scripts/_version.py`,
  `scripts/_authed_request.py`, `scripts/_env_names.py`, `capture_deny_paths.txt`, and
  the `cognee-search.sh --category` and `cognee-forget.sh forget-*` commands.

### Upgrade note

- **If you set up on 1.8.2 or later,** you entered the Cloud URL and the keys as plugin
  options. This version does not read them. Put them back in `~/.cognee/.env`
  (`COGNEE_BASE_URL=…`, `COGNEE_API_KEY=…`, `LLM_API_KEY=…`), then start a new session.

The entries for 1.8.2 to 1.8.10 below are kept as a record of what those versions did.

## [1.8.10]

### Changed

- **Back to 1.8.7.** This release restores the 1.8.7 code: it reverts the
  options holder from 1.8.8 (#623) and the removal of the hooks module from 1.8.9
  (#624). Keys are read from the plugin's options again, and the hooks module
  (`hooks/register.ts`), with its status row and picker, is back.

### Upgrade note

- Start a new session after updating.

## [1.8.7]

### Changed

- **Keys are plugin options.** The Cognee API key, the LLM API key and the
  embedding API key are options of the plugin (`/plugin`, Cognee Memory,
  Configure options), kept in Claude Code's secure store. The plugin reads a key
  nowhere else. `COGNEE_API_KEY`, `COGNEE_PRINCIPAL_API_KEY`, `LLM_API_KEY` and
  `EMBEDDING_API_KEY` in the shell or in `~/.cognee/.env` are ignored, and
  session start says so until the option is set. Everything that is not a key
  (provider, model, dataset, tuning) still comes from `~/.cognee/.env`.
- **The login is a pair of options.** A server without an API key is logged in
  to with the login email and login password options. `COGNEE_USER_EMAIL`,
  `COGNEE_USER_PASSWORD` and a `DEFAULT_USER_*` export are no longer read.
- **No key in a variable or on disk.** Plugin processes no longer hand each other
  the key in an environment variable, and the option is never written to
  `api_key.json`. Only the key minted on the plugin's own local server is
  cached, as before. The LLM and embedding keys exist in the environment of the
  local server the plugin starts, and nowhere else.

### Added

- **Server URL option.** The Cognee server URL is set in the options, next to the
  Cognee API key, so Cloud is configured in one place. The option wins: a
  `COGNEE_BASE_URL` in the shell or in `~/.cognee/.env` is used only when it is
  empty, and the Cognee API key option is sent only to the URL that results. (An
  export used to beat the option, which sent the key to a leftover server.)
- **Relay for the skills' scripts.** Claude Code hands options to hooks only, so
  a script a skill runs has no key. A hook starts a relay (`scripts/_relay.py`)
  that runs the script as its own child and returns the output. It accepts only
  the plugin's own scripts, on a Unix socket only the user can reach, or on a
  loopback port with a one-time code where Unix sockets do not exist.

- **Settings from `~/.cognee/.env`, each by its own name.** The file is no
  longer copied into the plugin's environment as a whole. Each setting the
  scripts read is handled by its own name, from a generated list
  (`scripts/_env_names.py`). Anything else in the file (database, vector store
  and other cognee settings) is handed to the local server and the installer
  when the plugin starts them, and never enters the plugin's own environment.
  A proxy or certificate setting for the hooks' own requests must now be
  exported in the shell.
- **The shell scripts hold no key.** `cognee-forget.sh` and
  `cognee-index-repo.sh` no longer keep the key in a shell variable or pass it
  on a command line: `scripts/_authed_request.py` sends each request.
- **The key goes to the configured server only.** A script the relay runs sends
  the Cognee API key option only to the server the relay resolved from the
  options. A shell that points the script at another address gets no key and is
  told why, and a shell's `COGNEE_ENV_FILE` is no longer passed to it.
- **The broad forgets take exactly their arguments and a typed confirmation.**
  `cognee-forget.sh forget-dataset <dataset_id> --confirm-delete-dataset` and
  `forget-memory <dataset_id> --confirm-clear-memory`; every other command refuses
  a missing or extra argument, so a mistyped single-document delete can never
  remove a dataset.
- **The redaction deny-list is a data file** (`scripts/capture_deny_paths.txt`).
  If it cannot be read, every path is refused.
- **Local models are a choice.** With no LLM set up for the local server (no LLM key
  option, no observer, no provider that needs no key, no key in the server's own
  `.env`), the plugin no longer starts it: Cognee would fall back on its own to
  GLiNER and fastembed, downloading torch on the first memory build and changing the
  embedder of existing datasets. Session start says how to choose, the status row
  shows `no_llm_chosen`, and captures are kept until a server runs. The new **local
  models** option turns that fallback on deliberately. A server the plugin starts
  without that option gets `GLINER_AUTO_INSTALL=false`.
- **Anthropic and Mistral get their SDK.** `LLM_PROVIDER=anthropic` or `mistral`
  installs Cognee with the matching extra, and a venv without the SDK is reinstalled;
  before, every memory build failed with `ModuleNotFoundError`.

### Upgrade note

- Enter your keys once in the plugin's options. Until then Cognee Cloud is not
  connected. If your LLM key was in the shell or `~/.cognee/.env`, local memory
  pauses until you enter it in the options: the local server is not started, and
  captures are kept until it is. The other choices use a different embedder, so they
  need a new dataset: the local models option (no LLM key), or the Claude observer
  with `COGNEE_LLM_OBSERVER=true`.

## [1.8.6]

Changes for the plugin directory's validator, on top of the restored 1.8.5 (SDK-1411).
The hooks module changes as described below, and `cognee-forget.sh env` is gone.

### Changed

- **The hooks module only draws.** `hooks/register.ts` starts no program, opens
  no connection and writes no file. It reads the row's data, the dataset list
  and the activity marker from files the hooks keep, and holds two values in its
  own store.
- **A dataset pick applies with the next message.** The picker and
  `/cognee-dataset` save the pick; the prompt hook carries it out before it
  recalls, and a toast reports the outcome. If a pick is not confirmed after two
  messages the module says so and points at the `cognee-switch-datasets` skill.
- **The fix dialog only explains.** Its **run doctor** button and its field for
  saving a value are gone. Ask Claude to run `scripts/cognee-doctor.sh` instead.

### Removed

- **The module's `search` and `remember` tools** and the `tools` option. The
  `cognee-search` and `cognee-remember` skills are the path for both.

### Changed

- **Five small changes for the plugin directory's validator** (SDK-1411). None changes
  behaviour. The status line and the update check take the version from
  `scripts/_version.py`, so no script opens the manifest, which names the listing icon.
  The settings loader calls a setting's name `name`, not `key`. The status line reads
  each URL setting by its own name. A changelog entry and three README passages
  describe a header, a request and the default login in words, and the README's example
  key value is `YOUR_API_KEY`. The settings template names the Cloud URL without an
  example host.

- **Skills no longer put the key into a shell command** (SDK-1411). The forget and
  search skills and the `cognee-recall` agent told Claude to print the key with
  `cognee-forget.sh env` and send its own request. The helpers do it now:
  `cognee-search.sh --category <user_context|project_docs|agent_actions>` filters a
  graph search, and `cognee-forget.sh forget-memory <dataset_id> --confirm-clear-memory`,
  `forget-dataset <dataset_id> --confirm-delete-dataset` and `forget-everything --confirm-delete-all` cover the
  broader deletions. `cognee-forget.sh env` is removed, so no command prints the key.

- **Two variables renamed** (SDK-1411). `COGNEE_SESSION_KEY`, which the plugin sets and
  reads itself to name a process's session, is now `COGNEE_SESSION_REF`.
  `COGNEE_LLM_KEY_CHECK`, the setting that turns the local LLM check off, is now
  `COGNEE_LLM_CHECK`; the old name is no longer read. Neither was a credential, but the
  directory's validator treats any name with KEY in it as one.
- **Every setting is read by its own name** (SDK-1411). Helpers such as `_float_env`
  took a variable's name and read it, and a few loops read a list of names, so a check
  of the files could not see which variables the plugin reads. Callers now read each
  setting themselves and pass the value. The settings-file loader is the one exception:
  it copies whatever names `~/.cognee/.env` holds. No behaviour change.

- **The hooks module reads no settings and inspects no file** (SDK-1411). It asked Claude
  Code for its theme, read `COGNEE_STATUSLINE_THEME`, and checked a file's size before
  the remember tool stored it. The status line renderer now says which purple to use
  (`light` in its `--json` answer), and `cognee_remember.py --file-size` reports the
  size. The purple may correct itself a moment after a session starts on a light theme.
- **The hooks module reads no file** (SDK-1411). It read the session's activity marker
  once a second while something ran, and the logo once per session. The status line
  renderer prints the marker now (`--phase`), about 23 ms per run, and the logo is held
  in the module as text. The directory holds a module that can both read local files
  and start programs.
- **The hooks module writes no file** (SDK-1411). It wrote `band/<session>.json` so the
  settings status line would not draw the row a second time. The status line renderer
  keeps that marker now: the module passes `band` on the `--json` call it already
  makes. Turning the `band` option off removes the marker, so the status line comes
  back at once instead of staying hidden until the marker was swept.

### Removed

- **From `cognee-report`: the Notion export and the `--server` check** (SDK-1411). The
  report script read a Notion token and the Cognee key from the environment and called
  `api.notion.com` and the Cognee server. Neither was part of the skill's instructions.
  The report itself, built from local telemetry, is unchanged.
- **From `cognee-report`: the outcome-trial harness** (SDK-1411): the `outcomes`
  command, its three scripts, `OUTCOMES.md` and the sample suite. It benchmarks task
  outcomes with and without memory, needs a model key and an evaluation server's key,
  and is a developer tool. It lives in the repository now, under
  `integrations/tests/claude_outcome_eval/`.

## [1.8.5]

**This release takes back versions 1.8.2, 1.8.3 and 1.8.4.** The plugin is 1.8.1 again,
under a new version number so that installed clients are offered it.

Those three versions removed features to clear the plugin directory's holds. The
directory's validator now shows which files it flags, and the reports say the removals
did not clear the holds: 1.8.4 is held for the same three reasons as the published
1.6.6. The features come back here, and the findings will be fixed one by one on top of
this version, each checked with the validator (SDK-1411).

**If you set up on 1.8.2 to 1.8.4,** you entered the Cloud URL and the keys as plugin
options. 1.8.5 alone did not read them. 1.8.5 was not released on its own: 1.8.7, the
version that ships, reads the server URL, the Cognee API key, the LLM API key and the
embedding API key from the same options again, and ignores keys in `~/.cognee/.env`
(see 1.8.7).

### Restored

- **The Claude observer** (removed in 1.8.4): local mode without an LLM API key builds
  memory again.
- **Everything 1.8.2 removed:** the hooks module (`hooks/register.ts`) and what it
  draws, Cognee's install at session start, plugin identity and the `cognee-keys` skill,
  the status line install, the update check, the credit balance, the local LLM key
  check, Ollama and custom LLM endpoints, the `cognee-cli` fallback, and the
  `cognee-report` server check and Notion export.
- **Credentials and connection settings** are read from the shell and `~/.cognee/.env`
  again, as in 1.8.1. (Replaced in 1.8.7: keys and the server URL are plugin options.)
- **`cognee-forget.sh env`** (removed in 1.8.3).

### Removed

- What 1.8.2 to 1.8.4 added: the credential and connection plugin options,
  `cognee-search.sh --category`, `cognee-forget.sh forget-memory`, `forget-dataset` and
  `forget-everything`, and `COGNEE_PLUGIN_DISABLED`.

The entries for 1.8.2 to 1.8.4 below are kept as a record of what those versions did.

## [1.8.4]

**Breaking for local mode without an LLM API key.** Until 1.8.3 such an install built
memory on your Claude subscription. From 1.8.4 it builds nothing new until you set a
key: `/plugin`, cognee-memory, Configure options, LLM API key, then start a new session.
Memory already in the graph is still recalled and sessions are still captured. Cloud
mode is unaffected.

1.8.3 was held by the plugin directory with the same two findings as 1.8.2 (*Uses a
credential from the user's machine*, *Update adds credential forward*): "no new
findings, none fixed". Two releases that removed code patterns cleared nothing, so this
one removes a behaviour: the Claude observer, which ran the local server's LLM calls
under the user's stored Claude login (SDK-1411).

### Removed

- **The Claude observer.** Local mode with no LLM API key no longer runs the server's
  LLM calls as `claude -p` behind a loopback shim. The plugin starts no `claude`
  process, runs no shim and keeps no shim token; `_observer.py` and
  `claude-observer.py` are gone, and `COGNEE_LLM_OBSERVER` and the `COGNEE_OBSERVER_*`
  settings are ignored. **Local mode now needs the LLM API key option to build memory
  into the graph.** Without it, memory already in the graph is still recalled and new
  sessions are still captured, but nothing new is built into the graph. Cloud mode is
  unaffected.

### Changed

- **A local session without an LLM says so.** Session start names the missing LLM API
  key option every time, doctor's LLM row reads `None — no LLM API key option set`,
  and the status line shows `✕ (incorrect_llm_api_key)` for as long as the session
  runs. The idle watcher no longer probes anything: it reads what session start
  recorded about the LLM options and renews the mark every five minutes. The LLM
  provider option without a key gets the same notices (only `bedrock` and `llama_cpp`
  need no key). A local server the plugin did not start (a managed endpoint, or your
  own Cognee on the port) has its own LLM settings and gets none of them.
- **Nothing is installed in the observer's place.** Without a usable LLM, cognee would
  switch to its local extractor and download gliner2 and torch on the first build. The
  plugin starts the server with `GLINER_AUTO_INSTALL=false` in that case, so the build
  is refused instead.
- **An install that ran on the observer keeps its embedder.** The observer paired its
  LLM with cognee's local embedder (fastembed, `BAAI/bge-small-en-v1.5`, 384
  dimensions), and a dataset can only be searched with the embedder that built it. So
  when the newest local session on record ran on the observer (on any version from
  1.6.0 to 1.8.3), the first session start of 1.8.4 records that in
  `~/.cognee-plugin/claude-code/embedder.json` and keeps fastembed from then on, also
  after an LLM key is added, unless an embedding option (provider, model, dimensions or
  key) is set: the kept embedder is applied as a whole or not at all. Doctor shows the
  kept embedder.
- **Upgrading mid-flight.** A local server that 1.8.3 started on the observer keeps
  that LLM, and the shim that version started, until it restarts; session start says
  so. This version does not touch `~/.cognee-plugin/observer/`: once no such server is
  running, the folder can be deleted.
- **Option descriptions.** The LLM API key and LLM provider options no longer offer
  the Claude subscription as the alternative to a key.

## [1.8.3]

1.8.2 was still held by the plugin directory with the same findings as 1.8.1 (*Uses a
credential from the user's machine*, *Update adds credential forward*). This release
removes what a check of the plugin's files can still read as "a credential taken from
the environment and sent to a server" (SDK-1411). The options and modes are unchanged.
The broader deletions of the forget skill are now helper commands, and the helper's
`env` command is gone.

### Changed

- **No key is copied into an environment variable.** 1.8.2 took every key from the
  plugin options but then copied each one into `COGNEE_API_KEY`, `LLM_API_KEY` or
  `EMBEDDING_API_KEY` and read it back from there in a dozen scripts, which looks the
  same as reading the shell. The Cloud key is now read from its option
  (`CLAUDE_PLUGIN_OPTION_COGNEE_API_KEY`) where a request needs it; the resolvers return
  it and no longer write it, or the local server's owner key, into the environment. No
  key is handed to a detached watcher or sync process: each reads the option it
  inherits, or looks the local owner key up itself. `COGNEE_API_KEY` and
  `COGNEE_PRINCIPAL_API_KEY` from the shell are removed from every plugin process.
- **The LLM and embedding keys reach only the server the plugin starts.** They are read
  from their options when the server's environment is built and are no longer placed in
  the plugin's own processes. The Claude observer's shim token is handled the same way:
  it is read from its file when the server's environment is built, keeps priority
  there, and is no longer written to `LLM_API_KEY` in the plugin's processes.
  The observer decides "an LLM key is configured" from the option, not from a variable.
  `LLM_API_KEY` and `EMBEDDING_API_KEY` are removed from every plugin process, whatever
  put them there.
- **The forget and index helpers send their requests from Python.** `cognee-forget.sh`
  built each request with `curl` and passed the key on command lines; it now runs
  `cognee_forget.py`, which resolves the server and authorizes the request in one
  process. `cognee-index-repo.sh` no longer passes a key to `_code_graph.py`, which
  resolves it itself. No shell script holds a key, and `curl` is no longer needed. The
  commands, their arguments and their output (the response, then an `HTTP <status>`
  line) are unchanged.
- **Skill and agent texts no longer resolve a key into the shell.** The `cognee-search`
  and `cognee-forget` skills and the `cognee-recall` agent had the model take the key
  from the forget helper into its shell and send it in a hand-written request, for a
  category search, a ground-truth check and the broader deletions. The helper's `env` command, which
  printed the key as shell exports, is removed. No shipped text, the release history
  included, evaluates helper output, sends a hand-written request with a key, or expands
  a key variable.

### Added

- **`cognee-search.sh --category <user_context|project_docs|agent_actions>`** filters a
  graph search to one category (the server's `node_name` filter), replacing the
  hand-written `curl`.
- **`cognee-forget.sh forget-memory <dataset_id>` and `forget-dataset <dataset_id>`**
  clear a dataset's graph and vectors, or delete the whole dataset. Each takes exactly
  one validated dataset id and keeps the key inside the helper; anything after the id
  is refused, so a single-document delete typed under the wrong command cannot delete
  a dataset.
- **`cognee-forget.sh forget-everything --confirm-delete-all`** deletes all of a user's
  data. It names no dataset, so it runs only with that one literal argument. The skill
  asks the user before any of the three.

### Removed

- **`cognee-forget.sh env`**, which printed the server URL and the key as shell exports.

## [1.8.2]

A conservative release to meet Anthropic's plugin directory policy (SDK-1411). Since
1.7.0 every version has been held by that policy, and since Nov 4 the listed 1.6.6 no
longer meets its credential rule. The plugin now reads no credential from the
machine, stores none, writes nothing into Claude Code's settings, installs nothing
and sends nothing anywhere but the Cognee server. **Existing users: enter your Cloud URL
and key, or your local LLM settings, once in the plugin's options; in local mode,
install Cognee with the command session start prints.**

### Changed

- **Credentials and connection settings are plugin options.** Claude Code asks for the
  Cognee Cloud URL and API key, and the local server's LLM and embedding settings, when
  the plugin is enabled (`userConfig`: `cognee_base_url`, `cognee_api_key`,
  `llm_api_key`, `llm_provider`, `llm_model`, `embedding_provider`, `embedding_model`,
  `embedding_dimensions`, `embedding_api_key`), and keeps the keys in its secure
  credential store. The plugin reads them only from those options: `COGNEE_BASE_URL`,
  `COGNEE_API_KEY`, `COGNEE_PRINCIPAL_API_KEY`, `COGNEE_USER_*`, `LLM_*` and
  `EMBEDDING_*` in the shell or in `~/.cognee/.env` are ignored. The status line and
  Bash-run skills, which get no options, read the URL option where Claude Code saves it
  (`pluginConfigs` in `~/.claude/settings.json`).
- **`~/.cognee/.env` holds only tuning settings.** The plugin loads only an allowlist of
  its own non-secret `COGNEE_*` settings from the file, and keeps a value only for a
  name on that allowlist: every other line's value is dropped as it is parsed, whatever
  its name. `doctor.py` lists credential and connection names as "ignored (set in the
  plugin options)" and the rest as "ignored (not a plugin setting)".
  `COGNEE_LOCAL_API_URL` is honoured only for a loopback address: `localhost`, `::1`
  or an address in `127.0.0.0/8` (a name that merely starts with `127.` is remote, and
  `0.0.0.0` does not count). The plugin no longer
  writes a commented template into the file. Session start says once when the file
  still holds Cloud or LLM settings that the options lack, and on every start when the
  Cloud URL option is set without its key, or the key without a URL (Cognee then runs
  locally).
- **The local server starts with an allowlisted environment.** Only path, home,
  locale, temp, proxy, TLS and platform variables, the plugin's own settings and the
  option-derived LLM and embedding values reach it: no provider key, database password
  or token from the shell. It gets `COGNEE_ENV_FILE` pointing at an empty plugin-owned
  file (`~/.cognee-plugin/claude-code/server.env`), so cognee never picks up another
  `.env`, and `HASH_API_KEY=false`. Database, AWS, Azure and similar credentials are not
  plugin options: run your own Cognee server for those backends and connect to it with
  the URL and API key options. The login is always the local default user
  (`COGNEE_USER_EMAIL`/`COGNEE_USER_PASSWORD` no longer apply). The server always keeps
  its stores under `~/.cognee`: `DATA_ROOT_DIRECTORY`, `SYSTEM_ROOT_DIRECTORY` and
  database provider settings in the shell or in `~/.cognee/.env` are ignored, and
  session start says so once when it finds any (data stored elsewhere is untouched but
  not used). Cognee's `TELEMETRY_DISABLED` opt-out is passed through. The driver
  extras checked for are `fastembed` (embedding provider) and, for the LLM provider
  option, `anthropic` and `mistral`, whose SDKs the base cognee install lacks: a venv
  without them is refused and the printed command includes the extra.
- **Ollama and custom LLM endpoints are not supported in this version.** There is no
  endpoint option and `LLM_ENDPOINT` is ignored, so a local Ollama, Azure or other
  OpenAI-compatible endpoint cannot be configured. This is the most restrictive version
  on purpose; they will be added back shortly if the plugin directory accepts it.
- **Requests to this machine never go through a proxy.** The local Cognee server and
  the observer shim are reached directly even with `HTTP_PROXY` set, including the
  code-graph indexing requests and the `cognee-forget.sh` commands (whose `env`
  output also exempts this machine in `NO_PROXY`); a remote server uses the proxy as
  before. The local server gets `127.0.0.1`, `localhost` and `::1` added to `NO_PROXY`
  when a proxy setting is passed to it, so its calls to the observer shim stay on this
  machine. The observer's health check sends no token.
- **No request to the local server without its key.** When the local owner key is not
  available yet (the server is busy, or still starting), the request is not sent, and
  the prompt hook no longer reports that as a rejected key.
- **`COGNEE_PLUGIN_DISABLED=true`** (shell or `~/.cognee/.env`) turns the whole plugin
  off. The skill-routing eval scaffold uses it instead of pointing the plugin at an
  unreachable server, which the env file can no longer do.
- **The Cloud key never goes to a local server.** A server on this machine always gets
  its own owner key, and the key is not even put in the environment of a process that
  talks to one. The one exception is a terminal pinned with `COGNEE_BACKEND=cloud`
  whose Cloud URL option is itself a loopback address (a self-hosted server used as
  Cloud); the pin with no URL option sends the key nowhere. Every process picks the
  same owner key: the first listed one that is a real key, skipping a masked one and a
  stored hash, so a key minted at session start is the one the other hooks use. A
  local server that hides its keys (`HASH_API_KEY=true`) is refused with a message
  instead of getting a new key every session.
- **No key is stored on disk.** `~/.cognee-plugin/api_key.json` and
  `~/.cognee-plugin/claude-code/agent_key.json` are no longer read or written. In local
  mode the plugin looks up its own server's owner key by logging in as the server's
  default user. A found key is kept for the process; a failed lookup is retried after
  5 seconds. The prompt-time recall and `Read` file-context hooks give up after 1.5
  seconds; the lookup time is logged as `local_owner_key_lookup_ms`.
- **Plugin identity is off.** Every request runs as the user's own key: no per-machine
  agent key is minted, so there is no shared agent memory role and no agent key limit.
  `COGNEE_PLUGIN_IDENTITY` is ignored. Registration still says `type: claude_code`.
  The `shared_memory.json` an earlier version left is no longer read: writes go to the
  user's own dataset by name, not to the canonical dataset UUID it recorded (which after
  a storage change no longer exists, so every write was refused with HTTP 403).
- **Local mode needs a Cognee you install.** Session start no longer installs Cognee
  (no uv, no pip, no interpreter fallback). It uses `~/.cognee-plugin/venv` when that
  holds cognee 1.6.6 or newer with the driver extras your providers need; otherwise it
  prints the exact install command and local mode stays off.
- **The status line is no longer installed.** Session start does not write a
  `statusLine` entry into `~/.claude/settings.json`, and nothing removes or updates one.
  An entry an earlier version wrote keeps working until a plugin update moves its
  script path; `doctor.py` shows the connection state instead.
- **Claude auto-memory is advised about, not changed.** In Cloud mode session start says
  once that Claude Code's auto-memory is on alongside Cognee and how to turn it off; it
  no longer sets `autoMemoryEnabled`. If an earlier version turned it off, it says so
  once. `COGNEE_DISABLE_AUTO_MEMORY` no longer applies.
- **The Claude observer passes no credential.** The `claude -p` child it runs gets only
  an allowlisted environment (path, home, config dir, locale, proxy and certificate
  settings). A login that lives only in the Claude CLI's long-lived login variable
  can no longer run the observer; set the LLM API key option instead. The observer no
  longer opens the local server's `.env` to decide whether to start. When the observer
  cannot answer, the status line and doctor say it can use only Claude Code's stored
  login (not Bedrock, Vertex, a gateway or a long-lived CLI login).
- **Doctor reports what session start decided.** Run from a shell it has no plugin
  options, so it shows the key source, LLM provider and model, and observer state from
  the newest launch record ("as of session start"), which holds booleans and names
  only.
- **Skills stop early in Cloud mode.** A skill run from the shell with a remote URL and
  no key exits with status 2 and "no API key" before sending any request, instead of
  a 401 that pointed at the option the user had already set.

### Removed

- **The hooks module (`hooks/register.ts`)** and everything it drew: the status row above
  the prompt with its dataset picker and `see fix` dialog, activity after the spinner, the
  first-run tour (`/cognee-tour`), `/cognee-dataset`, and the direct tools
  `mcp__cognee-memory__search` / `mcp__cognee-memory__remember`, with their options
  (`icon`, `band`, `spinner`, `tools`, `tour`), and the helper that wrote a pasted key
  into `~/.cognee/.env`. The skills and `cognee-switch-datasets` remain.
- **The `cognee-keys` skill** and `scripts/plugin-keys.py`: there are no agent keys left
  to list or revoke. Keys minted by earlier versions can be revoked from the Cognee
  Cloud dashboard.
- **The update check:** no daily request for the published version, and no update
  notice on the status line or at session start. Claude Code's plugin updates cover it.
- **The status line's credit balance** and its refresh (`credits-refresh.py`, the
  `StopFailure` hook, `COGNEE_STATUSLINE_CREDITS`, `COGNEE_BILLING_URL`): no request to
  the Cognee platform API.
- **The local LLM key check** (`COGNEE_LLM_KEY_CHECK`, `COGNEE_LLM_CHECK_INTERVAL`): the
  plugin no longer validates your LLM key with a provider call; only the Claude
  observer is checked.
- **The `cognee-cli` fallback** of the search and remember skills.
- **From `cognee-report`:** the `--server` check, the Notion export
  (`--export-notion`, which read `NOTION_TOKEN`) and the `outcomes` command. The outcome
  harness moved to `integrations/tests/claude_outcome_eval/` in the repository and no
  longer ships with the plugin.

### Known limitations

- Claude Code passes plugin options only to hook processes. Skills that call the server
  through the Bash tool (search, remember, forget, code indexing, the recaps, the
  dataset switch's listing, the doctor's auth check, the `cognee-recall` agent) cannot
  authenticate in Cloud mode. Automatic recall and capture work in both modes.
- Local mode logs in to its own server in each hook process (median about 40 ms
  against an idle server), adding a little latency; the key is never passed to child
  processes through the environment.
- Upgrading users re-enter their Cloud or LLM settings once in the plugin options.

## [1.8.1] - 2026-11-14

### Fixed

- Make the merged first-session registration fixes available to existing marketplace installs.
  The plugin now creates a named dataset before registering against it, and distinguishes
  a dataset-access refusal from an invalid API key (SDK-1513, #594). These changes were
  already on `main` under the unchanged 1.8.0 version, so installed clients were not offered
  an update. The plugin manifest, marketplace entry and inventory now agree on 1.8.1.

### Updating

- Refresh the marketplace with `claude plugin marketplace update cognee`, then run
  `claude plugin update cognee-memory@cognee` and start a new Claude Code session.
- This release does not include the pending cloud-worker capture fix in #598. If captures
  remain queued after registration succeeds, investigate that separately.

## [1.8.0]

### Added
- **Coding memory mode (SDK-1336), opt-in with `COGNEE_CODING_MEMORY=true`.** Built for the
  server's coding distillation (`DISTILLATION_MODE=coding`, cognee PR #6568). With the setting
  unset nothing changes. With it on, the plugin does nothing while the agent works (per-call traces, the `Stop` QA entry, the every-150-entries `improve`, the per-prompt recall, file context on `Read`, the pre-compact anchor and its `improve`, the session-start steer, recap and digest, and code-graph indexing are
  off) and instead:
  - **sends each request once, at its end.** A new `Stop` hook (`send-unit.py`) reads the
    transcript and queues every tool call not sent yet, failed calls, reads and `ls` included,
    then one QA entry with the request, the final message and
    `{"cwd", "transcript_path", "date", "start_commit", "end_commit", "branch"}`. Every entry
    carries the time of its event (`time`, and `prompt_time` on the QA entry), which the server
    uses to pair calls to requests. Sent calls are remembered by id, so a second `Stop` in the
    same request sends only what is new, as a continuation. Subagent calls are read from the session's `subagents/` transcripts. Entries go through the
    existing queue (the cloud spool, or the replay buffer), so a server
    outage loses nothing. `SessionEnd` queues anything the last `Stop` missed before the final
    sync's `improve`.
  - **sends what the coding distillation can use:** a failed command's error starts with the
    line that names it plus `(exit code N)`, then output cut at a line boundary, so unrelated
    failures are not merged into one pitfall. That line is a Python traceback's last exception
    (never its `Traceback (most recent call last):` header), else the first anchored error line
    (a pytest `E` line, `error:`/`fatal:`, an exception name, a located compiler or linter
    diagnostic such as ruff's `a.py:3:1: F401`, npm's `npm error …`, a `program: message`
    error), else the first line with an error word that is not a run summary (`Found 1 error.`),
    so a tool's generic closing line (npm's log path) never keys the pitfall. A warning is never
    the error line outside a traceback. Codex file edits go as one
    `Write`/`Edit` per file with `file_path`, so the capture deny list drops edits to and renames
    into secret files (`.env`, `*.pem`, ...). A request interrupted with Esc (on Codex, any
    aborted turn) is sent once, closed at the interrupt, as
    `[Interrupted by the user before finishing.]` plus any partial text and `interrupted: true`. A forked session (`--fork-session`, `/branch`, a Codex legacy-history
    fork) sends only its own records, not its parent's copied history. The QA `cwd` is the
    repository root (the session's directory goes as `session_cwd`), and git tags are computed
    from the root, so sessions started in a subdirectory keep them.
  - **runs `improve` at session end and once a day** (`COGNEE_IMPROVE_COOLDOWN`) in long sessions.
  - **gives one short memory block at the first request of a session**, and again after a
    compaction: the newest `test-baseline`, the two newest pitfalls and the lessons recalled for
    the request (1,500 characters of whole lessons not counting their git tags, at most 1,800 with them), each tagged with its session date and commit
    and the files it names that changed or were deleted since, plus the last three commits. Lessons
    are read from the dataset listing's metadata (`lesson_type`, `state_key`, `git_commit`,
    `files`, `project_node_sets`) and their bodies cached under `coding/lessons/`, filled in the
    background at session start. Only this repository's lessons are used.
  - **tags its writes per repository:** `COGNEE_PROJECT_NODE_SET=auto` (the repository root),
    when not set. It is a plugin setting, applied in every hook, on any server.
  - **sets up the server it starts:** `DISTILLATION_MODE=coding` and `AUTO_FEEDBACK=false`, each
    only when not set, and records the mode in the server pidfile (`coding_memory`). A local
    server that is already running keeps the mode it started with; when it differs from the
    session's, session start says so with the server's pid and how to restart it (it never
    restarts a shared server).
  - **grants its own agent `delete` on the dataset it writes to** (shared memory), so the coding
    distillation can replace older lessons; without it, no lesson was stored. The shared role
    keeps read and write only.
  - **says when the server's mode is unknown:** for a local server with no pidfile record, a
    remote URL or a `COGNEE_MANAGED_ENDPOINT`, session start tells a coding session to shut the
    server down and restart the plugin, which then starts its own server in coding mode, and to
    remove the URL or managed-endpoint setting first. Cognee Cloud gives no note.
- **Memory is off on a server that is too old.** Without the event-time fields of cognee PR
  #6568, coding mode neither captures nor injects, and session start says why.
- **Doctor shows coding memory** while it is on: server support, whether the running local
  server is in coding mode, and whether the key holds `delete` on the dataset (the coding distillation deletes replaced lessons).
- New `coding.*` log events (see `EVENTS.md`).
- **A recall receipt for every prompt (SDK-1098).** The body-free injection receipt was
  one file, `sessions/<host id>/injection-receipt.json`, overwritten on every prompt, so
  only the last turn could be explained. Each prompt that reaches recall now appends one
  receipt to `sessions/<host id>/recall-receipts.jsonl` (0600, removed with the session
  folder after a week idle; `injection-receipt.json` is no longer written):
  - each receipt has a `receipt_id`, a hash of the prompt (never the prompt), the Cognee
    session id, and the server's origin (no credentials or query string);
  - `per_scope` gives each scope's `status` (`ok`, `timeout`, `error`) and how many
    results it returned. A prompt whose recall never reached the server still gets a
    receipt, with every scope `skipped_outage`, `skipped_breaker` or `skipped_budget`;
  - items keep their shipped fields (`hash`, `reason`, `reference`, `source`, `rank`,
    `priority`, `addressable`) and gain `section` and `chars`. `citation` is no longer
    stored, since `reference` carries the same pointer; `cognee-evidence.py explain`
    prints it rebuilt from the reference;
  - `over_budget` is now recorded: the budget step returns the entries it dropped
    instead of only their count, so the reason is no longer inferred from what was left
    over. An entry in none of the kept, deduplicated or dropped lists is marked
    `unaccounted` instead of being passed off as budget.
  - The prompt's `recall-audit.log` line and `context_lookup_*` event carry its
    `receipt_id`. `stats.json` counts `entries_over_budget` and `entries_unavailable`.
  - `cognee-report` prints a `receipts:` line per session, counted from the receipts
    recorded inside the window: injected, already in context, over budget and
    unavailable entries, and scope failures such as `graph timed out on 1 of 3
    recalls`. Its injected evidence hashes now come from every receipt in the window;
    before, they came only from the last-turn file and never matched its 16-character
    hashes.

### Fixed
- **The first session on a new dataset is registered (SDK-1513).** Without a shared
  dataset id, a session registers its dataset by name, and since cognee 1.6.3 the server
  resolves names only among the caller's existing datasets. On a new account the default
  dataset does not exist yet, so the first session was refused with 403: it ran unregistered
  and its status line reported an auth failure. SessionStart now creates the dataset before
  it registers. A 403 that names a dataset is no longer read as a refused key, so an explicit
  plugin identity no longer fails with "refused registration", and the status line no longer
  reports an auth failure for it.
- **Project tags: an unanswered check is retried.** When the session-start check of project-tag
  support gets no answer (timeout, connection error, a reply that is not JSON, HTTP 408, 429 or
  5xx), capture stays queued and the check runs again from the next hook that writes, drains or
  recalls, after 30 s, 2 min, then every 10 min, instead of blocking writes for the rest of the
  session. A server without `node_set`, or one that refuses the check (any other HTTP status),
  still keeps capture queued. The check never runs from a hook before session setup has run it,
  so a session is not bound to a key that isn't minted yet; a setup that ends without running
  it lets the next hook run it, however it ends (the server never came up, registration failed,
  a managed endpoint was down, the bootstrap worker could not start, an error), unless a worker
  took the session over. A companion-dataset failure
  still falls back to the primary dataset at once, as before. Session start says once that the
  session's memory is queued.
- **`_plugin_common.py` is back under the plugin directory's 256 KiB per-file limit**
  (262 KB → 245 KB; it had 55 bytes left). The credits marker and the cloud billing reading
  moved to `_credits.py`; `_plugin_common` re-exports every name, so no importer changes. The
  size test now measures files as git stores them (LF), so a Windows checkout's CRLF no longer
  fails a file that ships under the limit.
- **A compaction in cloud mode keeps a memory anchor again (SDK-1492).** Since 1.6.12 the
  cloud `PreCompact` hook queued an `improve` and returned, so it printed no anchor and the
  compaction dropped the transcript with nothing carrying the session. It still queues the
  `improve` and now also builds the anchor (recent turns, or recalled memory), behind the
  same server-ready check as local mode. A busy improve request is logged
  (`precompact.improve_request_failed`) and no longer costs the anchor.

## [1.7.8]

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
  `pin` and `auto` result; the text output prints the same sentences, and the skills relay them.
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
- **The status-row picker and `/cognee-dataset` know about auto recall.** The picker starts with
  `auto (best-matching dataset)` and the row reads `auto (<dataset>)` while recall is auto;
  `/cognee-dataset auto` lifts a restriction, `/cognee-dataset pin` restricts recall to the active
  dataset, and `/cognee-dataset` alone says which mode is on. Picking the active dataset runs
  `switch-dataset.py pin`; toasts and the listing show the script's `message`. The `search` tool
  reports results "from memory" unless recall is restricted.

### Changed
- **A dataset switch no longer waits for the session it leaves to sync.** It used to run
  `sync-session-to-graph.py --strict` and block until the sync finished. In cloud mode that meant
  waiting for the cloud worker to reach the request behind other sessions' queued syncs (each up
  to 7 minutes), so the row read "switching dataset…" for 10 minutes until the band gave up. The
  switch now only starts that sync: in cloud mode it files an improve request (`switch`) for the
  cloud worker, and locally it starts a detached sync. The switch takes seconds. The retired session
  stays in `touched`, so the session-end sync retries it if this sync never lands. A sync that
  cannot even be started no longer stops the switch; the result reports it. `previous.synced` is
  replaced by `previous.sync` (`"queued"` or `"not_started"`, with `sync_error`), and the message
  says the previous session "is syncing in the background". `--strict` is gone from
  `sync-session-to-graph.py` (a cloud `/cognee-sync` also returns once queued), `--force` from
  `switch-dataset.py`, and exit code 3 is retired. The band's switch timeout drops from 10 min to 2.
- **Reopening a chat names the dataset it was saved to, without the brain icon.** The
  notice now reads "This conversation was sent to the agent_sessions dataset in Cognee's
  long-term memory when you left at 14:13." A failed save names its dataset, and the earlier
  save it mentions names its own when that differs. The save record keeps the dataset of the
  last successful save (`improved_dataset`) beside the one a later failed attempt targeted.
- **Local mode installs cognee 1.6.6** (was 1.6.5), the first release with dataset routing.
- **The memory credit names the dataset (SDK-1393).** Every graph item the recall hook injects
  is marked `[dataset <name>]`, since under auto recall the server picks the dataset and the mark
  is the only place the answer learns which one; an item from a server that names no dataset, and
  every other item, keeps its origin mark (`[agent trace, …]`, `[code graph]`). The credit line is
  now `> Cognee memory: <what>, from the <dataset> dataset`, with no `[mN]` tags or brain, and the
  hidden per-session tags (`tags.json`) are gone. "Cognee found N memories" counts the items that
  survive the size budget and the dedupe (two results from one dataset no longer count as one),
  and the instruction is left out when none does. The recall hook records the turn it injected
  memory on (`injected_turn` in `credit.json`); the Stop hook counts a credit when the answer on
  that turn ends with the credit line. The `memory_credit` event now carries `{injected,
  credited}`, and `memory_tags_write_failed` is now `memory_credit_write_failed`.
- **The settings-file status line says when recall is auto.** It shows the dataset as
  `auto (<dataset>)` while recall is not pinned, as the row above the prompt does.
- **The terminal dataset picker is drawn from the start.** It shows the selected name and lights
  under the pointer; a click or `ctrl+x tab` gives it the focus, which opens the list and lists the
  datasets afresh. The `▾` button that opened it is gone.

### Removed
- **The status line no longer shows the last operation's cost** (`last remember ~$0.00`). In
  cloud mode only a remember ever recorded one, so it was usually a stale, sub-cent reading from
  days earlier. The credit balance and the **top up** link stay. The credits marker still records
  `last_op`.
- **The cross-dataset hint.** Auto-recall no longer appends the "Other Cognee datasets you can
  search" block or asks the user to pick a dataset. `COGNEE_RECALL_DATASET_HINT`,
  `COGNEE_DATASETS_CACHE_TTL`, `COGNEE_DATASETS_CACHE_RETRY` and the `readable-datasets.json`
  cache are gone. A one-off search of one dataset (`cognee-search.sh --dataset-id`,
  `list-datasets.py`) is unchanged.

### Fixed
- **The status row no longer shows a switch as done before it lands.** Picking a dataset left the
  picker showing the pick while the switch was still running (or after it failed), and a turn's
  save finishing meanwhile replaced "switching dataset…" with "✓ memory saved". While a switch
  runs, the row now reads `<current> → <target>` with no picker, and the hooks' marker no longer
  replaces or clears the module's own activity (a switch, a search, a remember).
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
- **The status row no longer vanishes when the dataset picker opens on same-named datasets.**
  The terminal picker offered a name once per dataset so named; the engine refuses a `Select` whose
  values repeat and dropped the whole row, for the rest of the session. Each name is offered once.
- **The status row follows `/clear` and `/resume`.** The engine sends no session start for the
  conversation that replaces the ended one, so the row stayed unbound until the next prompt and
  could show the ended session's sync as `✓ session saved`. The module now drops the ended
  session's marker and binds the new conversation as soon as its id is out (watching for up to
  30 s), with the snapshot, warm-up poll and dataset listing a session start gets.
- **Searching another dataset while recall is restricted takes the person's pick (SDK-1393).**
  The skills already said to list the other datasets and ask before a one-off search of one, but
  `cognee-search.sh --dataset-id` and the `search` tool's `dataset_id` searched any id they were
  given, so an agent could leave a pinned dataset on an id it found in a recalled memory. While
  recall is pinned or limited to a read set, the wrapper now refuses a dataset other than the
  active one (exit 2, a JSON `error` saying how to ask, no request sent) unless `--user-picked`
  marks it as the person's choice: one they picked when asked or named in their request. The
  `search` tool passes it for `user_picked: true`; the skills, the `cognee-recall` agent and the
  README carry the flag. Auto recall, and the active dataset named by hand, need no flag.

## [1.7.7]

### Security
- **`<private>…</private>` keeps text out of memory, logs and requests.** Anything you
  wrap in the tag is replaced with `[private]` before the plugin writes it to a file or
  log, sends it as a query, or stores it; the text around it is kept. Spans don't nest:
  each opener ends at the next close, and text between two spans is kept; a span may
  cross lines and carry attributes. An opener with no close is left as plain text. No setting turns this off. Claude still sees the span in the live turn.
- **Explicit remember is sanitized like automatic capture.** `/cognee-remember` text,
  and its `cognee-cli` fallback, used to be uploaded exactly as given, credentials
  included. It now goes through the same `<private>` stripping and secret patterns,
  whatever `COGNEE_CAPTURE` says. A `--file` upload is still sent byte for byte, so
  `/cognee-handoff` now passes its note as text. Supersedes
  [#468](https://github.com/topoteretes/cognee-integrations/pull/468), thanks to
  @Tilzen for the report and the first fix.
- **Queries are sanitized.** The per-prompt recall (graph, session and code lanes),
  `cognee-search.sh` and its CLI fallback, the timeline topic and the evidence index
  no longer send a span's content or a recognised secret to the server. A `--code-query`
  is sanitized field by field, so it stays valid JSON.
- **Fewer secrets on disk.** `recall-audit.log` sanitizes the prompt and context it
  keeps and no longer copies the full text of every deduplicated memory entry. The
  `sync_payload` line in `hook.log` records the payload's field names and size instead
  of its first 200 characters.

### Changed
- `COGNEE_CAPTURE_REDACT=false` still turns the secret patterns off, but no longer
  affects `<private>` spans.
- `/cognee-forget` searches for what surrounds a secret, never the value itself.

## [1.7.6]

### Changed
- **The hooks module runs no shell.** The `search` and `remember` tools and the fix
  dialog's doctor now start the plugin's own Python scripts directly, each named in full
  at its call site (`scripts/cognee_search.py`, `scripts/cognee_remember.py`,
  `scripts/doctor.py`), instead of `bash scripts/<name>.sh`. The search and remember logic
  moved out of the shell wrappers, and their twelve inline `python3 - <<'PY'` blocks, into
  those two scripts; `cognee-search.sh` and `cognee-remember.sh` stay for the skills as
  one-line wrappers around them, with the same arguments and output. The tools also work
  where no `bash` is on PATH now.
- **`_plugin_common.py` is back under the plugin directory's 256 KiB per-file limit**
  (270 KB → 250 KB). The update check moved to `_update_check.py` and the state sweep to
  `_state_sweep.py`; `_plugin_common` re-exports every name, so no importer changes. A
  unit test fails on any plugin file over the limit.
- **The README says everything the hooks module reads, writes, starts and sends**: the one
  file it writes and why, each script it runs with when and what network call it makes,
  the interpreter order (`python3`, `python`, `py`), the two tools it answers and that its
  catch-all `tool.call` hook hands every other call on to the real tool.

### Fixed
- **The plugin directory's validator can follow the hooks module again.** The first 1.7.6 builds failed the
  directory's validation ("code or text that the directory couldn't follow"). The module
  still starts only the plugin's own Python scripts, each named in full at its call site,
  never a shell; what changed back is how two values are written: the interpreter list
  (`python3`, `python`, `py`) is a literal inside `runPython` again rather than a
  module-level `as const` tuple read through a spread and `.filter`, and the state folder
  path is written out in `stateDir` rather than built from a module constant.

## [1.7.5]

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
- **The dataset name on the status row is a picker again, reliably.** The writable
  datasets were listed before the SessionStart hook had written the launch record
  the listing reads, and a failed listing was never retried, so the name stayed plain
  text for the session. The listing now starts once the hook has run, is retried
  (five times, with a growing wait) while a server is still starting, keeps the list
  it had when a run times out, and shows the picker whenever the server listed
  anything, with the active dataset at the top even when it is not in the writable
  list (SDK-1244). A boot the hook handed to its worker does not spend those
  attempts: the listing waits for the `setting up memory` phase to end and runs
  the moment it does, and a prompt starts the attempts over, so a slow boot never
  leaves the name plain text for the session.
- **No more "memory unavailable" next to a live server.** When session start handed
  a cold boot to its bootstrap worker it still recorded "not ready" on its way out;
  once the `setting up memory` phase went stale the row fell back to that verdict.
  The worker now owns the verdict: it keeps the phase fresh while the server boots
  (a heartbeat every 15 s), says `memory ready` as soon as the session is registered
  (before the code-graph pass), and the row and the text line both ignore a failed
  verdict once the connection marker confirms the server. The row keeps watching a
  hand-off boot past the two-minute warm-up, until the phase ends. A registration
  the server refuses (a 403, a bad key) is reported as not ready, never as `memory
  ready`, and the heartbeat is stopped before the verdict is written so a touch in
  flight cannot bring the phase back over it.
- **The status row no longer breaks words in a narrow terminal.** Each segment of the
  row is a box that never shrinks; a row too wide for the terminal drops the least
  useful segments first (the last operation's cost, a healthy balance, the last
  activity) and wraps the rest as whole segments. The tour hints wrap as a paragraph
  beside their buttons, and are shorter.
- **No blank row under the prompt.** A session whose row the hooks module draws now
  removes the plugin's own `statusLine` entry from `~/.claude/settings.json` (Claude
  Code reserves the row for as long as the entry exists, even when the renderer
  prints nothing). A user's own entry is never touched; a later session without the
  module installs the plugin's entry again (two sessions open at once, one with the
  module and one without, each write what they need; the README says so).
- **The cloud worker creates the session's dataset before it registers the
  session.** Registration lists that dataset, and a server that only accepts a
  connection on a dataset the caller can already read (Cognee Cloud does) answered
  the first attempt with `403 Forbidden`; the retry only went through once the
  first capture had created the dataset as a side effect. The worker now issues the
  idempotent dataset create first, so a fresh session registers on its first attempt
  and the nightly live tier no longer logs `agent_register_failed` for every
  claude-code session.
- **"Saved last turn" counts what the cloud worker delivered.** In cloud mode the
  hooks only spool a capture (`answer_buffered` / `trace_buffered`), and the delivery
  bumped the session's aggregate save count but never the per-kind counters, so the
  next recall reported `0 prompt / 0 trace / 0 answer` for a turn the server already
  held. The worker now records each delivered trace and answer (and the prompt a qa
  entry carries) the way the direct path does when its POST returns.
- **A failed venv build logs why.** `cognee_install_failed` now carries the last 300
  characters of what `uv` / `pip` printed, next to the exception. The exception alone
  was the command and its exit status, which could not distinguish a missing
  interpreter from a full disk when the runtime failed to build on Ubuntu 26.04.
- **A session file is not lost to a briefly held handle on Windows.** Replacing a
  freshly written counters or ledger file fails on Windows while another handle is
  open on it (a reader, the indexer, an antivirus scan). The write now waits and
  tries again a few times before giving up, so a parallel store hook keeps its count.

## [1.7.4]

### Removed
- **The tokens-saved estimate is gone from the status line and the row above the
  prompt.** It was not a measurement, so the row no longer shows it. The row keeps the
  connection glyph, dataset, mode, credits and what memory is doing.

### Changed
- **Clearer first-run tour.** The arrow now sits right after the dataset name it points
  to, and the last hint says typing `/cognee` shows the plugin's commands.

## [1.7.3]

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
  for are unchanged. The Codex, Antigravity and OpenClaw plugins, which share the venv,
  move to 1.6.5 at the same time, so they never reinstall over each other.

## [1.7.2]

### Added
- **The Cognee logotype on the credit line in a terminal.** The line the model writes
  under an answer that used memory (`> 🧠 Cognee memory [m4, m5]: …`) is drawn in a
  terminal as the display logotype from the brand resources and the note alone, as
  the Desktop app already draws it with the wave mark. The logotype is built from
  squares on a grid, so each square is one braille dot: 11 columns by 2 rows, the
  letters in the logotype's own proportions, bold in the darker brand purple so the
  thin dots read on light and dark backgrounds, centred beside a note that runs
  longer. The stored message is unchanged (ctrl+o, the Stop hook's credit check),
  and the `icon` row in `/config` turns the logotype off with the wave.

### Changed
- **The credit note opens with a capital letter.** The model writes the note as the
  end of the `Cognee memory [mN]:` sentence; drawn without that label, on the desktop
  and in a terminal, its first letter is now capitalised.

### Fixed
- **Install on Claude Code older than 2.1.271.** 1.7.0 declared the status row's
  `icon` option with an `options` list, a manifest key those versions do not know,
  so `claude plugin install` failed with `userConfig.icon: Invalid input`. The list
  is gone; the option is a plain string (`wave`, the default, or `none`) and the mark
  draws exactly as before. The plugin installs again on every Claude Code that reads
  `userConfig`; on versions that do not load the hooks module the memory pipeline
  runs unchanged and only the status row is absent, as documented under
  [Status line](README.md#status-line).

## [1.7.0]

### Added
- **Live activity in the status line.** The bar now says what memory is doing while
  it happens (`recalling…`, `saving…`, `learning from this session…`, `setting up memory ·
  starting memory server…`, `preserving context…`, `saving session…`) and, once
  done, what it did (`3 memories used`, `✓ memory saved`, `✓ learned`, `memory ready`):
  a number only for recall, a ticked verb for everything that keeps work. A
  finished result stays until the next operation begins, turns faint after a
  minute and leaves after five. The hooks write one activity
  marker per session (`~/.cognee-plugin/claude-code/phase/<session>.json`) at the
  start and end of every operation; the renderer reads it, so the bar stays
  network-free. `COGNEE_STATUSLINE_ACTIVITY=false` hides the segment;
  `COGNEE_STATUSLINE_ICON=brain` puts a 🧠 in front of the name.
- **The status row above the prompt, through a hooks module (a Claude Code mod).**
  `hooks/register.ts` draws the row in the band above the prompt, in the Code tab
  of the Desktop app (where a settings-file `statusLine` does not render) and in
  a terminal alike, with a braille spinner while an operation runs. In a terminal
  the module marks its session (`~/.cognee-plugin/claude-code/band/<session>.json`)
  and the renderer, run as a settings-file status line, prints nothing for a
  marked session, so the row is not shown twice. The row carries the wordmark and
  the counters the text line shows (below), the dataset as a picker, and what memory is doing; the credit inside an answer that
  used memory stays the agent's own (below). It also adds what memory is doing
  after the spinner while Claude works (on the desktop for every phase; in a
  terminal only for the async phases, whose hooks show no status message of
  their own). The module never calls the Cognee server and runs nothing on a timer
  while idle: it reads the activity marker on the hooks' own events, polls it once
  a second only while an operation runs, and runs the plugin's own renderer
  (`cognee_statusline_render.py --json`, local, no network) on those events to
  get the dataset, mode, counters, connection state and credits. Three `/config`
  rows (`icon`, `band`, `spinner`) switch each piece off. Needs Claude
  Code 2.1.287 (terminal) or 2.1.286 (Desktop); on older versions and wherever
  mods are disabled the settings hooks keep running unchanged.
- **Out of cloud credits, the status row links to billing.** Where the text line
  prints `top up: <url>`, the row above the prompt draws `top up` as a link (an
  anchor in the Desktop app, a terminal hyperlink where supported).
- **The purple follows Claude Code's theme.** Without `COGNEE_STATUSLINE_THEME`,
  the row above the prompt and the text line pick the darker purple when the
  Claude Code theme is `light` or `light-daltonized`, the brand lavender
  otherwise; the variable still overrides. A theme of `auto` cannot be told
  apart from dark, so a light terminal on `auto` sets one of the two.
- **The wave mark on the credit line (desktop).** The line the model writes
  under an answer that used memory (`> 🧠 Cognee memory [m4, m5]: …`) is drawn
  on the desktop as the wave mark and the note alone, as a row under the
  reply; a terminal keeps the line as written, and the stored message is
  unchanged.
- **The dataset name in the status row is a picker.** It lists the datasets you
  can write to, plus `+ new dataset…`, which turns the picker into a text field
  for a dataset that does not exist yet (one listing when the band is first drawn, unawaited, and after
  each switch) and switches the session on pick with no model turn (the plugin's
  `switch-dataset.py`, the session it leaves synced first); the row says
  `switching dataset…` meanwhile and a toast reports the outcome, errors
  included. Plain text until the listing lands or when it fails. In a
  terminal the picker is closed at rest: the name is a button that opens it,
  as does `/cognee-dataset` alone.
  `/cognee-dataset <name>` switches from the prompt the same way, on every
  surface; `/cognee-dataset` alone lists the datasets.
- **A `see fix` button beside a red ✕ on the status row.** It opens a dialog above
  the prompt that says in plain words what the reason means and what to do
  (`incorrect_cognee_api_key`, `incorrect_llm_api_key`,
  `missing_cognee_base_url`, `cognee_needs_python_3_10`, `unreachable`,
  `server_error`, `not_responding`), runs `cognee-doctor.sh` on request and
  shows its report, and, where one value is the fix, takes the key or URL and
  appends it to `~/.cognee/.env` without a shell history.
- **A first-run tour on the status row.** The first session on a machine shows
  three short hints under the row, each about what is right above it (the
  dataset picker; the dot, the mode and the activity; that Claude uses the
  memories Cognee recalls on every prompt, and the commands), with `next` and `skip`. Seen once, it is not shown again:
  the plugin's store records the tour version. `/cognee-tour` replays it; the
  `tour` row in `/config` turns it off.
- **Two tools Claude calls directly.** The hooks module registers
  `mcp__cognee-memory__search` (`query`, `top_k`, `scope` graph|code,
  `dataset_id`) and `mcp__cognee-memory__remember` (`content` or `file`,
  `category` user|project|agent), served by `cognee-search.sh` and
  `cognee-remember.sh` with typed arguments: no skill file to read and no Bash
  row; a graph hit is trimmed to its retrieved context (`recall-trim.py`) the
  way the prompt hook trims it. Both sit behind tool search. An unreachable server is an error result,
  never an empty answer; an empty list from a reachable one is authoritative.
  The spinner says `searching memory…` / `remembering…` while they run. A fifth
  `/config` row, `tools`, turns the registration off; the skills are unchanged
  and remain the path for every Claude Code that does not load mods.

- **Answers credit Cognee memory.** Every injected memory is tagged (`m1`, `m2`…) with
  where it came from, and on turns where memory was injected the agent is told how many
  memories Cognee found and asked to end an answer that used them with one
  `🧠 Cognee memory [mN]: …` line; the first credit in a session also says how it
  connects to the earlier work. Tags are numbered across the session and a memory
  recalled again keeps its tag: an evidence item by its citation, an earlier turn or
  trace by its server id, anything else by its text. Tags are assigned before the
  injection budget and the ledger trim the context, and only the ones that survive
  count as shown. The Stop hook reads only the credit line, checks its tags against the
  session's and logs a `memory_credit` event (valid, invented, and valid tags from an
  earlier turn). Every prompt starts a new turn before recall can return early, so a
  turn whose recall failed never borrows the previous turn's tags. Off with
  `COGNEE_PLUGIN_CITE_MEMORY=off` (SDK-1071).
- **Reopening a chat says whether it was sent to long-term memory.** The session-end sync
  runs after the chat is gone, so on resume of the same chat session start shows once, in
  the terminal and to the agent, when the conversation was sent to Cognee, or why the
  send failed. Shown only on resume, not after a compaction. It says "sent" because the
  submit runs in the background and a server-side skip on a held lock looks the same
  until COG-6828 (SDK-1071).

- **Per-session injection ledger.** Cloud recall remembers which memory entries are
  already in Claude's context and sends only new ones (`N new, M already in context`).
  The ledger resets on `/clear` and compaction.
- **Native auto-memory management in cloud mode.** The plugin turns off Claude's own
  file memory while cloud memory is active and restores it when cloud mode is off. It
  never overrides an explicit user choice; `/cognee-doctor` shows the setting.
- **Distilled-memory digest at cloud session start.** A bounded, tenant-scoped digest is
  appended to the startup context and seeds the ledger, so the same facts are not sent
  again on the first prompt. The worker refreshes it.
- **Durable cloud capture worker.** Hooks write a per-user queue that a background worker
  drains in order, with retries, cached health and truthful improve results.
- **Per-session value counters and a last-session recap.** The status line shows the
  cumulative recalled count.
- **Skills:** performance report (`cognee-report`), project handoff, plugin behavior
  explanations and version-gated architecture skills.
- **Idempotent capture.** Each event gets a stable id. Frozen requests are replayed
  against server-side receipts, so a retry never stores a duplicate.
- **Memory outcome trials** (opt-in eval tooling): repeated isolated trials with citation
  scoring and usage accounting. Live citation metrics are a lower bound; see `OUTCOMES.md`.
- **Citable evidence.** Recall can include compact evidence indexes with source and
  version references, batch citation expansion, and body-free per-item injection
  receipts. Older servers keep the previous recall format.
- **New status line style.** One purple line with bold dataset and location, the
  cumulative recalled count (repeats count again), a single hit-rate bar, light/dark
  themes and a short shimmer when memory is recalled. `COGNEE_STATUSLINE_STYLE=classic`
  restores the previous line byte-for-byte.

### Changed
- **The settings-file status line is installed only where the row cannot be
  drawn.** The status row is the hooks module's, above the prompt, in a terminal
  and in the Desktop app alike. Session start now checks the module's own marker
  for the session: where the module draws the row, `~/.claude/settings.json` is
  left alone; where it does not (a Claude Code older than the mods API,
  `--safe-mode`, an organisation that allows only its own mods, the band
  switched off), the `statusLine` entry that draws the line below the prompt is
  installed or refreshed as before. Only an entry whose command runs the
  plugin's own `cognee-statusline.sh` is ever written; a status line you set
  yourself is never touched. The renderer prints nothing in a session where the
  module draws the row, so the two never show together.
- **Status line branding and counters.** The row and the text line show the
  `cognee` wordmark bold in the brand purple, the dataset plain and the mode in
  purple, led by the connection glyph: a green `●` once confirmed,
  a dim `○` while unknown, and on a failure the red `✕ (<reason>)` leads the line
  (the row above the prompt opens with the brain and `cognee` in the brand
  lavender). No counters: the activity segment (`3 memories used`) says what
  the latest prompt got; a session total, a per-prompt hit count and a turn ratio are not shown. The
  classic line keeps its own counters.
- Recall records how much context session deduplication kept out
  (`dedup_chars_saved`).
- **Cognee searches are named in progress text.** The search, code and architecture
  skills and the session-start guidance ask the agent to say "Searching Cognee…"
  before an explicit search, and to credit recalled memory only when it was used.
- **Skills say when to use them.** Every skill has `when_to_use` trigger phrases and
  "Not for" redirects between overlapping skills, so a plain request such as switching
  the Cognee dataset reaches the right skill. The recall dataset hint now forbids only
  unrequested switches and points a requested one to
  `/cognee-memory:cognee-switch-datasets`. The longer skill listing raises the
  always-on cost that `claude plugin details` estimates from about 1,352 to 2,899
  tokens per session. A `claude plugin eval` routing suite lives under `evals/`.

- Hook injections are capped at 9,000 characters overall. Whole entries are dropped in
  priority order; the header is always kept and kept/dropped counts are logged. Graph
  entities and facts are kept ahead of passages. Tiny configured budgets are clamped to
  1,024 characters.
- Raw turns bridged from other sessions (`Session ID:` passages) are shown under their
  own heading and dropped first when the budget is tight, across every read dataset,
  so session learnings and remembered documents survive.
- Only hits that were actually injected are reported, with explicit drop counts.
- Automatic improve runs at most once a day per session: `COGNEE_IMPROVE_COOLDOWN`
  now defaults to 24 hours, and a failed attempt backs off for the same window
  (SDK-1072). Session end, manual sync and dataset switch still always run.
- The idle watcher no longer runs improve after 60 quiet seconds, and
  `COGNEE_IDLE_THRESHOLD` is gone (SDK-1074). Improve runs every
  `COGNEE_AUTO_IMPROVE_EVERY` stored entries (within the cooldown), at session end,
  from the exit watcher, on a dataset switch and on a manual sync.
- Low-signal cloud traces are skipped and counted. Structured session summaries are used
  only when the server advertises support.
- Bash results with meaningful output (test results, errors, diffs) are captured;
  empty or trivial output is skipped.
- Evaluation reports lead with delivery, session evidence and quality bars for
  reliability, usefulness, cost and hygiene, then the measured scorecard (every gate
  marked PASS/FAIL) and the grade. The default report has no latency bar and no
  "Needs attention" section; latency stays in the scorecard and the grade, and
  `--full` keeps the complete layout with recommendations.
- Cloud per-prompt recall waits up to 45 seconds; local mode keeps 20 seconds, and the
  environment overrides still apply. After three timeout-only prompts in a row, recall
  gets 5 seconds (`COGNEE_RECALL_SLOW_BUDGET`) for ten minutes or until a recall
  answers, so a hung server does not cost the full wait on every prompt. Each
  full-length re-test that times out again doubles that window, up to an hour.

### Fixed
- **The dataset picker never appeared on a cloud tenant without a user id in
  the launch record.** The dataset lister asked `/api/v1/users/me` on the
  tenant to tell writable datasets apart. That route is not on the tenant data
  plane (it lives on the platform API, where it answers account settings
  without an id), so the 404 took the whole listing down although
  `/api/v1/datasets/` had answered, reported as `GET /api/v1/datasets failed
  (HTTP 404)`. The lister now takes the key's user from the data plane's
  `/api/v1/agents/connections/me`, as session start does, so the write check
  runs on cloud tenants; `/users/me` remains only as the last resort on servers
  that are not cloud tenants, and its failure is logged rather than fatal
  (every readable dataset then offered, `writable` unknown). The switch error
  names the request that actually failed. Same fix in the Codex and
  Antigravity copies.
- **The cloud worker served only the tenant it started with.** It read
  `~/.cognee/.env` once, at start, and lived for hours, so after the file was
  pointed at another tenant (or at local) every session there was starved:
  its spooled captures were never sent, its improves never ran, and a dataset
  switch waited its full 14 minutes for an improve nobody would run, with the
  row on `switching dataset…` the whole time. The worker now re-reads the env
  file on every pass (values the file set follow the file; a real export still
  wins), so the target is whatever the file says now.
- **`saving…` never ended on the cloud.** In cloud mode the Stop hook only
  spools the capture for the worker and writes no phase, so the row's `saving…`
  (started when the turn ended) had nothing to end it, and with no marker file
  at all the band never cleared it. The worker now reports each capture to the
  row as it lands (`✓ memory saved`), is held for replay (`save queued`) or is dropped
  (`save failed`), and the band drops a `saving…` nothing reported within the
  marker's stale window (90 s).
- **Switching to a dataset by UUID failed on every server.** The switch's
  capability gate looked for a custom marker (`x-cognee-session-dataset-ids`)
  in the server's OpenAPI description that no Cognee server emits (only the
  plugin's own test mock did), so a switch that went by UUID always ended
  with "This Cognee server cannot safely store typed session memory by
  dataset UUID". The gate now reads what the description actually says: whether
  the request body of `POST /api/v1/remember/entry` lists `dataset_id` (inline
  or behind a `$ref`), which every server since the V1 routes does.
- **A session on a cloud tenant could end up with no user id.** Session start
  looked up the session's own connection; on a tenant where that connection
  did not exist (a session registered elsewhere) it fell back to `/users/me`,
  which a tenant host does not serve. With no id every dataset counted as
  someone else's, so the switch went by UUID and hit the gate above. The
  identity chain is now: the named connection, then any connection of the key
  (the key's user is the same on all of them), then `/users/me` only on servers
  that are not cloud tenants. The switch also takes the principal the dataset
  lister resolved when the launch record carries none. Same fixes in the Codex
  and Antigravity copies.
- **Lost counts on Windows.** The session stats counter gave up on its lock
  after 0.2 s, which a burst of parallel store hooks on a slow disk exceeds,
  so saves went uncounted; it now waits up to 5 s. The stored-item count
  appended one byte with `O_APPEND`, which Windows emulates as a seek and a
  write, so parallel hooks lost bytes; on Windows the append now takes the
  session's lock. Same in the Codex copy.
- **Tool rows no longer read "cognee-memory - remember (MCP)".** Claude Code
  names every plugin-registered tool that way from its wire name, which reads
  as a separate server. The transcript row of the plugin's two tools now says
  `Cognee search` and `Cognee remember`; the wire name the model uses is
  unchanged.
- **A script killed at its time limit was run again under the next
  interpreter.** The mod tries `python3`, `python` and `py` in turn and moved
  on at any failure, a timeout included, so a dataset switch stopped mid-sync
  was started over (up to three times, the spinner held for half an hour) and
  an env-file append could land twice. A timeout now ends the attempt and is
  reported as such; only a missing interpreter moves on to the next.
- **A remember call cut off by the mod was reported as not stored.** The
  tool's 90 s limit was shorter than the wrapper's own worst case (a 120 s
  POST plus an 8 s wait), so a slow write was killed and the model told
  "nothing was stored, retry" while the POST may already have landed, and a
  retry paid for a second cognify. The limit is now 150 s, above the
  wrapper's, and a call that still runs past it is reported as "the write
  may have landed, do not resubmit".
- **The renderer no longer runs on the path from prompt to answer.** Each
  prompt awaited a Python process (up to 5 s) that only refreshed the status
  row; it is now started without waiting, with one in flight at a time. The
  warm-up stops retaking the snapshot on a definitive failure as it does on
  success, and three renderer failures pause the row for a minute instead of
  the whole session.
- **The fix dialog writes where the hooks read.** A key pasted into the dialog
  went to `~/.cognee/.env` even when `COGNEE_ENV_FILE` named another file, so
  the row stayed red. The write now goes through the plugin's own env-file
  module, which resolves that variable and creates the file owner-only; the
  value travels on stdin.
- **The status row told the truth only about success.** Four phases could end
  looking done when they were not: the recall hook's early returns for a known
  outage, a failed liveness probe or a missing session id never ended the
  `recalling` phase, so the row spun on `recalling…` for the marker's 90 s stale
  window exactly when the server was down (the recall is now wrapped so every
  exit ends it, a count-less one as failed); a write that raised ended `saving`
  with `ok` at its default, so a dropped write (a 402 included) read `✓ memory saved`
  (now `save failed`, or `save queued` when the entry was spooled for replay;
  a landed write passes `ok` from its result); the exit sync and the
  compaction anchor ended their phases from a `finally` with the default, so a
  sync that raised read `✓ session saved` and a failed anchor `✓ context kept`
  (both now track the outcome, and the labels have failure forms: `session
  sync failed`, `context not kept`). Both renderers, the Python status line and
  the mod, read the new `ok`/`buffered` fields the same way.
- **Per-session marker files were never swept.** Each session left a
  `phase/<session>.json` (the live-activity marker) and a `band/<session>.json`
  (the mod's marker) under `~/.cognee-plugin/claude-code/`, and
  `sweep_stale_state` aged out every other per-session directory but these two.
  Both now join the age sweep.
- **The `remember` tool caps what one call stores.** Each call runs a cognify
  on the tenant's key, and a typed tool whose description invites a whole file
  lowered the bar for a large one. `content` past 16,000 characters or a `file`
  past 64,000 bytes is refused (the file sized, never read) with a pointer to
  the `cognee-remember` skill, which keeps no cap. A session also has an
  allowance, 5 calls and 64,000 bytes in all, reset by `/clear`, and the tool's
  description now tells Claude to store only what the person asked to
  remember, never its own working notes.
- **The "Cognee Memory Connected" message said `Mode: cloud` for local sessions.**
  Its mode word was "is a URL set", checked after the bootstrap had filled the
  localhost default into the configured URL, so every local session, a
  `COGNEE_BACKEND=local` terminal included, was announced as cloud while the
  status line (correctly) said local. The message now decides the way the status
  line does: the backend switch first, then whether the target host is loopback.
- **Leaving a resumed chat syncs it again.** The session-end sync's dedupe marker was keyed
  on the session alone and kept for an hour, so a chat that was resumed and left again
  within the hour was skipped as already synced. The marker is now keyed on the session
  plus its running stored-item count (buffered writes included): the two workers of one
  exit still sync once, an exit after new turns syncs again, and an exit with nothing
  new is skipped. The count is an append-only file per session, so parallel store hooks
  never lose or reset it. A final sync whose every attempt failed releases its marker,
  so the next exit retries (SDK-1071).
- The memory tags, credit state and stored count live in the session's
  `sessions/<session>/` folder, which the state sweep removes after a week idle.

- **Reading a secret file through the shell no longer stores it in memory.** Automatic
  capture skipped environment files, SSH keys, cloud credential files and the other
  secret-file globs only when the file arrived as a structured path (`Read`,
  `Edit`, …). A shell call that printed, paged, sourced or searched such a file was
  captured with its output. A shell command is now split into words (quotes removed,
  the home variable read as `~`, words cut at `|`, `;`, `&`, `<`, `>`, parentheses and
  backticks) and is not captured when any word matches the same globs,
  `COGNEE_CAPTURE_DENY_PATHS` included. A path reached through another variable or a
  glob is not recognised.
- **Redaction missed AWS and npm credentials.** The credential rule only fired when a
  secret word ended the name, so the AWS secret and access-key settings, their JSON
  forms, and the npm registry auth lines went through unredacted. These names are now
  redacted, as are AWS access key ids anywhere (`AKIA…`, `ASIA…`, … plus 16
  characters), `npm_…` tokens and `pypi-…` upload tokens.
- A partial guidance change no longer makes the unchanged guidance entries look new on
  every later prompt.
- A busy or broken ledger file at `/clear` or compaction no longer blocks session start.
- Auto-memory settings writes keep symlinks, file permissions, indentation and the
  trailing newline. Removing the key by hand is respected as a user choice. Switching
  back to local mode restores the setting, and nothing in `~/.claude` is touched when
  the plugin never changed it.
- A failing last-session recap or digest no longer breaks session start.
- The cloud worker no longer stalls: a permanently rejected event (400/413/422) is
  dropped and logged, and a waiting or failing item holds back only its own session.
  Old items expire even while capture is off. The worker exits after 30 idle minutes.
- The typed-dataset capability check runs only when the write target is a dataset id,
  as before.
- Outcome trials match citations by whole evidence tokens and mark both question and
  answer, so citations are not lost or misattributed.
- `cognee-report` no longer crashes on Windows consoles that are not UTF-8.
- The status line no longer hides credit or update notices when Claude Code does not
  report a terminal width, and Windows terminals get the real glyphs instead of ASCII.
- Cloud mode follows the local automatic improve policy: one improve every
  `COGNEE_AUTO_IMPROVE_EVERY` delivered entries, within the same cooldown, failure
  backoff and "nothing new" check, instead of one after every turn. Session end,
  pre-compact, manual sync and dataset switch still run at once. The worker submits one improve at a time
  (explicit ones first) with the 420-second submit timeout, and does not resubmit a
  timed-out improve before the cooldown. An improve that fails in a way that may have
  cost tokens (timeout, error, unexpected result) is given up after three attempts,
  and one the server skipped is not retried; an unreachable server is retried at no
  cost. A result is always recorded, even when a new request arrived while it ran, so
  that request is throttled instead of submitted again at once.
- The cloud worker runs each improve in a separate short-lived process, so captures,
  new-session registration and digest refreshes keep flowing while an improve runs
  for minutes. Session-end and pre-compact improves are skipped when nothing was
  stored since the last improve.
- A base-URL or capture-policy notice is no longer lost when cloud recall is skipped
  during a known outage.
- One unreadable or unremovable session directory no longer stops the startup cleanup
  and log rotation.
- A delivered capture is never sent back to the queue when queuing its follow-up
  improve fails, so saves are not counted twice.
- A failing digest refresh is logged, backs off, and is dropped after five attempts,
  after the cache TTL, or when it belongs to another account, so the worker can still
  exit when idle.
- Recall keeps the plain memory text when the server returns evidence but none of it
  can be shown, and only the prompt hook asks for evidence, so file context,
  pre-compact and recap do not pay for lookups they never read.
- Codex and Antigravity commands that run the plugin from their own plugin roots are
  recognised as plugin invocations and not captured. In cloud mode a successful Bash
  command with no output is skipped again.

## [1.6.6]

### Fixed
- **The status bar vanished for installs from the official plugin directory.** The
  renderer's self-eviction check looked for the exact key `cognee-memory@cognee` in
  `enabledPlugins`. An install from the Anthropic plugin directory is registered as
  `cognee-memory@anthropic-plugin-directory` instead, so the check never found its
  key, concluded the plugin was disabled, and deleted its own `statusLine` entry on
  the first refresh after every SessionStart re-added it — the bar flashed once per
  session and then disappeared. The check now matches any `cognee-memory@<marketplace>`
  key and treats the plugin as enabled when any of them is truthy.
- **The update nudge named the wrong marketplace.** The SessionStart "update
  available" message always suggested `/plugin update cognee-memory@cognee`, which
  Claude Code rejects for a directory install. It now reads the id the install is
  actually registered under from `installed_plugins.json` (newest version wins when
  both marketplaces are present) and falls back to the repo marketplace id.
- **`cognee-doctor.sh` ships executable.** Every released version up to 1.6.5 carried
  the wrapper with mode 644, so the skills' `"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-doctor.sh"`
  failed with "permission denied" on every install channel (the mode bit was fixed on
  `main` after 1.6.5 was cut; this is the first release that includes it). The other
  wrappers were already 755.

## [1.6.5]

### Changed
- **Local mode no longer downloads anything but the pinned `cognee` package.** The
  Claude Code plugin directory admits only code that is in the reviewed repository or a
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
- **Per-prompt timeouts sized for a loaded cloud tenant.** Gateway logs from a
  production tenant showed the plugin giving up on requests the server would have
  answered: half of the readiness probes past 1 s, two thirds of recalls past 12 s,
  with normal completions at 0.3 s and 8 s. The defaults were tuned for localhost.
  `COGNEE_READY_PROBE_TIMEOUT` is now `3.0` (was `1.0`) and `COGNEE_RECALL_BUDGET`
  is `20` (was `12`). Ceilings, not costs: a fast server answers exactly as before,
  a slow one stops producing empty recalls and false "not responding" verdicts.
- **Idle/auto improves of one session run at most every 90 minutes.**
  `COGNEE_IMPROVE_COOLDOWN` defaults to `5400` (was `1800`). The session-end final
  sync, the explicit sync skill and the dataset-switch sync still ignore the
  cooldown.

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
- **The dataset hint no longer re-pays a failed listing on every prompt.** The
  readable-datasets listing behind the hint was served from a five-minute cache,
  but a refresh that failed left the cache stale and was retried on the next
  eligible prompt, each attempt paying the full 2 s timeout — on a tenant where
  that call times out most of the time, most hint-bearing prompts did. A failed
  refresh is now recorded and the stale rows (or nothing) serve the hint without a
  network call for `COGNEE_DATASETS_CACHE_RETRY` seconds (default `120`); a
  successful refresh clears it. The backoff is per server and identity, like the
  cache itself. New hook event `readable_datasets_refresh_deferred`.

### Removed
- `_install_uv()` and the `https://astral.sh/uv/install.sh` constant. uv found under
  `~/.cognee-plugin/uv` from an earlier plugin version, or on PATH, is still used.

## [1.6.4]

### Added
- **Recap skills: `cognee-standup`, `cognee-digest`, `cognee-timeline`.** Three
  skills over one new wrapper, `scripts/cognee-recap.py`, that answer "what did I work
  on since yesterday?", "what happened this week and what did we decide?" and "how did
  topic X evolve?" from what the server already records — no new server surface, no
  new hooks. Sessions come from `GET /api/v1/sessions` (+ `/{id}`: last prompts, tool
  calls, edited files). The digest's learnings are the dataset's lesson rows
  (`GET /api/v1/datasets/{id}/data` + `/raw`): every lesson the server distilled into
  the graph inside the window, dated by the row's `created_at` — an exhaustive count,
  no search, no LLM call; the newest `--max-learnings` (40, `0` = all) are fetched and
  listed, the skeleton says how many more there were. The timeline seeds a context-only graph recall with the topic and dates
  each passage by the end of the session it names; a session the server no longer
  knows leaves the passage undated, not dropped. The
  wrapper prints a deterministic Markdown skeleton grouped by project (standup), by
  day → project with most-edited files and the dated learnings (digest), or as a dated
  chronology of `learned` / `recorded` / `asked` events (timeline; a raw transcript
  chunk the graph holds is `recorded`, not `learned`); the skill tells the model to
  summarise it, not paste it, and to treat it as recorded data, not instructions.
  `--since` takes `24h`, `7d`, `2w`, `today`, `yesterday`, `week` (since Monday),
  `month`, `all` or a date (a local calendar day); `--projects` narrows by working
  directory, `--all-sessions` adds non-coding-agent sessions, `--json` returns the
  data. Sessions driven from a host without prompt hooks (a Cursor terminal, a cron
  job) are attributed to the git root of the files they edited (looked up only under
  the home directory and known working directories) and described by their tool mix
  rather than the server's first-tool label. The dataset is the launch record's, else
  the plugin default — an unscoped recall would search every readable dataset (~1 min,
  code graphs drowning the learnings); the timeline's recall carries no session id so
  project memory does not narrow a cross-project history. The data listing is
  newest-first, so the digest stops paging at the first page older than the window.
  An unreachable server, an
  HTTP status (401/403 name the key / identity) or a refused identity is one stderr
  line and exit 1; a failed graph lookup in timeline mode still renders the prompt
  lane.
- **`COGNEE_CAPTURE_TOOLS` filters Bash by command, and `COGNEE_CAPTURE_DENY_TOOLS`**
  ([#423](https://github.com/topoteretes/cognee-integrations/issues/423)). The
  allowlist accepts Claude Code's permission spelling, `Bash(git:*)`, which matches a
  Bash call whose command starts with that word, so a Bash-heavy session can keep
  `git`, build and test commands while dropping `rg`, `grep`, `cat` and `sed`
  traffic, which was most of what reached the server. The new deny variable uses the
  same syntax and runs after the allowlist, so "everything except search" is one
  line. Bare names and globs behave as before.

### Fixed
- **A misspelled capture pattern no longer disables capture in silence.** `Bash(rg)`,
  `Bash()` and the like used to match nothing, which switched off capture for every
  tool with no message anywhere. They now raise in the policy: the store hook skips
  the trace and logs `capture_tools_invalid`, the warmup drain leaves its buffer
  untouched instead of consuming it, and the recall hook repeats the problem to the
  user on every prompt until the value is fixed.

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
- **The "Other Cognee datasets you can search" block rides along once per session**
  — the first prompt the server answered — and again on any prompt memory answered
  with nothing, instead of on every prompt. It is static text; repeating it cost
  ~3k characters a prompt on an account with 40 datasets.
- **The code lane injects only when it found something.** A `query_facts` payload
  with an empty `facts` list — 36 of 57 armed turns on a real install — is a miss,
  not a hit, and is no longer injected as raw JSON. Non-empty facts render one line
  per symbol (`name [kind] file:line`, then `→ relation target`) instead of JSON.
- `pre-compact.py` is unchanged: at compaction the conversation history is about to
  be dropped, so the full item is still the right anchor there.
- **`scripts/cognee-recap.py` is now byte-identical with the Codex plugin's copy** (Codex
  1.7.4 ships the same three recap skills). The one host difference — the doctor the
  error lines point at — is picked at runtime by which script sits next to the wrapper:
  `cognee-doctor.sh` here, `doctor.py` in Codex. No behaviour change for Claude Code; no
  version bump.

## [1.6.3]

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
  verdict withdrawn, when `COGNEE_MANAGED_ENDPOINT` is set, or when a server answers on the port without the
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

## [1.6.2]

### Added
- **`COGNEE_MANAGED_ENDPOINT` — never boot over a managed endpoint.** When
  `COGNEE_BASE_URL` points at a self-hosted deployment that lives on a loopback
  address (docker compose stack, systemd service, reverse proxy), an outage at
  session start used to silently boot the embedded local server on the
  deployment's own port. The shadow instance then squats the port, answers 401
  to the deployment's API keys (which reads as a baffling auth failure on the
  real stack), and captures memory into an embedded database nobody reads.
  Setting `COGNEE_MANAGED_ENDPOINT=true` (env var, `~/.cognee/.env`, or config
  key `managed_endpoint`) declares the endpoint externally managed: when it is
  unreachable, `SessionStart` reports **Cognee Memory OFFLINE** loudly (system
  message + agent context) and refuses to install or boot anything. Extends the
  forced-cloud misconfiguration surfacing and the present-but-busy boot refusal
  to configured-URL deployments that are cleanly down. The outage is also
  recorded as `unreachable` in the shared connection marker, so the status line
  and the recall gate stop trusting the previous session's verdict. Default
  behavior without the flag is unchanged. Contributed by @feyola (#341).

- With `COGNEE_MANAGED_ENDPOINT` set the Claude observer stays off (reason
  `managed_endpoint`): the external deployment owns its LLM configuration.
- New events: `boot.refused_managed_endpoint`, `endpoint.managed_down`.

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
- **Capture hooks no longer wait on identity lookups.** `store-to-session.py`
  resolved the session with `load_resolved()`, which queries
  `/agents/connections/me` and then `/users/me` (10s timeout each) on every
  PostToolUse and Stop, although no store path uses the user id. On a slow
  backend that added up to ~20s before an entry was written or buffered. The
  hooks now resolve local fields only (`identity=False`). Diagnosed by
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

## [1.6.1]

### Added
- **Local mode without an LLM key: the Claude observer.** Local mode used to be a
  dead end for anyone without a provider key — the server booted, but every
  cognify/improve call failed. Now, when no `LLM_API_KEY` (and no `LLM_PROVIDER`) is
  configured and the `claude` CLI is on PATH, session start routes the local server's
  LLM calls through Claude Code itself: `_observer.py` points cognee's `custom` provider
  at a loopback OpenAI-compatible shim (`claude-observer.py`, port 8017) and each
  `/v1/chat/completions` becomes one `claude -p --safe-mode --output-format json` run,
  with `--json-schema` carrying cognee's structured-output schemas. Embeddings default
  to a local model (`EMBEDDING_PROVIDER=fastembed`, `BAAI/bge-small-en-v1.5`, installed
  as a venv extra like any other provider) unless an embedder is already configured.
  The decision is made and applied *before* the install/boot so the server inherits it;
  the shim is started detached and retires itself once the cognee server is gone.
  `--safe-mode` keeps the OAuth login but disables hooks/plugins in the child, and every
  hook additionally exits at once under `COGNEE_OBSERVER_CHILD`, so the plugin cannot
  re-enter itself. Surfaced in the SessionStart system message, `doctor.py`'s new `LLM`
  row, and the status line: the idle watcher's key check asks the shim
  (`/v1/observer/probe`) instead of litellm, and a login problem renders as
  `✕ (claude_not_logged_in)` rather than as an incorrect key. Knobs:
  `COGNEE_LLM_OBSERVER` (`auto`|`true`|`false`), `COGNEE_OBSERVER_MODEL` (`haiku`; a
  value that cannot be a model name falls back to it with a warning),
  `COGNEE_OBSERVER_CLAUDE`, `COGNEE_OBSERVER_PORT`, `COGNEE_OBSERVER_CONCURRENCY`,
  `COGNEE_OBSERVER_TIMEOUT`. Setting `LLM_API_KEY` switches back on the next launch;
  cloud mode never uses it. Session start and `doctor.py` warn every time it is in use
  that the calls spend the Claude subscription's usage, and that a dataset is tied to
  its embedder (switch datasets when switching between the observer and a key). A key
  or provider in the `.env` the server itself loads keeps `auto` off. The shim requires
  a bearer token (`~/.cognee-plugin/observer/token`, handed to cognee as its
  `LLM_API_KEY`, created atomically so concurrent session starts agree on it) and
  refuses requests with an `Origin` header; its `claude` child drops only the parent
  session's variables (keeping `CLAUDE_CODE_OAUTH_TOKEN` and
  Bedrock/Vertex settings) plus `ANTHROPIC_API_KEY`. The server pidfile records whether
  the server booted on the observer, so a session joining a running server follows the
  config it actually has.
- **File-scoped context on `Read` (`PreToolUse`).** A new hook, `file-context.py`,
  runs before every `Read` of a source file inside an indexed repository and injects
  what the code graph knows about that file as `additionalContext`: symbols grouped by
  kind with line numbers, cross-file calls, and imports — a map the model gets before
  the territory. Deterministic (`query_facts` filtered to the file; no LLM or embedding
  call), ~100 ms warm against the repo's own dataset, bounded by
  `COGNEE_FILE_CONTEXT_BUDGET` (3 s), and served once per file per session
  (`COGNEE_FILE_CONTEXT_TTL`, 30 min). Never blocks or alters the read. Silent for
  files outside indexed repos, non-code files, sensitive paths (capture deny list), a
  server known down, or an open breaker. `COGNEE_FILE_CONTEXT_SCOPES=code,graph` adds
  up to three knowledge-graph hits about the file (opt-in: it costs a graph search).
  `COGNEE_FILE_CONTEXT=false` turns it off. When the file changed after the repo was
  last indexed, the map carries a note that line numbers may have shifted.

### Changed
- `write_llm_state` accepts an optional `reason` the status line renders in place of
  the default `incorrect_llm_api_key` label.
- `~/.cognee/.env` template documents `COGNEE_LLM_OBSERVER` / `COGNEE_OBSERVER_MODEL`.
- New events: `file_context.{injected,skipped,error}`, `observer.{applied,skipped,
  refused,shim_start_failed,record_failed,error}` (hooks) and
  `observer.{started,stopped,completion,completion_failed,probe,retire,signal,
  handler_exception}` (shim, in `~/.cognee-plugin/observer/observer-events.log`).

### Fixed
- **A hook that crashes is reported instead of failing silently.** Every hook now
  runs through `scripts/hook_runner.py`. Anything that failed before a hook's own
  error handling (an import-time error in `_plugin_common`, an unreadable stdin, an
  unsupported interpreter) exited 1 with no traceback in `hook.log`. For the async
  hooks (prompt, tool and Stop capture, credits refresh) nothing was shown at all,
  and the `|| python` fallback ran the hook a second time. An uncaught exception is
  now written with its traceback to `~/.cognee-plugin/claude-code/hook-crash.log`,
  shown once per hour as a `systemMessage`, and the hook exits 0. An explicit
  `sys.exit(code)` is left as it was. The runner also switches the hook's
  stdin/stdout to UTF-8, since Windows pipes default to the ANSI code page. The
  venv re-exec keeps going through the runner.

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
  `session-context-lookup.py` therefore no longer fans out over the `session`, `trace`, `session_context` and `graph` scopes: The single request is
  `scope=["graph"]`, `HYBRID_COMPLETION`, `only_context=true`, with the session id —
  kept explicit because the server's `auto` scope would add raw session entries next
  to the prompt (or short-circuit the graph on a session hit) and an unpinned type
  lets the router pick `CHUNKS`, which builds no prompt. The item's `text` is injected
  whole under `=== Cognee memory ===` (label `[cognee-memory]`, formerly
  `[graph-snapshot]`); the 1500-character cap is gone, since the context sits in the
  middle of that string and the guidance at its end, so a cut removed exactly what
  memory is for — `top_k` bounds the size server-side. The header reads `Cognee memory: recall N memory` (plus `/ N code` when the lane is armed); `last_recall.json` keeps all five `hits` keys, the retired ones at zero, and `per_scope` lists only the scopes dispatched. The optional
  code-graph lane is unchanged and still runs only on identifier-shaped prompts.
  Against a pre-1.6.0 server the item holds the bare retrieval context and is
  rendered the same way; the session layers are then not injected.
- **PreCompact anchor is the same memory text.** `pre-compact.py` builds its query
  from the session's recent rows (`GET /api/v1/sessions/{id}`) and makes one graph
  recall; the item's `text` — history, context and guidance — is the anchor, uncapped
  (the 300/400-character cuts are gone). When memory has nothing yet (fresh install,
  graph not built) the recent QA and trace rows stand in, as before. The empty-query
  seed recall, which matched nothing by design, is gone.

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

## [1.5.7]

### Fixed
- **Every hook was dead on an install whose plugin root contains a space
  ([#5154](https://github.com/topoteretes/cognee/issues/5154)).** The hook commands
  interpolated `${CLAUDE_PLUGIN_ROOT}` unquoted. Hook commands run through a shell, so
  a root with a space word-split and the interpreter died on a truncated filename —
  `can't open file '/Users/<you>/Library/Application'`. The `|| python` fallback added
  for Windows did not help: both halves split on the same space. The plugin root is not
  ours to choose, it follows the host's config home, and the managed defaults contain a
  space on both platforms (`/Library/Application Support/Claude/org-plugins`,
  `%ProgramFiles%\Claude\org-plugins`), so managed Windows installs were affected
  too — this was never Mac-specific. `PreCompact` was the only event loud enough to
  notice, exiting non-zero so Claude Code refused to compact; the rest are async or
  non-blocking and failed silently, which meant memory capture and recall simply
  stopped with nothing to indicate why. All 20 references are now quoted.
- **The skills and the agent handed the model commands that broke the same way.** The
  37 `${CLAUDE_PLUGIN_ROOT}/scripts/...` invocations across the skills, the recall
  agent and the README are run by the model in Bash, so on such a root none of them
  could start — including the cross-dataset search the prompt hook suggests on every
  answered prompt, which is built at run time from the resolved script path. Quoted
  throughout.

## [1.5.6]

### Added
- **The status bar says when credits are not enough, and where to top up.** Until now a
  cloud tenant that ran out of credits saw nothing: every recall, save and improve came
  back `HTTP 402 Payment Required`, the plugin logged it as a generic `recall_error` and
  moved on, and the credits segment kept showing the last balance it had read — or
  nothing at all on a tenant whose billing overview could not be fetched. Now a 402 from
  any billable route (recall, trace/answer save, `/remember`, improve) is recorded on the
  tenant's credits marker as `payment_required: {op, at}`, and the segment renders it:
  - balance above a dollar but refused: `credits: $2.04 (not enough for recall)` — the
    number stays green, only the refusal is red;
  - a dollar or less left: the whole `credits: $0.61` turns red, followed by a green
    `top up: https://platform.cognee.ai/billing` — the cloud refuses requests before the
    balance reaches zero, so the threshold is a dollar, not zero;
  - refused with no balance reading at all (the platform fetch itself failed): the red
    `credits: not enough for recall`, with the top-up link.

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
  The link is a plain URL rather than an OSC 8 hyperlink escape — terminals linkify it
  themselves, and the host's status line is not known to pass hyperlink escapes through.
- **Search another dataset without switching.** Recall reads only the active dataset,
  so information living in another dataset was invisible unless the user switched —
  a full switch (sync, new Cognee session, repointed launch record) just to look
  something up. Now, on every prompt the server answers, the recall hook appends an
  `Other Cognee datasets you can search` block to the injected context: every other
  dataset the identity can read (read-only ones included), with UUIDs, plus the
  command to search one. It rides along on hits too: graph retrieval is
  nearest-neighbour and returns something from any populated dataset, so "zero
  hits" never happens and only the model can tell whether the recalled context
  answers the user. If the user is recalling something the active dataset did not
  have, Claude offers those datasets with a picker; the chosen one gets a one-off
  **graph-only** search and the answer names its source dataset. The active dataset,
  session and write target are untouched. The same flow is spelled out in the
  `cognee-search` skill and the `cognee-recall` agent (which no longer claims to span all datasets) for when an explicit search comes back empty.
  - `scripts/list-datasets.py [--others]` lists every readable dataset (JSON) with
    the active one marked (`switch-dataset.py --list` still shows only switch
    targets). `list_readable_datasets` is the shared listing both build on.
  - `cognee-search.sh --dataset-id <uuid>` addresses a dataset by UUID (a name only
    resolves among owned datasets). Any dataset other than the active one is forced
    to graph scope with the session id dropped — session history is bound to the
    active dataset — with a note on stderr; the active dataset named by hand keeps
    the full scope.
  - The hint's listing comes from a per-plugin cache
    (`~/.cognee-plugin/claude-code/readable-datasets.json`, keyed by server and identity)
    refreshed at most every `COGNEE_DATASETS_CACHE_TTL` seconds (default 300) and
    only inside what remains of the recall budget, so the prompt path never waits on
    it. `COGNEE_RECALL_DATASET_HINT=off` disables the hint. Every other readable
    dataset is named — nothing ranks them, so the user chooses.
  - New hook events: `recall.dataset_hint`, `datasets.readable_refresh_failed`,
    `datasets.list_failed`.

### Removed
- **The `· switched` status-line tag.** After `/cognee-switch-datasets` the bar appended
  a faint `· switched` after the mode. The dataset name beside it already says which
  dataset the session is on, so the tag added nothing, cluttered the line, and read
  as a state that wanted acting on. Gone; the launch record still carries
  `switched_at` for the hooks.

### Fixed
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

## [1.5.5]

### Fixed
- **The recall header no longer reports buffered writes as saved (SDK-467).** While
  the server was unreachable for two and a half weeks, every prompt's header kept
  reading `saved last turn 1 prompt / 6 trace / 1 answer` — the store hooks
  diverted every trace and answer to the warmup buffer and bumped the same save
  counter as a real write, so a durable outage produced no visible signal at all.
  Buffered writes now have their own counter kinds (`trace_buffered`,
  `answer_buffered`) and the header shows them as their own segment, followed by
  what still waits for replay across every session on the machine and how long
  the oldest entry has waited:

  ```
  Cognee memory: recall 0 session / 0 trace / 0 graph / 0 agent; saved last turn 1 prompt / 0 trace / 0 answer; buffered last turn 6 trace / 1 answer (not saved yet); 7 awaiting replay, oldest 20d
  ```

  Nothing is added when nothing was buffered and nothing awaits
  replay, so the healthy header reads exactly as before. To make the age
  visible, every buffered entry now carries a `_buffered_at` stamp in
  `~/.cognee-plugin/claude-code/bridge/`; like the ambiguous-replay marker it is
  stripped before the entry is sent, so nothing new reaches the server. Entries
  buffered before this release take their file's mtime, a lower bound on their age.
- **A prompt whose recall is skipped because the server is known bad now gets a
  header too.** It used to return nothing — no header, no sign that memory was
  off — and because the save counter was only read on a successful recall, the
  first header after recovery presented weeks of buffered writes as one turn's
  saves. The header now reads `Cognee memory: recall skipped (server unreachable)`
  (or `auth failed` / `server error` / `server not responding`), followed by the saved,
  buffered and awaiting-replay segments, and the counter is read and reset on
  every prompt. The model receives the same line as its context.
- **`cognee-plugin metrics` reports buffered writes apart from saves.** The
  offline rollup added warmup-buffered writes to the saved totals and ignored the
  after-error buffering entirely. It now has a `buffered` section (`trace` /
  `answer`) fed by `store_buffered_warming`, `trace_buffered_after_error` and
  `store_buffered_after_error`, and `saves` counts only what the server received.
- **The recommended "server-first" `curl` 401'd in local mode, which read as a
  server fault (SDK-622).** `cognee-search`'s category-filter and
  ground-truth examples sent the key variable in an `X-Api-Key` header, but in local
  mode that variable is empty: the key is minted into
  `~/.cognee-plugin/api_key.json` and never exported to the shell. The
  authoritative path therefore failed with a misleading 401, and the skill's own
  rule then sent the agent to the `cognee-cli` fallback. Both forms now resolve
  credentials with `eval "$(scripts/cognee-forget.sh env)"` in the same shell
  invocation, and the skill states that a `401` without the resolver proves
  nothing.
- **`cognee-cli` fallbacks read as an equal alternative.** `cognee-search` and
  `cognee-remember` now carry the same explicit rules block: the server is first
  in both modes, and the CLI is a last resort reachable only on a machine holding
  a cognee **source checkout** (in cloud mode the plugin's venv is never built at
  all). A missing CLI is documented as "not a Cognee fault to report" — say the
  server is unreachable and show `scripts/cognee-doctor.sh` instead, and never
  report a write as saved when neither path persisted it.
- **`cognee-switch-datasets` pointed at a slash command that does not exist.**
  Error code 2 told the agent to run `/cognee-memory:cognee-doctor`; the plugin
  ships no doctor skill. It now names `scripts/cognee-doctor.sh` — as
  `cognee-forget` already did — and mentions `--session-key <host session id>`
  for directories shared by several launches.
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

## [1.5.4]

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
  `host_python_too_old_for_venv` to `~/.cognee-plugin/claude-code/hook.log`, prints the interpreter path and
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
    12s) is the deadline every scope gets. With the scopes concurrent, a
    per-scope timeout and a whole-recall budget bounded the same interval, so
    `COGNEE_RECALL_TIMEOUT` is no longer read by this hook (it still bounds the
    explicit `cognee-search` path). `recall_budget_exceeded` fires only when
    the budget is too small for any request at all.
  - A refused connection or a 401/403 no longer cuts the fan-out short (every
    request is already in flight and fails in the same round trip); it is still
    recorded as one verdict per prompt, never one per scope.
  - `per_scope` in the `context_lookup_*` events keeps its canonical order and
    per-scope `elapsed_ms`, which now overlap rather than add up.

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

## [1.5.3]

### Fixed
- **One improve per trigger, and no improve at all on the idle watcher's way
  out.** Three things multiplied improve submits — and every submit is
  recorded by the server as an improve operation, whether or not it did any
  work:
  - The idle watcher ran a last "shutdown" improve when it was stopped by the
    SessionEnd hook, whenever anything had happened since its previous improve
    (after a Stop hook: always). The SessionEnd sync that stops it spawns the
    session's final improve itself, and the exit watcher spawns the same worker
    when the host dies without a SessionEnd, so the flush only ever collided
    with the final sync. Removed; `shutdown_trigger` / `shutdown_bridge_*` events
    are gone.
  - A busy answer from the server (its per-session improve lock held by another
    run) was re-submitted every 15 s for up to ten minutes, and the final sync
    then retried that whole loop three times. In one local log that was 13,915
    busy re-submits against 1,819 real improves, and one session accumulated
    ~640 submits over three days with no successful bridge. Repeated and
    parallel improves are safe server-side — every stage is guarded by a
    per-session watermark or dedups by content hash — so waiting on the lock
    bought nothing: the in-flight run persists everything above the watermark
    and the next trigger covers the rest. A busy answer is now reported and
    left alone. The final sync logs it as `sync_bridge_deferred_busy` and no
    longer counts it as incomplete, so its strict retries fire only for
    transport failures, timed-out submits and undelivered warmup entries.
    `COGNEE_IMPROVE_BUSY_DEADLINE` and `COGNEE_IMPROVE_BUSY_RETRY_INTERVAL` are
    gone.
  - The plugin's own machine-wide per-session improve lock (`improve-locks/`),
    which existed only to pre-empt that busy loop, is removed with it; the
    `improve_lock_*` / `improve_skipped_concurrent` events are gone and the
    state sweep removes the leftover directory.
- **A failed improve now arms the cooldown too.** Only a success used to write
  the per-session improve state, so a server that was busy, slow or down was
  re-submitted after every 60-second pause. Any attempt that does not land
  (busy, timed out, unreachable, HTTP error) stamps `last_failed_at`, and the
  idle/auto triggers honour it as a `backoff` for `COGNEE_IMPROVE_COOLDOWN`
  seconds. The session-end, manual and dataset-switch syncs still always run.

- **A failed idle improve no longer disables the watcher for the rest of the
  session.** The idle watcher used to set a process-local flag after one
  failed attempt and keep polling without ever improving again, while its
  liveness stopped the next prompt from respawning it. It now exits after one
  attempt, landed or not (`bridge_done` / `bridge_failed`), so the next prompt
  respawns it and the failure backoff decides when it tries again.
  `bridge_disabled_after_failure` is gone.

### Changed
- **Pipeline-status polling after an improve submit is gone.** It was
  observability only (it never changed the outcome) and cost one
  `GET /datasets/status` every 3 s for up to ten minutes per improve.
  `COGNEE_IMPROVE_POLL_DEADLINE` and `_plugin_common.wait_for_cognify` are
  removed; the remember path keeps its own bounded poll.
- **One default for the improve submit timeout.** `COGNEE_IMPROVE_SUBMIT_TIMEOUT`
  now has a single source of truth (`IMPROVE_SUBMIT_TIMEOUT_DEFAULT_SECONDS`,
  420 s) instead of an import-time environment default, a function fallback and
  a README value that disagreed.
- `run_session_improve` is replaced by `run_session_improve_detailed`, which
  returns `{"ok", "reason", "error"}` with `reason` one of `busy`,
  `unreachable`, `incomplete_drain` or `failed`, so callers can tell "someone
  else is bridging" from "nothing was bridged".

## [1.5.2]

### Changed
- **Per-prompt recall waits long enough for growing graphs.** The defaults
  for `COGNEE_RECALL_TIMEOUT` (per scope) and `COGNEE_RECALL_BUDGET` (whole
  hook) go from 2.5s/4s to 10s/12s. Graph search time grows with the dataset
  and with the round trip to a remote (cloud) server, and a scope that
  overruns its timeout is recorded as zero hits, so the old caps could
  silently drop graph memory from recall once a graph got large.
  Both values remain overridable via the environment or `~/.cognee/.env`. The
  cheap scopes are unaffected, so a fast prompt is not slower; only a slow
  graph query is now allowed to complete instead of being discarded.

## [1.5.1]

### Removed
- **The in-process "local SDK" execution path is gone.** Every hook is now an
  HTTP client to the Cognee server (the one the plugin boots on localhost, or a
  remote one via `COGNEE_BASE_URL`); no hook imports `cognee` any more. The
  path had been unreachable for the per-prompt hooks since endpoint resolution
  started defaulting to the local server URL, but two places still executed
  cognee in-process against the local server's own database files from a
  second process: PreCompact ran the unbounded SDK `setup()` and read the
  session cache through the session manager, and the empty-recall
  embedding-dimension probe opened the local LanceDB directly. Deleted:
  `config.ensure_identity` / `_ensure_identity_via_sdk` /
  `_ensure_local_databases` / `ensure_dataset_ready` /
  `improve_session_local` / `is_local_mode`, `_plugin_common.resolve_user`,
  `sync_lock`, the embedding-dimension probe
  (`bounded_dim_mismatch_hint` and helpers), the `local_sdk` runtime mode,
  and the SDK branches in `store-to-session`, `store-user-prompt`,
  `session-context-lookup`, `session-start`, `idle-watcher`,
  `sync-session-to-graph` and `pre-compact`. Their log events
  (`resolve_user_failed`, `trace_fallback_*`, `sync_lock_*`,
  `precompact_direct_fetch_error`, `precompact_*_dump_failed`,
  `prompt_prepare_warning`, `context_lookup_dim_mismatch`,
  `dim_check_error`, `improve_local_unsupported`,
  `default_user_resolve_failed`, `bridge_skipped_lock_busy`,
  `sync_lock_import_error`, `sync_skipped_lock_busy`) are retired.

### Changed
- **PreCompact builds its anchor over HTTP.** It now resolves the endpoint like
  every other hook (`resolve_runtime_mode`), recalls through `/api/v1/recall`,
  and, when the empty-query seed recall returns nothing, reads the recent QA
  and trace rows from `GET /api/v1/sessions/{id}` instead of the in-process
  session manager. Against a remote server this is the first time the anchor
  is produced at all: the old direct read only worked when the plugin had
  booted the server under the same HOME. New events:
  `precompact_server_unusable` (skipped because the server is known down),
  `auto_improve_skipped_no_auth`, `sync_skipped_no_auth` and
  `idle-watcher:bridge_skipped_no_auth` (an improve had no server credentials
  to submit with; previously these fell through to the local SDK path).

## [1.5.0]

### Added
- **Plugin identity: the plugin can now run as its own cognee agent sub-user.**
  Cognee servers that expose `POST /api/v1/integrations/plugins/claude-code/provision`
  mint a dedicated agent identity (sub-user + labeled API key) per plugin, so the
  dashboard attributes sessions, traces, and datasets to *this plugin* instead of
  the shared principal key. The provisioned key is cached per service URL at
  `~/.cognee-plugin/claude-code/agent_key.json` and outranks the env/cached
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
  - `cognee-doctor` reports the new key source as **Plugin identity**.
- **Shared agent memory (default): one memory across all of your plugin
  agents.** A plugin identity is its own user, and cognee's grants flow
  child→parent only — left alone, per-plugin identities would silo memory
  (Claude Code could not recall what Codex stored). Session start now wires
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
  - `cognee-doctor` shows **Memory Sharing** (`shared (role: cognee-agent)` /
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

### Changed
- Native plugin connection types replace the generic API type.
- Identity provisioning requires `COGNEE_PLUGIN_IDENTITY=true` in `~/.cognee/.env`.
  `false` explicitly disables cached identities; there is no config.json setting.
- Safe identity provisioning requires an SDK exposing the `create_only` parameter.

## [1.4.4]

### Fixed
- **The improve cooldown now actually works.** `COGNEE_IMPROVE_COOLDOWN` (600 s)
  was kept as a variable inside the idle-watcher process, and that process
  exits after every bridge and is respawned on the next prompt with the
  variable reset to zero — so since 2026-05-07 the cooldown gated nothing and
  a server-side improve ran after essentially every prompt followed by a
  minute of quiet (one real log: 62 improves on a single session). The last
  successful improve is now recorded per session on disk
  (`~/.cognee-plugin/claude-code/improve-state/<sha1(session)>.json`, written by the improve functions
  themselves on a confirmed submit), and both automatic triggers — the idle
  watcher and the every-`COGNEE_AUTO_IMPROVE_EVERY`-entries fire — consult it:
  no automatic improve runs inside the cooldown, and none runs at all until a
  new prompt, tool call or answer has been stored since the last one. A
  throttled watcher keeps polling instead of exiting, so a quiet stretch that
  outlasts the cooldown still gets exactly one bridge. The session-end final
  sync, `/cognee-memory:cognee-sync` and the dataset-switch sync always run.
- `COGNEE_AUTO_IMPROVE_EVERY=0` now disables the every-N trigger, as the
  README always claimed; it used to fall back to the default of 150.
- The watcher's shutdown bridge (SIGTERM from the SessionEnd sync) now runs
  only when activity is newer than the last recorded improve, instead of
  always — it used to double the final sync.

### Removed
- **The legacy full-document bridges.** Any 404/405/422 from
  `/api/v1/improve` used to mark the server "improve-unsupported" for 24 hours
  and switch every sync to re-posting the whole accumulated session — every
  prompt, answer and raw tool output — through `/remember` for a complete
  re-cognify, per sync. The local-SDK path had a sibling fallback on
  `TypeError`. Both are gone, along with the `improve-unsupported.json`
  marker, the per-session qa/trace text mirror in the bridge buffer, and the
  `COGNEE_BRIDGE_POLL_DEADLINE` / `COGNEE_BRIDGE_SUBMIT_TIMEOUT` knobs. A
  server without session-aware improve is now logged as `improve_unsupported`
  and the session is reported as not synced.

## [1.4.3]

### Fixed
- **Local mode: configured backend providers now get their drivers installed
  (#232).** The self-managed install ran a bare `cognee==<pin>`, which carries
  no Postgres/Neo4j/Ollama/fastembed drivers, so pointing the plugin at any
  non-default backend (`DB_PROVIDER=postgres`, `VECTOR_DB_PROVIDER=pgvector`,
  `GRAPH_DATABASE_PROVIDER=neo4j`, `EMBEDDING_PROVIDER=fastembed`,
  `LLM_PROVIDER=ollama`) crashed the spawned server on its first use of that
  backend. The install now detects the configured providers from the same env
  vars cognee's own config classes read — exports and `~/.cognee/.env` alike —
  and installs exactly the matching cognee extras. Continues @GrowDev1's work
  in #271.
- **A backend configured after the venv was built no longer stays broken.**
  The at-pin install skip checked only the cognee version, so the drivers for
  a provider configured later never arrived — the pin was satisfied and the
  install never re-ran. The skip now also probes the venv for the required
  drivers and falls through to the install only when one is missing; a bare
  install done by another plugin sharing the venv can no longer strand a
  configured backend either.

### Changed
- The `~/.cognee/.env` template now lists the backend provider variables, so a
  local Postgres/Neo4j/Ollama/fastembed setup is discoverable in the same file
  that already holds the LLM key.

## [1.4.2]

### Fixed
- **Recall no longer reports an error for a graph that simply doesn't exist yet.**
  A dataset nobody has cognified yet has no graph, and the server answers the
  graph recall scope with 404 until the first sync lands — on a fresh install
  that is every prompt of the first session. That expected answer was logged as
  `recall_error` and counted against connection health alongside real failures.
  It is now logged as `recall_graph_not_built` (debug, not error) and kept out
  of the health accounting, so genuine failures stay visible.
- **The pending-prompt buffer no longer leaves an empty file behind per session.**
  Consuming the last buffered prompt wrote `{}` back instead of removing the
  file, so `pending/` collected one 2-byte husk per session forever. The buffer
  file is now deleted when its last entry is consumed, and the session-start
  sweep clears the husks older versions already left.
- **Cloud: creating a dataset through the API no longer fails on a redirect.**
  Cloud tenants answer `POST /api/v1/datasets` with a 307 to the trailing-slash
  path, and the stdlib HTTP client will not replay a POST body across a 307, so
  ensuring the target dataset (setup, and switching datasets mid-session) failed
  against cloud with a redirect status. The client now posts to
  `/api/v1/datasets/` directly.
- **Status line: a stale red ✕ now heals itself while you are idle.** Recovery
  from a recorded failure verdict (`unreachable`, `server_error`,
  `not_responding`, `auth_failed`) was prompt-driven: nothing re-checked the
  shared marker until a hook ran, so a server that came back while the terminal
  sat idle kept a red glyph on the bar for up to the 30-minute fade — long
  enough to tempt a needless restart. The session-long exit watcher now
  re-probes about once a minute (`COGNEE_CONN_REPROBE_INTERVAL`) while, and
  only while, the marker holds a failure state for this session's own
  `base_url`, and writes `ready` on success. Only a positive verdict is ever
  written — timeouts stay no-verdict, so this can clear a wrong red but never
  paint one — and `auth_failed` clears only on an authenticated success, since
  `/health` answering 200 says nothing about the key.

## [1.4.1]

### Changed
- **Status line: memory hits in plain words, plus a per-session total.** The
  `recall 4s/5t/0g/1a · saved 2p/41t/2a` strip is replaced by
  `5 memory hits · 12/40 turns had hits this session` — how many memories this
  turn's lookup injected — with `(3 from past sessions)` for the graph passages
  that came from an earlier session or a remembered document, i.e. what this
  conversation alone could not have supplied — then (faint) on how many of this
  session's prompts memory fired at all. A session with no hit yet reads `memory warming up
  (7 turns)` rather than `0/7`. The running total is accumulated by
  `session-context-lookup.py` in the per-session marker
  (`recall/<session>.json`, `session_totals`), so it costs no extra call, resets
  on `/clear` and continues across `--resume`. `COGNEE_STATUSLINE_COUNTS=full`
  restores the per-scope diagnostic strip; `false` still hides the segment.

## [1.4.0]

### Added
- **Switch datasets mid-session: `/cognee-memory:cognee-switch-datasets`.** Lists the
  datasets you can write to (owned by the principal behind your API key — `GET
  /api/v1/datasets` returns everything readable, so read-only ones are filtered out
  and counted), lets you pick one, and moves the launch: the current session is
  synced into its dataset first (`sync-session-to-graph.py --strict`; the switch
  aborts if that fails, `--force` to proceed anyway), a **new** Cognee session is
  registered on the target dataset under a fresh connection handle, and only then
  is the old handle released — so a local agent-mode server never drops to zero
  connections. Backed by `scripts/switch-dataset.py` (`--list [--json]`, `<name>
  [--force] [--json]`, `--session-key`).

- **`cognee-forget` skill — user-directed deletion of memory.** "Forget what we
  talked about tennis" now has a first-class flow: the agent syncs the live
  session (so unsynced content becomes a deletable document), lists the plugin
  dataset, judges candidate documents by their raw content, confirms with the
  user, and deletes each match via `POST /api/v1/forget`. Documents from the
  same session are treated as a group — deleting one while keeping its siblings
  would leave the topic recallable.
- **`scripts/cognee-forget.sh`** — the skill's server access. Subcommands
  (`sync`, `datasets`, `data`, `raw`, `forget`, `env`) each resolve credentials
  per invocation the same way the other wrappers do (shell env →
  `~/.cognee/.env` → the auto-minted local `api_key.json`), because exported
  variables don't survive across the agent's separate Bash calls. Every API
  command appends a final `HTTP <status>` line; with no key resolvable the
  helper exits 2 with guidance instead of sending a request that can only 401.
  The helper deliberately supports single-document deletion only — dataset-wide
  and `everything` scopes stay behind an explicit-user-request warning in the
  skill. Ids are validated as UUIDs and the request body is built with `json.dumps` rather than string interpolation, so a crafted id cannot redirect the request to another endpoint or append body fields — an injected `everything: true` would have deleted every dataset the user owns.
- **Mock-server forget surface + e2e tests.** `MockCogneeServer` now serves
  `GET /api/v1/datasets`, `GET /datasets/<id>/data`, `GET .../raw`, and
  `POST /api/v1/forget`; `tests/e2e/test_forget_script.py` runs the wrapper as
  a subprocess against it (credential resolution incl. the `api_key.json`
  fallback and the exit-2 path, payload shape, status trailer, 404 pass-through).

- **Code graph.** Repositories can be indexed into cognee's deterministic,
  enola-backed code graph (symbols, calls, imports, endpoints, dependencies)
  and queried from the plugin — with **no LLM or embedding calls** on either
  side. Requires a cognee server >= 1.5.3.
  - **Automatic indexing**: opening a session inside a git repository indexes
    it in the background at session start (never blocking the first prompt)
    and refreshes an already-indexed repo whose tree changed. New repos are
    auto-indexed only against a *local* server, where the code stays on the
    machine; a remote server needs `COGNEE_CODE_AUTOINDEX=always` or an explicit
    index. Non-git directories, repos with no source files, and repos over 3000
    source files are skipped (explicit indexing has no cap).
  - **Freshness**: the Stop hook re-submits an indexed repo when a turn changed
    its working tree, detected by a git fingerprint (HEAD, dirty set, tracked
    diff, untracked stats). Failures keep the fingerprint — the edits stay
    pending — behind an escalating backoff (30s → 15min cap) so an unresolved
    failure cannot re-submit once per turn forever; a new session always gets
    one attempt.
  - **Auto-recall code lane**: prompts naming an identifier-shaped token
    (`process_payment`, `UserService`, `billing/api.py`) inside an indexed repo
    get code facts injected under `=== Code graph facts ===`. The lane is
    additive to the semantic scopes, gated syntactically, and contributes
    nothing when it misses — conversational prompts are unchanged.
  - **Explicit tools**: `cognee-index-repo.sh <path-or-git-url>`,
    `cognee-search.sh "<seed>" --code [--code-query '<json>']` (operations:
    `query_facts`, `explore`, `traverse`, `find_path`, `impact_analysis`,
    `delta`), `cognee-remember.sh --file <path>` (uploads under the real
    filename so code routes as code, not prose), and a new `cognee-code` skill.
- One dataset per indexed repository, `codebase-<repo>-<digest>`. The path
  digest is load-bearing: same-basename checkouts sharing a dataset would share
  a graph database, where cognee's repo-scoped stale-node sweep would let each
  re-index delete the other's nodes. `--code` searches resolve the dataset from
  the current checkout.

### Fixed
- **cognee-search SKILL.md no longer claims searches span all authorized
  datasets.** The wrapper has always scoped recall to the plugin dataset
  (`COGNEE_PLUGIN_DATASET`, default `agent_sessions`); the doc now says so, and
  the raw `curl` examples send `datasets` explicitly so following them doesn't
  search every readable dataset.

### Changed
- **Pinned cognee bumped to 1.5.3** (`_PINNED_COGNEE_VERSION` in
  `session-start.py`). 1.5.3 carries the session-invalidation work the forget
  skill depends on: deleting a document now also removes
  the session Q&A turns whose answers cited the deleted graph elements, the
  feedback and distilled guidance descending from them, and clamps the persist
  watermark to the surviving entry count so post-delete turns are not silently
  skipped by the next sync. Dataset-level deletes drop every session attributed
  to the dataset. The plugin always installs the exact pin so the server's
  lifespan migrations run on a known-good release.

  Documented core limit, reflected in the skill: agent **trace** entries carry
  no graph-element ids and are not matched, so trace content is not invalidated
  by a document delete and a later sync can re-persist it as new trace
  documents. The skill states this rather than promising the session cache is
  clean.

- **The active dataset now lives in the launch record**
  (`~/.cognee-plugin/claude-code/sessions/<host id>.json`), seeded at SessionStart
  from `COGNEE_PLUGIN_DATASET`/default. `config.get_dataset`, `load_resolved`, the
  `cognee-search.sh`/`cognee-remember.sh` wrappers, the idle and exit watchers and
  the status line all read it, so a switch is followed everywhere and survives
  `--resume`. A switched record beats an exported `COGNEE_SESSION_ID`.
- **Status line** shows the launch's recorded dataset and a faint `· switched` tag
  once it differs from the launch-time one.
- **Final sync covers every session the launch touched.** The record keeps a
  `touched` list of `{session_id, dataset, conn_uuid}` triples; the SessionEnd /
  exit-watcher sync bridges each pair (current last) and releases every handle, so a
  write that raced a switch is never lost.
- `sync-session-to-graph.py --strict` exits non-zero on an incomplete bridge.

- **Pinned cognee version is now `1.5.3`** (was `1.5.0`) — the release that
  opened `content_type="code"` on `/api/v1/remember` and the `code` recall
  scope. Installed into the managed venv on next session start.
- The freshness model is documented as a property of where the server runs:
  a local server reflects the working tree (uncommitted changes included); a
  cloud server reflects the last *pushed* commit, since its clone cannot see
  local edits.

## [1.3.3]

### Fixed
- **A replayed write can no longer duplicate a turn the server already holds.**
  The v1.3.2 failure buffering treated every retryable error the same, but a
  write that *times out* (or dies on a gateway 500/502/504) may still have
  committed server-side — and `/remember/entry` has no idempotency: every
  accepted write creates and embeds a fresh entry, so replaying a committed
  write stored the same content twice and fed the duplicate to the next
  improve. Failures are now classified at the buffering point
  (`write_outcome_ambiguous`): connection-refused/DNS failures and 503s
  provably never reached the cache and replay blind as before, while
  ambiguous outcomes are marked in the buffer and verified by the drain —
  one `GET /api/v1/sessions/{id}` per drain (only when an ambiguous entry is
  actually pending) supplies the server's recent QA/trace tails, and an entry
  whose content is already there is consumed without being re-sent (reported
  as `deduped` in the `warmup_drained` event). A failed verification read
  degrades to the old replay-everything behavior: a rare duplicate beats a
  lost turn. Also corrected two comments that claimed `/remember/entry`
  writes are "deduped server-side" — they never were; the single-drainer
  lock and this verify pass are the real guards.

### Changed
- **Pinned cognee version is now `1.5.0`** (was `1.4.2`). The plugin installs
  this into its own managed venv on session start, so existing installs pick it
  up on the next session; the local server's lifespan migrations handle any
  database upgrades on first start. Cognee 1.5.0 is a minor release with no
  user-facing breaking changes — it hardens large-scale dataset migrations,
  improves Ladybug graph-adapter reliability and performance, and adds
  `LLM_TEMPERATURE`/`LLM_SEED` plumbing. No plugin-side behavior changes.

## [1.3.2]

### Fixed
- **A turn captured while the server is down is no longer lost.** Writes were
  buffered to the warmup spillway only when `server_usable()` already reported
  False. That check relies on a ready marker with a 30s TTL, so a server dying
  inside that window left it returning True: the write was attempted for real,
  it raised, and the `except` branch only logged `stop_store_error` — the entry
  was buffered nowhere and the turn was gone. Both the Stop (QA) and PostToolUse
  (trace) paths now buffer on failure and replay when the server returns.

  Failures that cannot succeed on replay are *not* buffered. A 4xx is dropped
  with `"buffered": false` in the log, because the drain stops at the first entry
  it cannot send and only removes what it drained — a permanently rejected entry
  would sit at the head of the queue and block everything behind it. Transport
  failures and 5xx are retried; new events: `store_buffered_after_error`,
  `trace_buffered_after_error`.

### Known issues
- **The PreCompact anchor is empty in server mode.** `pre-compact.py` now recalls
  over HTTP, but its seed recall deliberately sends an empty query (there is no
  user question at compaction time) and the server matches nothing on one, so no
  session or trace entries come back and no anchor is printed. Per-prompt recall
  is unaffected — this costs the summary carried across a compaction, not memory
  itself. The fix is server-side.

## [1.3.1]

### Fixed
- **Boot points no longer mistake a busy server for an absent one.** The boot
  decision previously rested on a single 2s `/health` probe, so a server busy
  cognifying could miss the deadline, be declared absent, and have the venv
  upgraded and migrations run underneath it while it still held the graph
  store's file lock (2026-08-13 incident). Server presence is now judged from
  three evidence sources — the classified HTTP probe, the bare TCP handshake
  (a busy server still accepts it; a dead one refuses), and a server pidfile
  written at uvicorn spawn — and only a positively-absent verdict (refused
  port, no live server pid, confirmed by a delayed re-probe) licenses
  installing or booting. The verdict and its evidence are recorded on every
  `endpoint_mode_selected` decision, the license is re-verified after the
  (minutes-long) install and again under the boot lock, and a spawned server
  that dies before becoming healthy (e.g. lost port-bind race) is detected
  instead of being waited out.

## [1.3.0]

### Added
- **`COGNEE_BACKEND` per-terminal mode switch.** `~/.cognee/.env` may now hold
  the cloud vars (`COGNEE_BASE_URL`, `COGNEE_API_KEY`) *and* the local vars
  (`LLM_API_KEY`, …) together; with nothing exported, cloud wins as before.
  `export COGNEE_BACKEND=local` (or `=cloud`) flips a single terminal — the
  shared name switches both the Claude Code and Codex plugins at once, while
  `COGNEE_CLAUDE_BACKEND` targets this plugin only and beats the shared name.
- **Forced cloud is pinned, and misconfiguration is surfaced.** With
  `COGNEE_BACKEND=cloud` but no `COGNEE_BASE_URL`, the plugin no longer
  silently falls back to local (no local server boot, no venv build); the
  status line shows `✕ (missing_cognee_base_url)` and `cognee doctor`'s mode
  row explains what forced the decision and what is missing.

### Fixed
- **`COGNEE_CLAUDE_BACKEND=local` now holds on the HTTP hot paths.** The
  switch used to clear the cloud URL only in `load_config()`'s view, while
  recall/remember read `COGNEE_BASE_URL` from the environment — where the env
  file had already injected the cloud URL — so those calls still went to the
  cloud. A forced-local switch now scrubs `COGNEE_BASE_URL`/`COGNEE_API_KEY`
  from the process environment itself (with empty strings, so re-running the
  loader in child processes cannot re-inject the file's values).
- `COGNEE_CODEX_BACKEND` no longer flips this plugin: an export targeting the
  Codex plugin used to switch Claude Code's backend too.

## [1.2.6]

### Changed
- **Pinned cognee version is now `1.4.2`** (was `1.4.0`). The plugin installs
  this into its own managed venv on session start, so existing installs pick it
  up on the next session. No plugin-side behavior changes: cognee 1.4.1+ resolves
  an *omitted* session id to a per-dataset default (`default_session_<dataset_id>`),
  but the plugin always sends its explicit per-conversation session id, which
  passes through unchanged.

## [1.2.5]

### Added
- **Cloud credits in the status bar.** Cloud sessions now show the
  connected tenant's balance right after the mode — `credits: $14.23` in
  green, red once negative (a negative balance is real unfunded spend, the
  one state that must not hide) — followed by the approximate cost of the
  last memory operation, e.g. `· last turn ~$0.04`. Motivated by an incident
  where a tenant overshot its budget by ~$159 through the integration path
  with no client-side visibility at any point.
  - **Costs appear when the turn finishes, not one prompt later.** A dedicated
    hook (`credits-refresh.py`, async on `Stop` AND `StopFailure` — errored
    turns spend real money too) diffs the tenant's spend counter against the
    turn-start baseline and attributes the delta as `turn`; explicit
    `remember` and `improve` operations are attributed at their own
    completion points. Costs carry a `~` on purpose: the cloud aggregates
    spend asynchronously and concurrent operations overlap, so the delta is
    an attribution, not an invoice. Most conversational turns genuinely cost
    ~$0 — recall runs with `only_context=true` (no LLM completion) — so the
    label typically moves on improve/remember, while the balance refreshes
    every turn.
  - **Multi-tenant correct.** The balance comes from the platform API's
    per-tenant spend records (`/api/v1/billing/credits/overview` on
    `COGNEE_PLATFORM_API_URL`, default `https://api.aws.cognee.ai` — the
    tenant data plane has no billing routes), selected by the tenant id the
    `connections/me` lookup already returns (zero extra calls). The marker
    (`credits.json`) is a map keyed by tenant id, so several terminals
    connected to different tenants each display their own balance, and one
    tenant's spend can never be misattributed to another's turn. Entries are
    written atomically under a lock (per-pid staging files), so concurrent
    refreshes can't tear the file or drop each other's tenants.
  - The status-line renderer stays pure-local (reads only the marker, 15-min
    staleness TTL). Strictly the connected tenant's budget or nothing: the
    segment hides entirely for local servers (no credits concept) and
    whenever the connected tenant cannot be determined — never another
    workspace's number, never the all-tenants aggregate. Refresh cadence: per turn (prompt + turn end)
    plus a session-long background poll (`COGNEE_CREDITS_CHECK_INTERVAL`,
    300s), so the balance stays fresh through long idle stretches. Opt
    out with `COGNEE_STATUSLINE_CREDITS=off`.

## [1.2.4]

### Fixed
- **The "update available" nudge now clears in the same session the update is
  applied in.** The v1.1.1 fix compared the marker against the *running* plugin
  version, but installs are version-pinned directories: after `/plugin update`
  the old copy keeps rendering the status line until a restart re-points it, so
  the running version never moved and the nudge survived the whole session.
  Both surfaces (status-line segment and SessionStart message) now also consult
  Claude Code's install registry (`~/.claude/plugins/installed_plugins.json`),
  which is rewritten the moment an update lands: once it records a version at or
  past the marker's `latest_version`, the nudge is suppressed — the status line
  clears on its next refresh (~2s), no restart needed. A missing or malformed
  registry changes nothing (previous behaviour). The Codex plugin is unaffected:
  it updates in place, so its existing running-version guard already clears
  mid-session.

## [1.2.3]

### Fixed
- **False `✕ (unreachable)` in the status line.** Probe and recall
  timeouts were classified as "unreachable" and persisted into the shared
  connection state, so a busy-but-healthy server randomly turned the bar red
  and skipped recall — in both local and cloud mode. Timeouts are now a
  no-verdict: transport failures are classified (connection refused / DNS →
  `unreachable`; timeout → keep prior state), and `unreachable` is only ever
  written on positive absence.
  - The recall attempt itself is now the health probe: a successful scope call
    marks ready, a refused connection marks `unreachable`, a 401/403 marks
    `auth_failed` (detected from the real request, remaining scopes skipped),
    and all-5xx marks `server_error`. The synthetic pre-recall probe survives
    only as a re-entry check while the marker holds a failure state.
  - The recall circuit breaker is keyed by `base_url` (cloud failures no
    longer red a local bar, and vice versa), counts failures in a sliding
    window instead of forever, re-arms half-open after cooldown, never counts
    timeouts, and the status line renders its real trip reason.
  - The renderer shows a red ✕ only for fresh, definitive failures (30 min
    TTL); stale or ambiguous state renders no glyph.
  - Breaker state writes use tmp + atomic replace so readers never see a torn
    file.

### Added
- **`✕ (not_responding)` status** — distinct from `unreachable`: the server
  accepts connections but hasn't answered for N consecutive timeout-only
  prompts (default 3, `COGNEE_SLOW_STREAK_THRESHOLD`; streak window
  `COGNEE_SLOW_STREAK_WINDOW`, 600s). A single slow response never triggers
  it. Lifted back to `●` by the next successful probe or recall.

## [1.2.2]

### Fixed
- **Prompts no longer stall 10–30s replaying the warmup buffer** (#298). The
  ready marker (30s TTL) is only refreshed on the prompt path, so during any
  long agent turn it expired while the server was healthy; every tool trace
  then piled into the warmup buffer, and the next prompt's lookup hook —
  reading TTL expiry as "the server just came up" — synchronously replayed the
  whole backlog (N sequential `/remember/entry` calls, ~1s each, no deadline)
  before recall even started. Users paid a 10–30s frozen prompt after every
  long turn, often ending in a hook timeout that also discarded the recall
  context. Three moves, per the excellent analysis in #298:
  - **The buffer stops filling against a healthy server.** The per-tool-call
    store hook now uses `server_usable()`: on a stale marker it makes one
    bounded 1s `/health` probe and re-marks ready on success, keeping the
    marker fresh for the whole turn. It buffers only when the server is
    actually unreachable, and a failed probe is memoized for 10s so a real
    outage costs one probe per window, not one per tool call.
  - **The drain is off the keystroke path.** `session-context-lookup.py` never
    replays the buffer anymore; `store-user-prompt.py` — the async sibling on
    the same UserPromptSubmit event — drains instead, after its fast
    bookkeeping, so nothing user-visible waits on it. Entries buffered at the
    tail of a turn may land one turn later; that is the accepted trade for
    never stalling the prompt.
  - **The drain itself is time-boxed.** An overall budget
    (`COGNEE_DRAIN_BUDGET`, 20s; the detached SessionEnd/idle sync uses
    `COGNEE_DRAIN_BUDGET_FINAL`, 120s) stops the replay with the unreplayed
    tail preserved, and each entry's socket timeout is clamped to the budget
    remaining so one hung call cannot eat it all.
- **A poisoned session backlog can no longer be retried forever** (#298). One
  real incident had a SessionEnd worker grinding against a server that 503'd
  every write for 6.5 hours. Consecutive HTTP-status drain failures now back
  the session off exponentially (60s doubling, capped at 1h, logged as
  `warmup_drain_backoff`), skipped before any network I/O; progress resets the
  streak. Network errors deliberately don't count — the readiness gates
  already cover a down server, and backing off on them would delay recovery
  after a restart.

## [1.2.1]

### Fixed
- **One graph search per prompt, not two.** The per-prompt recall hook queried
  both `graph_context` and `graph` as separate scopes — a design from when
  `graph_context` was a cheap lookup of the distilled `improve()` snapshot. On
  cognee ≥ 1.4 the server aliases `graph_context` to `graph` (with a deprecation
  warning), so the pair silently ran the *same* full graph retrieval twice per
  prompt: once auto-routed to GRAPH_COMPLETION, once as the explicit
  HYBRID_COMPLETION. The two scopes are now folded into a single `graph` scope
  using HYBRID_COMPLETION, halving the most expensive part of every recall and
  removing the server-side deprecation warning. Results from the `graph` scope
  are still bucketed under the historical `graph_context` label, so the status
  line counters, `last_recall.json`, and the `g` count render unchanged.
- **Recall scopes run cheap-first, so agent guidance is never starved.** The
  scope order was session → trace → graph_context → graph → session_context;
  with both graph searches routinely consuming their full 2.5s timeout, the
  4-second recall budget was exhausted before `session_context` — standing agent
  guidance, ~50ms when it runs — ever fired, and it was silently skipped on
  every degraded prompt. The order is now session → trace → session_context →
  graph, so the only call that can eat a whole timeout runs last, against
  whatever budget remains.
- **Per-scope timeouts are clamped to the remaining recall budget.** The budget
  deadline was only checked *between* scopes, so a scope dispatched just before
  it could run a full `COGNEE_RECALL_TIMEOUT` past it — two slow scopes pushed a
  "4-second" recall to 5–7s of keystroke-to-answer latency, mathematically
  guaranteeing a `recall_budget_exceeded` event. Each call now gets
  `min(recall_timeout, budget remaining)`, and a scope with less than 0.2s of
  budget left is skipped outright instead of being dispatched with a doomed
  deadline. The budget is a hard ceiling now; `recall_budget_exceeded` only
  fires when the budget was genuinely spent on useful work.

## [1.2.0]

### Added
- **One-time configuration via `~/.cognee/.env`.** API keys and URLs
  (`COGNEE_BASE_URL`, `COGNEE_API_KEY`, `LLM_API_KEY`, and every other env var the
  plugin reads) no longer need to be exported in each shell: values placed in
  `~/.cognee/.env` — the durable cognee home shared with the Codex plugin — are
  injected into the environment at process start with setdefault semantics, so a
  real shell export still wins per terminal, and spawned processes (local server,
  watchers) inherit them unchanged. The file accepts pasted `export KEY=value`
  lines, is created with a commented template (mode `0600`) on first session
  start, and its location can be overridden with `COGNEE_ENV_FILE`. `doctor.py`
  gained an **Env File** row showing which keys the file defines (names only,
  never values) and which are overridden by shell exports. The parser tolerates
  Windows-written files: a UTF-8 BOM (PowerShell 5.1) is stripped, UTF-16 (a PS5
  `>` redirect) is decoded, and CRLF line endings are handled — so copy/paste
  setup blocks work from any shell.

## [1.1.2]

### Fixed
- **Per-prompt recall now names its dataset.** `/api/v1/recall` was the only
  data-plane call that omitted one, so the server resolved *every* dataset the user
  can read and searched all of them on every prompt — on a machine with several
  datasets that is the graph scope paying for unrelated stores, one of which can be
  orders of magnitude larger than the plugin's own. It now sends
  `datasets: [<dataset>]`, matching the explicit-search path
  (`cognee-search.sh`), which has always scoped this way. The dataset is the usual
  one — `COGNEE_PLUGIN_DATASET` if set, otherwise `agent_sessions` — and the key is
  omitted entirely when no dataset is known, so a standalone invocation behaves as
  before.
- **One improve per session, instead of up to three at once.** The idle watcher,
  the store hook and the SessionEnd sync all bridge sessions, and the cross-hook
  `sync_lock` is bypassed in API mode — so in HTTP/cloud mode nothing stopped two of
  them submitting the *same* session concurrently. The server's own per-session lock
  answered the loser with a busy response, which drove a 15-second retry loop for up
  to ten minutes; in one real log that accounted for two thirds of all sessions and
  7,144 retry events. Improves are now claimed per session locally before submitting
  (`improve_session_lock`), so the loser skips immediately instead of waiting on work
  the winner is already doing. Freshness is unaffected: a skip reports not-synced, so
  the caller re-drives the whole drain+improve, and the server-side busy retry still
  covers a later attempt landing on a still-running pipeline. The claim covers both
  the HTTP and local-SDK paths, is released on exceptions, reclaims a dead holder's
  lock, and fails open — lock bookkeeping must never be why a session goes unsynced.

## [1.1.1]

### Fixed
- **The "update available" nudge now clears as soon as the update is applied.** The
  marker is a snapshot from the background check, and nothing rewrote it when the
  plugin actually updated — so the status line kept advertising an update that was
  already installed until the next check. Both surfaces now compare the marker's
  `installed_version` against the version *running* and suppress the nudge on a
  mismatch, so the status line clears on its next refresh (~2s) instead of up to an
  interval later. The comparison is against the running version, not the newest copy
  on disk, so a background auto-update that a session has not reloaded yet correctly
  keeps nudging.

### Changed
- **Pinned cognee version is now `1.4.0`** (was `1.2.2.dev3`). The plugin installs
  this into its own managed venv on session start, so existing installs pick it up
  on the next session.
- **Update check now runs at most hourly instead of daily.**
  `COGNEE_UPDATE_CHECK_INTERVAL` defaults to `3600` (was `86400`). The check is a
  conditional `If-None-Match` request, so the steady state is a 304 with an empty
  body — cheap enough that a published release gets noticed within the hour rather
  than after up to a day. Still bounded regardless of how often the idle watcher
  relaunches, and still opt-out via `COGNEE_UPDATE_CHECK=off`.

## [1.1.0]

Status-line release. The line now says whether memory is actually working, which
server it is talking to, and what it just did — answered **per terminal**, since two
sessions on one machine can legitimately disagree.

```
● cognee: agent_sessions · local · recall 4s/5t/0g/1a · saved 2p/41t/2a
│                          │       └ what memory did this turn
│                          └ bold cyan = local, bold magenta = cloud
└ green ● healthy · red ✕ (reason) when not — connection and LLM key share this slot
```

### Added
- **Server-connection glyph, colour-coded.** A bold green `●` once the server is
  confirmed up **and** authenticated; on failure a bold red `✕ (<reason>)` with the
  reason inside the colour, so the verdict reads as one unit —
  `incorrect_cognee_api_key` for a missing, wrong, or expired `COGNEE_API_KEY`,
  `unreachable` for a server that is down or dies mid-session, or `server_error` for a
  5xx. Recorded by the hooks that already talk to the server, so the line stays green
  until a failure is actually observed and clears on the next success. A cold start
  still migrating stays silent rather than flashing a false red. Read from local
  markers only — no network on refresh.
- **Local-mode `LLM_API_KEY` health, in that same slot.** A bold red
  `✕ (incorrect_llm_api_key)` when no key is configured anywhere the server would
  look, or when the provider rejects the one that is — one reason for both, because
  the fix is the same either way (`llm-state.json` still records which it was). The
  two failure classes are told apart by the reason rather than by colour:
  `incorrect_cognee_api_key` is the key this plugin uses to reach the server,
  `incorrect_llm_api_key` is the key the local server uses to reach the LLM. An
  LLM-key failure *replaces* the `●` rather than sitting beside it, and a
  server-connection failure outranks it — if the server can't be reached, its LLM key
  is not the actionable problem. The key is resolved exactly as
  the server resolves it (Cognee's own config, so an env var, a `.env`, or Cognee's
  config file all count) and validated in the background idle watcher — never on the
  prompt path — with one `max_tokens=1` call through the same LLM stack Cognee uses.
  That makes it **provider-agnostic**: only `401`/`403` counts as an auth failure,
  any other response proves the key was accepted (including the `400` reasoning
  models return when one token is too few to finish a message), and a transport
  error with no HTTP status is inconclusive and leaves the previous verdict alone.
  Local mode only; verdicts expire after 30 minutes so a dead session's verdict never
  lingers.
- **Per-terminal status.** Every signal answers for *this* terminal — one shell may
  have exported `LLM_API_KEY` while another didn't, or two may hold different
  `COGNEE_API_KEY`s against one server, and both now show the truth at once. Each
  writer keeps the machine-wide marker as **coordination** state (it gates recall and
  is shared with the Codex plugin, since both talk to one server on one port) plus a
  per-session copy — `conn-state/<session>.json`, `llm-state/<session>.json`,
  `recall/<session>.json` — as the **display** state the bar reads. Your own record
  wins, except that a fresher **server-wide** failure in the shared marker takes
  precedence (`unreachable` / `server_error`), because the server really is shared
  and a just-observed outage applies to everyone. `incorrect_cognee_api_key` is *not*
  propagated — it describes the other session's credential rather than the server, so
  a keyless cloud terminal starting up cannot turn a healthy local one red. Nor does a
  fresher shared `ready` clear your own failure: another terminal's working key says
  nothing about yours.
- **Recall counts at the end of the line.** `· recall 4s/5t/0g/1a · saved 2p/41t/2a`
  — `recall` is what this turn's lookup found (`s`ession turns, `t`races, `g`raph
  context, `a`gent guidance), `saved` is what the previous turn persisted
  (`p`rompts, `t`races, `a`nswers). The same numbers the Codex plugin injects into
  model context, rendered faint here so they stay secondary. Read from a marker the
  prompt hook already wrote, so the renderer stays network-free.
- **The mode stands out** — `local` in bold cyan, `cloud` in bold magenta. It is the
  one field worth a double-take, since it says which memory you are about to write
  to; red and green are left to the health glyph, amber to the update nudge.
- **Idle refresh.** The `statusLine` entry now sets `refreshInterval: 2`, so the bar
  keeps updating while a session sits idle. Without it Claude Code refreshes only on
  events, and a failure detected right after launch wouldn't surface until the next
  prompt.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_LLM_KEY_CHECK` | `true` | Background, provider-agnostic `LLM_API_KEY` validation (local mode) |
| `COGNEE_LLM_CHECK_INTERVAL` | `300` | Minimum seconds between LLM-key checks |
| `COGNEE_STATUSLINE_COUNTS` | `true` | Show the trailing `recall …/saved …` counts |
| `COGNEE_STATUSLINE_REFRESH_INTERVAL` | `2` | Status-line idle refresh in seconds; below `1` reverts to event-only |

### Changed
- **The per-prompt readiness gate now prefers an authenticated probe**, so a bad or
  expired key is classified as `incorrect_cognee_api_key` instead of being masked as
  healthy by an unauthenticated `/health` 200 — and recall skips the turn rather than
  attempting against a backend that will reject it. Falls back to `/health` when the
  authed probe can't classify (no key, or an older server without the endpoint).
- **The status line now resolves its own server URL** instead of leaving it empty when
  nothing is configured, mirroring the hooks' resolution exactly
  (`COGNEE_LOCAL_API_URL` → `COGNEE_BASE_URL` → config file → `http://localhost:8011`).
  A marker is only trusted when its `base_url` matches this session's; with no URL of
  our own that check could never fire, so a record written for a different server —
  another terminal's cloud tenant, say — was accepted by a local session. This is what
  gives that guard teeth in the default local setup, where nothing is exported.
- **Documented two long-standing environment variables** that previously existed only
  in the source: `COGNEE_READY_PROBE_TIMEOUT` (the per-prompt readiness probe's
  timeout, default `1.0s`), plus a note naming the `COGNEE_*` variables that are the
  plugin's own inter-process plumbing — `COGNEE_USER_ID`, `COGNEE_SESSION_KEY`,
  `COGNEE_AGENT_SESSION_NAME`, `COGNEE_PLUGIN_IN_VENV`, `COGNEE_SYNC_*` — which are
  overwritten during startup and should not be set by hand. Neither is new in this
  release; both were simply undocumented.

## [1.0.0]

First release under formal semantic versioning — marks the official start of
versioning for this plugin. Supersedes the unversioned `0.2.0` baseline and
bundles all changes since, from the automatic install/server-bootstrap work
onward.

### Added
- **Automatic Cognee installation + server bootstrap.** A self-managed,
  `uv`-provisioned virtualenv under `~/.cognee-plugin/venv`, with data pinned to
  `~/.cognee` so it survives venv rebuilds and cognee upgrades.
- **Lazy bootstrap.** SessionStart spawns a detached worker to boot the local
  server (including DB migrations), so the hook returns fast and never times out.
- **Automatic status-line setup.** The plugin writes/enables its status line into
  `~/.claude/settings.json` on first run — no manual configuration.
- **Server-first recall client** with a circuit breaker and bounded timeouts;
  falls back to the CLI only on a genuine failure, never on an empty result.
- **Background remember + cognify status polling.** Writes enqueue and poll to
  completion instead of holding one request open past the cloud's request ceiling.
- **Memory-preference steer.** SessionStart asserts Cognee as the preferred
  memory over Claude Code's native `MEMORY.md` (opt out with `COGNEE_PREFER_MEMORY`).
- **Status-line cleanup on uninstall/disable.** The renderer self-evicts its
  `statusLine` entry from `~/.claude/settings.json` when the plugin is no longer
  enabled, and the entry is written as an existence-guarded command so an
  uninstalled plugin never leaves a broken status-line command behind.

### Changed
- **Single-principal / session-id model.** Session IDs are the point of contact
  with agents; removed per-agent user creation.
- **Dataset-scoped model.** Removed session switching in favor of datasets, with
  one shared default dataset (`agent_sessions`) across the Claude and Codex plugins.
- **Deterministic session naming** as `{agent}_{host_session_id}`.
- **Session→graph sync via session-aware `improve`**, replacing full-transcript
  re-cognify on every sync; the legacy document bridge remains as a fallback.
- **New session distillation logic.**
- **Cloud mode is now a pure thin client.** The cloud/remote setup path (health
  check, `/users/me`, dataset ensure, default-user key mint) uses stdlib `urllib`
  instead of `aiohttp`, so connecting to Cognee Cloud no longer requires the
  plugin's local virtualenv. The venv is now built only in local mode.
- Renamed the `service_url` config/env to `base_url`.

### Fixed
- **TLS certificate verification for cloud/HTTPS.** All `urllib` HTTPS calls now
  share a certifi-backed SSL context (falling back to `SSL_CERT_FILE` / system
  cert bundles), fixing `CERTIFICATE_VERIFY_FAILED` against Cognee Cloud on macOS
  Python builds that lack root CAs in the default context.
- Concurrency-safe pending-prompt and bridge buffers (per-session files, no
  lost-update races).
- `base_url` handling and connecting to an existing dataset; dataset name/config
  resolution; `/users/me` identity resolution; and bridge-POST network/HTTP-error
  handling with bounded poll deadlines.

## [0.2.0]

- Baseline release: session-aware capture (prompts, tool traces, assistant
  responses), auto-routing recall on prompt submit, session→graph sync on
  session end, local and Cognee Cloud modes, and automatic Cognee bootstrap for
  local mode.
