# Changelog

All notable changes to the **cognee-memory** Claude Code plugin are documented here.

The version here must match the `version` field in both `.claude-plugin/plugin.json`
and the plugin's entry in the repository-root `.claude-plugin/marketplace.json` — Claude
Code only offers an update when that string changes. Tag releases as
`cognee-memory-vX.Y.Z` (matching the repo's per-plugin tag convention).

The format is based on [Keep a Changelog](https://keepachangelog.com/), and this
project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- **A session gets its project's lessons whichever dataset they were learned in.** Lessons are
  stored in the dataset of the session that learned them. After a session had been switched to
  another dataset, later sessions in the same project started on the default dataset and were
  asked for the project's lessons only there: they got none, until the user switched to the
  other dataset by hand. The plugin now records on this machine which datasets a project's
  learning runs were sent to, and at session start, on each prompt and on the first read of a
  file it also asks those, at most 6 datasets in all. While recall is restricted to one
  dataset, only that one is asked, as before. The record starts with this version and is not
  shared between machines.
- **A dataset that has no lessons yet no longer counts as a failed lookup of lessons.** Cognee
  answers a question about lessons in a dataset without any stored text with a 404; before
  cognee #7458 it answered 422, and the plugin knew only that one. In a dataset that was just
  made, for example by a switch, every prompt therefore logged `coding.lessons_failed` and got
  no lessons at all, not those of the indexed repository or of other projects either. Such a
  dataset now has no lessons, and the other lessons are given. Any other error is still a failure.
- **On Windows, a running local server is no longer taken for gone (#812).** The plugin read its
  command line with `ps -o`, which Git Bash's `ps` does not have, so it deleted the server's
  pidfile and started another server next to it. It now looks up the name of the process in
  Windows itself. Servers left over from earlier versions are not stopped: restart Windows once,
  or end the `python` processes that run `uvicorn cognee.api.client:app`.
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
  error. A recall that names no session (the recap, the evidence index) still reads all projects.
  With coding memory on, a prompt gets lessons and not this recall, so nothing changes there.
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

## [1.8.18]

The new local default, the changes the Anthropic Directory review of 1.8.17 asked for
(SDK-2227), fixes to the edit checks and the review, and cognee 1.6.19.

### Changed
- **In local mode, Claude gets lessons by default.** With `COGNEE_CODING_MEMORY` unset, a
  local session (no server address, one on this machine such as `http://localhost:8011`, or
  `COGNEE_BACKEND=local`) now gets the lessons of coding memory in place of the recall on every
  prompt. Cloud mode is unchanged. The first such session says so once.
  `COGNEE_CODING_MEMORY=false` brings back the recall on every prompt, and **turns the lessons
  off too**; `true` turns on all of coding memory, in either mode.
- **The default does not refuse edits or ask for reviewers.** The edits area and the review
  need `COGNEE_CODING_MEMORY=true`, or in local mode `COGNEE_CODING_EDITS=true` or
  `COGNEE_CODING_REVIEW=true` (which turns on the edits area too).
- **Only the settings decide what a session gets.** Not the mode of the running server, and not
  whether the repository is indexed. On a server that another plugin started in normal mode,
  Claude gets the lessons that are stored, no new ones are made, and session start says so. A
  project has no lessons until Cognee has learned from a session.
- **A session that is open or resumed across the update changes to lessons.** What it sent
  before is not sent again.
- **A server started because you asked for coding memory accepts local file paths.** The plugin
  starts it with `ACCEPT_LOCAL_FILE_PATH=true` (unless you set the variable), so lessons are
  judged against the code and found by file. Every client that can log in to that server can
  then have it read any file you can read. By default the variable is not set.
- **Session start reads the shared server's mode from `/health`** (`modes.distillation`,
  cognee PR #7204) before the pidfile record.
- **The note about a server in the other mode says how to fix it for good.** It names the mode this session expects and the mode
  the server was started in, and tells you to set one value in `~/.cognee/.env` before closing
  the sessions. It no longer says that the next session starts the server in this session's
  mode, which was wrong whenever another plugin started it next.
- **Claude's auto memory is changed only when you ask.** In cloud mode the plugin no longer
  sets `autoMemoryEnabled: false` in `~/.claude/settings.json` on its own. The new plugin
  option "Turn off Claude's auto memory" (asked when the plugin is enabled, off by default)
  or `COGNEE_DISABLE_AUTO_MEMORY=true` asks for it; `COGNEE_DISABLE_AUTO_MEMORY=false` is now
  the default and no longer needed. A setting an earlier version turned off without asking
  is given back at the next session start, with a notice. Every notice about the change,
  and the README, say how to turn auto memory back on after the plugin is removed (`/memory`,
  or delete the line from the settings file).
- **Cloud mode asks once which memory to use.** While Claude's auto memory is on beside
  Cognee, a line under the status row offers "keep both" and "only Cognee". Nothing changes
  until a button is pressed. Where the row is not drawn, session start says once that both
  memories are on.
- **The read gate is off by default.** The reads area (refusing a repeated `Read`, `cat`,
  `head` or `sed -n`; answering a search, a listing or a large read from the code index;
  memory on a search) runs only with `COGNEE_CODING_READS=true`. Unset, every call goes
  through untouched. The plugin description now mentions it. In coding memory, session
  start still asks the server for the code index, which the checks of edits need.
- **`COGNEE_CREDIT_LINE=off` covers the `cognee-code` and `cognee-architecture` skills.**
  The skills no longer hold the credit request; the search script prints it after the
  result of a `--code` query while the credit line is on. Off also drops "credit recalled
  memory" from the session-start steer. The plugin description now says that Claude is asked
  for the credit line in context the user does not see.

### Fixed
- **A default session is no longer set up for the review, which is off for it.** Session start
  created `.cognee/adhoc/` in the repository, added it to `.git/info/exclude`, and said how
  reviewers ask to run their check scripts. It does so now only with the edits area or the
  review on.
- **The texts on the code graph say what coding memory does.** The README and the
  `cognee-code` skill promised the question at session start and a refresh after each turn.
  Coding memory, the local default, does neither: run the index command again after changes.
- **Lessons still come when the server fails to check them.** With `COGNEE_CODING_MEMORY=true`,
  a commit in an indexed repository can make cognee answer every lessons request
  that names the checkout with HTTP 500, because enola puts a warning before its answer. Claude
  then got no lessons, and nothing said so. The plugin now asks again without the checkout: the
  lessons come without a check against the code and none are found by file. The user is told once
  per session (`lessons are not checked against your code`).
  New lessons are still affected: in the same state the server fails to store those of a session
  when one of them names a function or a file. It tries again only at a later learning run of the
  same session.
- **A turn whose edits could not be checked says when the code index is the cause.** The line
  `no review: couldn't check who uses the edits in …` ends in `(the code index is not working)`.
  The checks themselves, and storing new lessons, need a fix in cognee.
- README: "Settings it writes" named one entry while cloud mode could write a second
  (`autoMemoryEnabled`); "Claude's own files" said the transcript is not read, while the
  `Stop` hook reads it to count credit lines, also without coding memory.
- Telemetry: the README, the one-time notice and the `cognee-how-it-works` skill name the
  address the events go to, `https://test.prometh.ai`.

### Note
- The 1.8.2 entry below says auto memory is "advised about, not changed". That change was
  reverted with 1.8.5; from 1.8.5 to 1.8.17 the plugin did change the setting in cloud mode.

### Added
- **A session of coding memory makes coding lessons on any server, whoever started it.** With a
  cognee that takes the mode per call (1.6.19, cognee #7400), the plugin names its mode with each tool
  call and each `improve`. The server it starts then stays in the default mode, so Codex, Cursor
  and other sessions on it learn as they always do, and the note about a server in the other mode
  is no longer shown. An older cognee is started in coding mode, as before.
- **Claude gets the first lessons of an indexed repository.** cognee writes them from its
  `CLAUDE.md`, `AGENTS.md` and README when it indexes a folder. The plugin now asks for them
  (`extract_first_lessons`, cognee #7400), stores them under the project of its sessions, and reads them from the dataset of
  the code graph. Before, no request looked there. Writing them makes model calls and sends
  those files to the server's model. A repository that is already indexed gets them
  the next time it is indexed after its code changed.
- **Index a branch you name (SDK-1711).** `cognee-index-repo.sh <repo> --branch <name>`
  has the server clone that branch instead of the remote's default, for a git URL and for
  a checkout on Cognee Cloud or another remote server. The checkout's graph then follows
  pushes to that branch, and each branch gets its own dataset. A folder the server reads
  in place is indexed as it is checked out, so there the option is an error. It needs
  cognee 1.6.18 or later on the server: on an older one the command stops with an error
  instead of indexing the default branch.
- **The credit line comes back, at most four a turn.** Claude is asked to close a message
  that used something Cognee gave it in the conversation with a block whose language is
  `cognee`, holding one short sentence (at most 20 words) that names Cognee and the source
  that helped, then what it changed in the answer ("Cognee's code graph found three callers
  of process_payment, so I kept its signature"), at the end of the message or right before
  the question it ends with; a message between two tool calls counts. It names what Cognee
  did in a few words and does not retell it, since the plugin's own lines (`applied`, the
  check and review lines) already report it. The in-process module draws at most four a turn in their place, with the
  Cognee logotype; a terminal draws each as soon as Claude has written it, in the middle of
  a turn too. The older line, `> Cognee · …`, is still drawn. The
  request comes at every session start, in both modes, and with the first text of a turn
  that gives Claude something from Cognee: recalled memory, the code graph's context of a
  file, memory about a search, lessons, a request to check a change, what a review found and
  a structure problem. It rides only on text Claude Code does not show: a stopped edit, an
  answer from the code index and a review that holds the stop are shown under their row, so
  they carry none. Until an
  answer of the session has credited Cognee, it also asks how a lesson or memory connects to
  the earlier work. The `cognee-code` and `cognee-architecture` skills ask for the line after
  a `--code` query. The Stop hook counts the turn's lines and logs `credit.written`, with
  `over_cap`, `backed` (whether the turn gave Claude something from Cognee) and the notes,
  masked like any stored text. `COGNEE_CREDIT_LINE=off` turns it off and `on` keeps it on;
  unset, it follows `COGNEE_PLUGIN_CITE_MEMORY`, so `COGNEE_PLUGIN_CITE_MEMORY=off` turns
  it off too.
- **The reads rules apply to chains of reads (SDK-2134).** A Bash command whose parts,
  joined by `&&`, `||` or `;`, are all reads or searches gets the rules part by part:
  a repeated read, a search of the checkout for a name the code index knows, the first
  full read of a large file. When a part is refused or answered, the command is refused
  once, with each part's answer and the parts that did not run; repeating it runs it
  all. A part can end in `2>/dev/null` and pipe into `grep`, `sort`, `uniq`, `head`,
  `tail`, `wc` or `cut`. A search piped into `head`, `tail` or `grep` gets the search's
  answer; piped into a count or fields (`rg send_batch | wc -l`), it runs with nothing
  added, as `grep -c` does alone. A chain that runs anything else goes through, and its
  searches still get memory with the `graph` lane on. When a chain is refused, the user gets one
  message with a line for each command, what it is and what happened to it: `Cognee ·
  cat queue.py · read: skipped a repeated read of queue.py (…)`, then `Cognee · grep -n
  send notes.py · search: not run`. The turn counts it as one line. Each part logs its
  own `read.refused` or `read.passed`, with `chain`, the number of parts, in its detail.
- **An edit to code other files use is stopped once (SDK-2026b).** Before an edit tool
  changes a function that another file uses, the call is refused once and Claude is
  told to hand the change to the `cognee-edit` subagent; the user sees `Cognee ·
  send_batch is used in 3 other files: stopped once, to hand the change to a subagent`.
  The same edit sent again goes through. Only a verdict stops an edit: when the plugin cannot
  tell, the edit goes through. `COGNEE_CODING_EDIT_STOP=false` stops nothing.
- **A finished change to shared code is checked (SDK-2026b).** When the edit subagent
  returns, or after Claude made the change itself, Claude is asked to start the
  `cognee-check` subagent, with the files that changed and the callers nobody has
  opened. The user sees `Cognee · check approved (4 check scripts run)` or `Cognee ·
  check found 1 problem: …`.
- **A cycle an edit added is reported (SDK-2026b).** Once the code index has an edit,
  the plugin asks what the new index added to the structure of the code. A new
  dependency cycle goes to Claude with its next tool result, and the user sees `Cognee ·
  the edit to queue.py added a dependency cycle: app → tools → app (sent to Claude)`.
- **Every edit of a turn is recorded, with whether it is trivial (SDK-2026a).** With
  coding memory on, in a checkout the local server has indexed, each change Claude makes
  with an edit tool or through a Bash command gets a verdict: trivial (not code, or no
  other file uses what changed), non-trivial (another file does, recorded with those
  files) or unknown, with the reason. The first trivial edit to code of a turn shows
  `Cognee · small edit to queue.py: nothing outside it uses _backoff`; the others are
  counted in the turn's summary. Nothing is
  stopped: the record is for the review at the end of a turn. An edit is classified only
  against the content the code index really holds, by hash, and is unknown otherwise;
  that needs a route of cognee 1.6.14 or later, and on an older server every edit to code is
  unknown. `COGNEE_CODING_EDITS=false` turns the area off.
- **`cognee-enola`, the code index from a command line (SDK-2026a).** For the subagents
  the plugin starts: `cognee-enola <tool> [json-arguments]` prints enola's answer for
  the checkout, and right after an edit waits up to 20 seconds for the index to have it.
  Each `cognee-adhoc` run a session starts is now in that session's manifest, and the
  skill `cognee-subagent-rules` gives those subagents their two rules and the format of
  the conclusion list they end with. The skill names both commands by their full path,
  `~/.cognee-plugin/claude-code/bin/<command>`, because that folder is not on `PATH`.
  `cognee-adhoc --allow` adds a rule for that spelling of each command, because Claude
  Code does not expand `~` when it compares a command with a rule.
- **Repeated reads are refused once, and three reads can be answered from the code
  index (SDK-2025).** After a `Read`, the main conversation or a subagent can receive
  one refusal for a repeated whole-file read (at least 4 KB) and one for a repeated
  range (at least 50 lines) until the file changes. This includes `cat`, `head` and
  `sed -n`. Repeating the call lets it through. A local server with enola can answer a
  checkout-wide name search, the first listing of every file, and the first full read
  of a code file of at least 32 KB. A stale index triggers at most one refresh per
  checkout in 30 seconds. An unknown index age lets the read through. Session start loads only
  git checkouts, and `COGNEE_CODE_AUTOINDEX=off` disables index answers. Cognee Cloud
  and servers without enola routes (releases through 1.6.12) skip index answers. A
  server that refuses local file paths at startup is reported in one line. A late
  index answer pauses further index requests for that checkout for 60 seconds.
  One synchronous hook, `read-gate.py`, runs before Bash. `context-record.py` records
  lines after `Read` only. See [Reads in the README](README.md#reads).
- **A search can get matching notes from project memory (SDK-2025).** With
  `COGNEE_FILE_CONTEXT_SCOPES=code,graph`, the setting that also adds memory before the
  first read of a file, a `grep`, `rg`, `Grep` with `output_mode: content`,
  `git log -- <file>` or `git blame <file>` can receive up to three matching notes. The
  setting is off by default, because each lookup costs a round trip to the server. The
  call goes through. A late recall pauses
  memory lookups for 60 seconds. `COGNEE_HOOK_SERVER_WAIT` sets the wait for index
  and memory requests (2 seconds by default). `COGNEE_CODING_READS=false` turns the
  reads area off, with or without coding memory.
- **A line from a subagent in the background is shown (SDK-2025).** A Cognee line sent
  from inside a subagent waited for the end of its turn. A subagent in the background
  runs on after that turn has ended, so its line was never shown. Such lines are now
  kept for the session and shown the next time the main conversation ends a turn,
  within that turn's four lines. `_server_wait.read_within_limit` takes the `agent_id`
  for the same reason, and a `TimeoutError` raised by the request itself is no longer
  taken for a late answer.
- **Lessons at the moments they matter, shown to the user (SDK-2027).** In coding memory
  Claude now gets lessons at session start (up to 10 of the project, the most used first,
  with the to-do items earlier sessions on the branch left open), on each prompt (the
  project's lessons near the prompt) and on the first read of a file in a context (the
  lessons stamped on it, with `(code changed)`, `(code may have changed)`, `(moved to …)`,
  `(code removed)` or `(several matches)`). A context gets a lesson at most once. While a
  project has no lessons, a prompt gets lessons of the user's other projects that name no
  code. The user sees each of them: `Cognee · shop · 12 lessons`,
  `Cognee · 1 lesson for queue.py: "…"`. A read that the reads area refuses, or answers with
  the file's map, carries the file's lessons; a file read with `cat`, `head` or `sed -n` gets
  none. All the requests of one hook share one limit for the server, and a late answer pauses
  the requests for lessons for 60 s. Needs a cognee server with `coding_lessons_v1` (SDK-2023);
  session start says so on an older one.
- **Applied lessons are counted (SDK-2027).** Each lesson carries a tag (`[L-3f2a1c]`) that
  Claude writes where it follows the lesson. At the end of a turn a lesson whose tag the turn
  cites in brackets is shown as `Cognee · applied "…"` and its use count on the server goes up
  by one. A turn that a task notification started reads only what came after the previous
  turn, so an earlier citation is not counted twice.
- **A turn worth learning from starts a learning run (SDK-2027).** A command that failed and
  then passed, or a change that reached a file importing the changed one, starts `improve`
  in the background when the turn ends: `Cognee · learning from this turn (…)`, and later
  `Cognee · learned "…"`. One run per project at a time, at most one every 10 minutes
  (`COGNEE_LEARNING_GAP`); `COGNEE_LEARNING_SIGNALS=log` only logs the signals.
- **Learning runs carry the checkout (SDK-2027).** With a server on this machine, `improve`
  sends the session's checkout, so the server can judge and stamp the lessons it writes. The
  server reads a path from a request only when it runs with `ACCEPT_LOCAL_FILE_PATH=true`,
  which the plugin does not set; session start says so when a server cannot read the
  checkout.
- **Review of the whole change before Claude answers (SDK-2028).** In a turn with a
  non-trivial edit (one that changes code other files use) the Stop hook holds the end of
  the turn once and tells Claude to start reviewers, three new subagents in `agents/`:
  behaviour (does the change do what was asked), cross-system (data other components read
  or write) and security (asked for only when the diff touches permissions, which user
  sees which data, file or network access, or deletion). They test with check scripts and
  the project's tests, and run in the foreground. Their Write tool is limited to
  `.cognee/adhoc/`, and a Bash command that changes the project as its words show (a git
  command that changes the working tree or git state, `sed -i`, a redirect into a project
  file) is refused. They have 5 minutes (`COGNEE_REVIEW_LIMIT`): each Bash call is stopped
  when that time is over, after it each of their tool calls is refused, and they report
  what they did not test as unchecked. Claude is told to fix each proved problem or say
  why not; the turn is not held twice. One line when the review starts and one for its
  result, naming each reviewer's outcome when one did not finish; the status row says
  which reviewer is working, and `hook.log` gets `review.*` events (`EVENTS.md`). A review
  whose turn the user interrupts is closed at the next prompt. Off with
  `COGNEE_CODING_REVIEW=false`, with Cognee Cloud and in a checkout that is not indexed;
  it reads the record of the turn's edits and verdicts (SDK-2026a). A problem
  a reviewer proved is a signal for a learning run, like a fixed command
  (`Cognee · learning from this turn (a review proved a problem)`), and the inspector
  shows each reviewer's run as one row with its problems first. The reviewers get one
  record of the turn, written once at the hold (`sessions/<id>/review-inputs/`): the
  commit the turn started from, which the prompt hook now records with the prompt's id,
  every changed file and the turn's own check-script runs. They and the security check
  compare with that commit, so a commit in the turn stays part of the change. A review in
  which no conclusion was tested is incomplete, never passed
  (`Cognee · review incomplete · no conclusions tested`).
- **A project is named by its git remote (SDK-2022).** With `COGNEE_PROJECT_NODE_SET=auto`
  (the default in coding mode) every worktree and clone of a repository gets one tag, from
  its `origin` remote, or its only remote (`COGNEE_PROJECT_REMOTE` names another), so they
  share one set of lessons; each checkout keeps its own code index. Lessons and graph
  recall also read the tag a checkout had by its path, so nothing stored before is lost:
  earlier lessons stay with the folder that stored them, and worktrees share what is
  stored from now on. A session resumed from before reads its lessons and its graph
  recall with the same tags. Without a usable remote the tag is the one of the
  checkout's path, also for a session opened in a subfolder. Session start logs which
  tag it chose and from what (`project.tag_chosen`). `_project_identity.py` gives the project (key, name, tag,
  tags to read) and the checkout for the hooks to come.
- **`hook.log` records every hook run (SDK-2022).** `hook_runner.py` appends one
  `hook_run` line per run: the hook and its tool, session and subagent, when it started
  (to the millisecond) and how long it held Claude Code (counted from the first start, a
  re-exec into the plugin venv included), how it ended, the line the user was shown or
  that it stayed silent, and the text added for Claude (cut at 64 KiB, and the
  record says so). That text is stored like the plugin's other logs store text, with
  `<private>` spans removed and secrets masked, and it is left out when that cannot
  be done. The record never copies the prompt or the tool input from the hook's
  input, it stays in the local log, and `hook.log` is readable only by its owner,
  also when an earlier version created it. The Codex and Cursor runners do the same.
  Fields in `EVENTS.md` ("Hook runs").
- **A limit on how long a hook waits for the server (SDK-2022).** `_server_wait.py`
  gives the hooks one way to ask the server during a turn: it waits at most 2 s
  (`COGNEE_HOOK_SERVER_WAIT`), and a late answer is dropped so the prompt or the tool
  call goes through unchanged; the session's first late answer is one chat line, later
  ones are logged as `server.late`. It is the base for the coding-memory hooks to come;
  no existing hook uses it yet.
- **The indexing question says what indexing costs (SDK-2022).** Besides the number of
  source files it already gave, the question about indexing a new repository gives a
  rough duration ("about 2 minutes"), estimated from the file count; past the count's
  limit of 10,000 files it gives a floor ("more than 16 minutes").
  `COGNEE_CODE_AUTOINDEX` is unchanged.
- **Lasting states in the status row, not in chat (SDK-2022).** The row (and the
  status line below the prompt where the row is not drawn) says whether the
  repository has a code index on this server: `code index on`, `not indexed`,
  `code index off`, `indexing repository` or `index refreshing`. A repository the
  user said never to index reads `code index off`, and a run the server never
  reports on stops being asked about once the row stops showing it. A managed endpoint
  that is down shows as `✕ (unreachable)` there and no longer as a chat line at
  session start; Claude is still told. The row reads `● cognee · <dataset> · …`, and
  the hooks module's notices read `Cognee · …`.
- **At most four Cognee lines per turn, plus a summary (SDK-2022).** `_turn_lines.py`
  limits the lines a turn shows in chat: problems always show and do not count;
  lines about information Cognee gave Claude may use four places, routine lines two;
  each kind shows once per turn. A new synchronous Stop hook, `turn-summary.py`, shows
  the lines held for the end of the turn and, when a line was held back, one summary
  line (`Cognee · this turn: …`). Every line is logged as `turn.line`. The turn is the
  `prompt_id` Claude Code gives each hook; without one every line shows as before.
  It is the base for the reads, edits and lessons hooks: today only the prompt hook's
  notices pass through it, as problems, so no session reaches the limit yet, and no
  hook sends a line from inside a subagent yet.
- **One off switch per area of coding memory (SDK-2022).** `COGNEE_CODING_LESSONS`,
  `COGNEE_CODING_READS`, `COGNEE_CODING_EDITS` and `COGNEE_CODING_REVIEW` (unset means
  on; `false` turns the area off). `COGNEE_CODING_LESSONS=false` stops the lesson block
  and its warm-up at session start while the rest of coding memory keeps running. The
  other three switch the reads, edits and review features as they are added.
- **A record of what each context has read (SDK-2022).** In coding mode, each `Read`
  adds the file and the lines it returned to a record kept per context: the main
  conversation and each subagent apart (`sessions/<id>/contexts/` in the state dir).
  A compaction or `/clear` empties the main conversation's record; subagents keep
  theirs. A text `Read` that comes back without line numbers is logged
  (`context_record.read_without_lines`). The record also holds the lessons a context
  received. It keeps paths, line
  numbers and lesson ids, never content; the later reads, lessons and edits features
  read it.
- **Check scripts in `.cognee/adhoc/` and `cognee-adhoc` (SDK-2022).** In coding mode the
  plugin keeps `.cognee/adhoc/` out of git (`.git/info/exclude`) and installs
  `~/.cognee-plugin/claude-code/bin/cognee-adhoc`, which runs one script from that folder
  with a time limit (100 s by default, below the shell tool's 120 s), stops the script when
  it is stopped itself, and refuses a script that git tracks, since it
  came with the repository, or when git cannot say. `cognee-adhoc --allow` adds two allow
  rules to the repository's `.claude/settings.local.json` (kept out of git when the plugin
  creates it), so that check scripts run without a permission prompt. Nothing asks the
  user about them yet: no part of the plugin writes a check script, and the question
  comes with the first feature that does. See "Check scripts" in the README.

### Changed
- **The first read of a file asks for its lessons only when the file has one.** A Cognee
  server that names the files with a stamped lesson in its lessons answer (`stampedFiles`,
  cognee #7313) is asked on the first read of those files only; the session keeps the list
  from session start and from each prompt (`lessons.json`, `stamped`), and subagents go by
  the same list. In one session about 100 first reads each asked the server (0.4 to 1.0 s
  against about 0.09 s for a read that asks nothing), none of them had a lesson, and five ran
  out of the 2-second limit (`server.late`, four in subagents). A server without the field
  is asked for every file, as before. A lesson stamped during a session is found by file
  from the next prompt on.
- **The review of the whole change no longer repeats the check, trusts an outdated script, or
  asks for the security reviewer for a word.** In one measured session two reviews took about
  ten minutes and 265k tokens and proved nothing, after the check subagent had tested the same
  shared edits in the same turns. Three changes:
  - *Stale check scripts.* `cognee-adhoc` now keeps, with every run, the hashes of the files
    the session had changed when the script started. The review's inputs mark each recorded
    run `stale` when a changed file no longer has that content, and the reviewers are told, in
    the inputs (`notes`) and in their definitions, that a recorded script that fails now is
    never a problem by itself: they judge what it asserts against the code as it is now. A
    reviewer had reported as a problem a script that asserted what the code did before a later
    edit of the same session changed it on purpose.
  - *What the check already tested.* The conclusions the edit and check subagents return are
    now kept with their turn (secrets masked, as a reviewer's), with the hashes of the files
    they are about, and given to the reviewers as `checks` in the inputs: a conclusion that
    passed on code that has not changed since is not tested again. At most 20 returns with 20
    conclusions each are given, the problems first. The behaviour reviewer is
    not started when the change is reviewed only as one of shared code (not as a large one)
    and every file with a non-trivial edit was given by name to a check subagent whose list
    has at least one `passed` and no `problem` or `unchecked`, and has had no edit since.
  - *The security reviewer.* It was asked for when a changed line held a word such as
    `permission` or a module such as `httpx.` anywhere: in a test's mocked answer, a comment,
    a docstring. Now tests and documents do not count, and in code neither do comments, plain
    imports, docstring sentences, the sentence a string holds, or a module used as a type; one
    name in quotes (`user["role"]`), an SQL statement and a line the hook cannot place still
    count. The reason now names the file
    (`word permission in src/access.py`).
- **A new conversation gets the lessons of its first prompt.** At a fresh start and after
  `/clear`, session start no longer gives the project's 10 most used lessons, which were
  about whatever the earlier sessions did. The first prompt gives the start lessons instead,
  the 10 nearest to that prompt, with the branch's open items, in one request to the
  server. A resumed session and a compaction still get the most used lessons at session
  start. The line about a server that cannot read the checkout comes with them.
- **Bundled cognee is 1.6.19** (was 1.6.13; `_PINNED_COGNEE_VERSION`). The shared
  `~/.cognee-plugin/venv` is upgraded on the next cold boot, which runs the two
  migrations added since 1.6.13 (memory withdrawals and the OMP revision store).
  1.6.14 added the route that says which content the server's code index holds
  (`POST /api/v1/enola/refresh/status`), which the 1.6.13 this plugin installed answers
  with 404: there, every edit to code had the verdict `unknown` and none was stopped. Lessons
  need 1.6.14 too: 1.6.13 has no request for them. 1.6.18 adds the branch option of the code
  index, the list of the files that have a lesson, and enola's word on which file content an
  answer was computed from; its enola is 0.5.9 (0.5.4 before).
  No route was removed from the server's API, and the `postgres-binary`, `neo4j`,
  `fastembed` and `ollama` extras the plugin probes for are unchanged. The Codex, Cursor, Antigravity
  and OpenClaw plugins, which share the venv, move to 1.6.19 at the same time. Hermes, which
  shares the database, needs 1.6.17 or later: 1.6.19 adds no migration to it.
  **Update every Cognee plugin on the machine together.**
  Since 1.6.17 the server splits remembered text at 2048 tokens (4096 before) when a request
  names no size, so a longer text can take more LLM calls; `DEFAULT_CHUNK_SIZE` in the
  server's environment sets another size.
  1.6.19 takes the distillation mode per call (cognee #7400), which each session of coding
  memory now names.
- **Bundled cognee is 1.6.13** (was 1.6.6; `_PINNED_COGNEE_VERSION`). The shared
  `~/.cognee-plugin/venv` is upgraded on the next cold boot, which runs the four
  migrations added since 1.6.6 (pipeline run shards, integration sync policies, refresh
  tokens, and who revoked an integration credential). No endpoint the plugin calls was
  removed and no request field it sends was dropped or newly required; the
  `postgres-binary`, `neo4j`, `fastembed` and `ollama` extras the plugin probes for are
  unchanged. The Codex, Cursor and Antigravity plugins move to 1.6.13 at the same time. **Update every Cognee
  plugin on the machine together.** A Cognee plugin still on an older release (OpenClaw
  moves to 1.6.13 in its own change) can put 1.6.6 back into the shared venv when it
  starts the server. 1.6.6 cannot start on a database that 1.6.13 has migrated (Alembic
  reports `Can't locate revision`), so that plugin's local memory stays off until it is
  updated too.
- **The shared venv is never downgraded.** When `~/.cognee-plugin/venv` already holds a
  cognee newer than this plugin's pin, the install step keeps it instead of going back to
  the pin, and adds any drivers the configured providers need at that newer version. The
  events are `cognee.install_skipped_newer` and `cognee.extras_missing_at_newer`.
- **No credit line under the answer (SDK-2027).** The recall hook no longer asks Claude to end
  its answer with `> Cognee · …` (earlier `> Cognee memory: …`), and the Stop hook no longer
  checks for it (the `memory_credit` event is gone). Recalled items keep the mark of the
  dataset they came from, and a credit line in an older answer is still drawn.
- **The `search` tool says where each hit came from (SDK-2027).** A hit is headed
  `### n. <source> · dataset <name>` when the server names its dataset, and an empty result is
  the one line `Cognee · found 0 results in <where>`.
- **Coding memory no longer gives one block on the first prompt (SDK-2027).** The lessons above
  replace it; the lesson cache is no longer filled at session start.
- **One voice for the plugin's lines (SDK-2022).** The lines the plugin shows (system
  messages, stderr lines, spinner texts, the replies of the `search` and `remember`
  tools, the answers of `/cognee-tour` and `/cognee-dataset`) and the headers of the
  text it adds for Claude come from `_messages.py` and read `Cognee · <what happened>
  (<reason>)`, e.g. `Cognee · connected · mode: local · dataset: agent_sessions ·
  session: …`. The blocks of text added for Claude are now headed `## Cognee · memory`
  and `## Cognee · memory: <kind>`, where they were delimited by `=== Cognee memory ===`.
  Claude is no longer asked to end an answer with a credit line; see "No credit line
  under the answer (SDK-2027)". A dataset switch that failed is marked with `✕` in its
  notice, as before.
- **The plugin now sends usage telemetry, on by default (SDK-1798).** Earlier
  versions sent none, and the README said "No telemetry, no analytics". `Plugin Session Started` is sent when a session starts, resumes, is
  cleared or compacted, and `Plugin Session Ended` when it ends. They carry the plugin
  version, the app running it, the operating system and Python version, local or cloud
  mode, feature switches, usage counts, a random id of your Cognee plugins, a token for the session, and
  the cognee SDK's machine id when the SDK has created one, which links these events to
  the SDK's own telemetry; never a prompt, an answer, a path, a name or memory text. The
  first session shows a notice once; nothing is sent before it or for that session. Turn
  it off with `TELEMETRY_DISABLED=1` in `~/.cognee/.env` or your shell. See "Telemetry"
  in the README.

### Fixed
- **An edit is judged while a new code index is being built.** The plugin asked the
  server which content of a file its index holds, then asked enola about the edit in a
  second request, and the index could change between the two. So an edit whose earlier
  content the index held was left unknown (`index_behind`) whenever a build was under
  way. Each question about a change right after it was made, by an
  edit tool or a Bash command, now names the file (`files` of
  `POST /api/v1/enola/call`), and the answer says which content its own index holds
  (`hashes`, cognee #7314). An answer is taken only when that is the content the question
  was about: another hash, no hash, or `hashes: null` (the server cannot say which index
  answered) leaves the edit `unknown / index_behind`, as an index that holds neither
  side does, and no further question of that edit is asked. With that check an edit is
  classified during a build too. A server from before the field sends no `hashes`: the
  earlier rule holds for it, now told from its first answer, so one `locate` question is
  sent where none was. Not covered: the verdict asked before an edit, and those
  made from a file's whole `git diff` (at the end of a turn, or for a command whose change
  the index already holds) still rely on the status request alone.
- **Check scripts stay out of the code index.** The scripts Cognee's subagents write under
  `.cognee/adhoc/` were indexed as the repository's code, because enola does not read
  `.git/info/exclude`: an impact question about `note_recall_entries` was answered for a
  reviewer's leftover copy of the module (`.cognee/adhoc/_old_recall_outcome.note_recall_entries`,
  "No dependents found"), and one `enola check` counted the scripts as 255 new coupling
  edges. The plugin now writes a `.gitignore` holding `*` into the folder, which it creates
  at session start, and at each `cognee-adhoc` run when the folder has none. It takes effect
  with a Cognee server whose enola is 0.5.8 or later, the first that leaves out what a
  `.gitignore` names (cognee #7312); with an older one nothing changes. Scripts already in
  the index leave it with the next index build.
- **A command that changed code other files use asks for a check right away.** In one
  measured session 83 of 112 recorded edits were made by Bash commands (`python`, `perl`,
  `sed -i`), 61 of them stayed `unknown` (`index_behind`), and none led to a message. A
  command's change was asked about only when the code index already held the file as the
  command left it, which it never does right after the command. The diff of the command's
  own change is now made from the file's text before the command (the text kept before it
  for a file git already listed as changed, or the text of the commit `HEAD` named for a
  file that was as that commit has it) and asked about when the index holds that text, by
  hash: the rule an edit tool's change follows. When the
  change is non-trivial, the hook after the command asks Claude to start `cognee-check`,
  and the request now names the symbols that changed and the files that use them, as the
  refusal of a stopped edit does (`` `send_batch` in `app/queue.py` is used in 3 other
  files: … ``). It is asked for the changes of that command only, once per file per turn:
  a change that gets its verdict later, at the end of the turn, was asked about at the
  next command, as "the change your last command made", after the review of the whole
  change had it. Nothing is asked in a subagent, `cognee-edit` and `cognee-check` among
  them. New `handover.check_asked` event. A trivial or unknown change stays silent.
- **The request for the check no longer passes off a stale, cut copy as the item.** After
  the edit subagent returned, Claude was told to give the check subagent "the item, word
  for word", next to the plugin's copy of it: the text the edit subagent was started
  with, cut at 600 characters without a mark. In a real session Claude had changed the
  item while the subagent worked, by a message to it, and the request still showed the
  item as first given, cut in the middle of a sentence. The plugin now keeps each
  message Claude sends to an edit subagent working in the background (`SendMessage` to
  its id; `handover.revised`), and the request shows the first text, then each message
  in order: a message can add to the item or replace it, and nothing in it says which.
  A copy that was cut ends in `[… cut here]`, and Claude is asked for the item as it
  last gave it, in its own full words, not from the copy. A message sent to the subagent
  by a name is not seen. A request whose item is in the plugin's words (a change Claude
  or a command made) is unchanged.
- **A new file and a file the index leaves out get their verdict at the edit.** In one
  measured session 80 of 112 recorded edits were `unknown` with the reason `index_behind`,
  and waited for the end of their turn. Two kinds of them are now settled when they are
  recorded. A code file that an edit tool or a command creates is `trivial` with the reason
  `new_file`: the index holds no content of its path, so no file can use what it has, and
  enola is not asked. A path that was removed and written again still has its earlier
  content in the index and stays `index_behind`. A file the index leaves out, such as a
  test file, is `not_indexed` at the edit when the last finished build started after the
  file last changed and no other build runs or is asked for: the hook before an edit tool
  now keeps when the file last changed, and the hook before a command keeps it for the code
  files git already lists as changed. An edit made while a build runs is still
  `index_behind`: until the server says which index enola answered from, a question about
  the file from before the edit can be answered from the new index without an error
  (cognee #7141). A module a command moves (`git mv`, `mv`) is not a new file: other files
  may use what it holds, so a file a command creates while a code file is gone stays
  `index_behind`. A turn that ends without a review now says `no edit changed code that
  other files used`, since other files may use a new module.
- **A lesson that repeats the checkout's instruction files is no longer given.** In one
  session 3 of the 10 start lessons were paragraphs of the repository's `AGENTS.md`, which
  `CLAUDE.md` imports, so Claude already had them. A lesson whose statement stands word for
  word in `CLAUDE.md`, `.claude/CLAUDE.md` or `CLAUDE.local.md` (of each folder from the
  repository's root down to the session's folder) or in a file they import is now left out at
  session start, on a prompt and on the first read of a file, and logged as
  `coding.lessons_restated`. The server cannot leave it out of its limit yet, so the start may
  give fewer than 10. Claude Code only.
- **An edit that changes no structure is no longer a failed structure check.** For two
  indexes that do not differ (an edit inside a function, the most common one) enola
  answers `**No architectural changes detected.**` with no count of regressions. The
  plugin could not read that, logged `structure.failed` with `no answer in time: not asked
  again`, although enola had answered within a second, and no comparison of that kind was
  ever read: ten in one session. It is now read as "nothing added". `structure.failed`
  for the comparison says what happened: `no answer in time`, `enola's error: …` or
  `answer not read: …`, with the first line of what enola said, masked.
- **The structure check leaves out findings that are not the project's.** A finding about
  a check script under `.cognee/adhoc/` (enola indexes the folder, since it reads neither
  `.gitignore` nor `.git/info/exclude`), and a dead-code candidate that is the `upgrade`
  or `downgrade` of a file in a `versions/` folder, which Alembic calls by name: one was
  given to Claude as `this change added a problem to the structure of the code`. The
  README says how to keep the check scripts out of your own `enola check`.
- **A learning run no longer fails because a hook was sending the session's queue.** One
  drain of the queued capture runs at a time, and a drain that finds the lock taken reports
  the whole queue as remaining at once. A learning run starts at the end of a turn, at the
  moment that turn's hooks drain: in a real session it was refused the lock twice within
  2 s, asked the server to learn without the 54 (then 31) entries a hook sent seconds
  later, and was logged as failed (`coding.learning_run` `ok: false`, `reason:
  incomplete_drain`), 2 runs of 3. The run, which is detached, now waits for the drain in
  progress and sends what it left before it asks the server to learn, within the time a
  background drain already has (`COGNEE_DRAIN_BUDGET_FINAL`). The hooks' own time limit
  (`COGNEE_DRAIN_BUDGET`) is unchanged, and entries the server does not take are still
  reported as `incomplete_drain`.
- **A drain that works for more than 60 s keeps its lock.** The lock counted as left behind
  60 s after the drain began, while a background drain may work for 120 s: another drain
  then took it and sent the same entries again, and the server stored them twice. A drain
  now renews its lock before each entry it sends.
- **A subagent's report no longer costs a recall.** Claude Code submits another agent's
  message, such as the report a background subagent hands back, to the prompt hooks as one
  `<agent-message from="...">` envelope. Nobody typed it, but the prompt hook, which holds
  Claude Code while it runs, sent the report to recall as the question: in one session 14
  of 42 prompts were such reports, three of them among the five slowest lookups (11 to
  20 s), and in coding memory mode each used up a turn and waited up to 2 s for lessons. The
  envelope now joins the ones the hook skips (`recall.lookup_machine_prompt_skipped`,
  `reason: "agent-message"`); text typed after it is still recalled. Prompt capture is
  unchanged: the report is still kept for the session record. In coding memory the turn's
  start commit is still recorded, so the review of the change sees what Claude committed in
  it; a turn that a task notification began now records its start commit too.
- **The prompt store hook no longer asks the server who the user is on every prompt.**
  `store-user-prompt.py` looked up the connection (`connections/me`, then `users/me`, with
  15 s and 10 s timeouts) before it wrote anything. A busy local server took 6 to 25 s to
  answer, on every prompt (median 8 s over 42 prompts), and the pending prompt was written
  only afterwards. The hook is asynchronous, so nobody waited for it, but the answer has
  only two users: a watcher being started (the user id) and the credits of a remote server
  (the tenant id). It is now asked once, by whichever of them runs, after the pending prompt
  is written; with a server on this machine and a running watcher it is not asked at all.
- **The edits area follows `COGNEE_CODING_MEMORY` set in `~/.cognee/.env`.** The hooks of
  the edits area ask `_edit_area` whether the area is on before they load the plugin, and it
  read the process environment only. With the setting in the file alone, which the README
  says is enough, the lessons and the review ran while `edit-track.py` returned at once: no
  edit was stopped or recorded, and nothing said so. `_edit_area` now loads the settings
  file as the rest of the plugin does (`_env_file.load_env_file`: a real export still wins),
  so `COGNEE_CODING_EDITS` and `COGNEE_CODING_EDIT_STOP` count from the file too. A session
  without coding memory still loads nothing else of the plugin at an edit or a Bash
  command; reading the file adds about 2 ms to each of those hooks.
- **Session start follows `COGNEE_LOCAL_API_URL`.** The hooks already read it, but the
  session booted, waited for and registered on `localhost:8011` whatever it said, so a
  plugin pointed at another local port talked to one server while its session identity
  lived on another, and every edit went untracked (`edits-checkout.json` empty, registration
  `401`). Session start and every hook now resolve the server in one order:
  `COGNEE_BASE_URL`, then `COGNEE_LOCAL_API_URL`, then the default (`_local_service_url`).
  The hooks used to check `COGNEE_LOCAL_API_URL` first, so with both set they still split
  from the session; now `COGNEE_BASE_URL` wins in both, as it already did in session start
  and in the remember and search commands.
  **If you set both to different servers, the hooks now use the other one:** prompts and tool
  calls that went to the server in `COGNEE_LOCAL_API_URL` go to the one in `COGNEE_BASE_URL`.
  To stay on the local server, unset `COGNEE_BASE_URL` or set `COGNEE_BACKEND=local`.
- **The enola pause is per server.** After a server could not answer a checkout's enola
  questions, the five-minute pause applied to that checkout on every server, so pointing the
  hooks at a server that has the routes still got no answers until it expired. The marker now
  names the server too.
- **Session start says when the server has no enola routes.** With coding memory on, a
  server whose `/api/v1/enola/refresh` answers 404 (the releases through 1.6.12) leaves
  every edit verdict unknown, so no change is checked or reviewed, and nothing said why.
  The start now shows `Cognee · edits are not checked or reviewed: this Cognee server has no
  code index service (its /api/v1/enola routes answer 404; ...)`, at the first session that
  meets the server and at every session within the pause (the refresh's `no_routes` marker).
- **A large change is checked and reviewed (SDK-2161).** An edit that changed more than
  eight symbols was not asked about: its verdict was `unknown` (`too_many_symbols`), so it
  was never stopped, and the turn ended with "no review: couldn't check who uses the edits".
  A whole-file rewrite or a refactor, the largest changes, were the ones never reviewed. Now
  up to 64 changed symbols are asked about, the module's public classes and functions first,
  then public members, then private ones, in groups of 8; on cognee's own repository
  (4,045 Python files) a 132-symbol file took about 0.5 s. One of them used in another file
  makes the edit non-trivial, and it is stopped as any other; no further group is asked
  then, nor when the hook's time left would not hold one, so a slow server gets no late
  answer. A change that is still `too_many_symbols`, or a code file whose edits in the turn
  add and remove more than 100 lines counted together, now starts the review of the whole
  change, as SDK-2026 had it. Lines are counted for code enola does not read too, from the
  text kept before the edit, and past 2,000 lines without their order. A file an edit or a
  command creates does not count, nor do the edits made to it after; a removed one does.
  A Bash command counts only its own change, first, in up to a second of the server's time:
  against the last commit for a file that had no change before it, and against the
  text kept before the command for one that had, or that the command also committed
  (earlier turns' changes and the user's are not counted again). `edit.classified` logs
  each code file's `lines` and `lines_from`. What is kept before a command goes after 15
  minutes when the command never ends, and all of it at the end of the session
  (`coding.kept_files_cleanup_failed` when that fails). `review.decided` says why (`why`: `shared`,
  `large`), and the review's instructions say "a lot of code" when no edit is known to change
  shared code.
- **A subagent's handed-back answer is read (SDK-2158).** Since Claude Code 2.1.271, in auto
  mode, a subagent ends by handing its answer back with the `SubagentHandback` tool. The
  `Agent` call's `content` then only says that the answer was delivered as a message, and
  SubagentStop's `last_assistant_message` is empty. The plugin found no conclusion list
  there: a check "gave no result", and a review ended "incomplete" although its
  reviewers had finished. `_agent_report` now reads the answer from the call's
  `handbackReport`, or else from the hand-back in the subagent's transcript.
  `handover.returned` and `review.reviewer_returned` say where it was found (`found_in`).
- **The edit, check and review subagents work in the background (SDK-2158).** Claude Code
  2.1.198 and later start subagents in the background and no longer read the plugin's
  request to run them in the foreground. The `Agent` call returned at once, and the plugin
  took that for the subagent's return: no check was asked for. The review ended
  "incomplete" two seconds after its reviewers started, and their returns, which come with
  the turn that brings their report, were lost. Now:
  - the launch is recorded (`handover.launched`). The subagent's SubagentStop reads its
    answer, and the prompt that brings its report asks for the check or shows the check's
    line. When that prompt comes too early, the turn's Stop does it, and holds the turn
    once to ask for the check. The edit subagent's edits, and the files its commands
    change, are recorded under the turn that started it, whatever prompt its hooks
    carry (the one current when they run: in a trial session, a task notification's
    that never had a Stop, so no review covered the change). The check names them, and
    what they did to the structure is told with its return, as in the foreground;
  - a Stop while the edit or check subagent still works says so, and the review of the
    whole change waits for it. It then reviews the edits of every turn that waited. One
    that no longer works and whose return was never seen is told once: "the edit
    subagent didn't return". A return whose telling fails is kept, and told by the next
    prompt or Stop. The turn that started the subagent logs its numbers again at its
    return (`handover.turn_numbers`), with the change counted as handed;
  - a review whose reviewers still work stays open: the user sees "review running in the
    background", and the review ends at the first Stop after they have returned. A
    reviewer's return is found by its `agent_id`. A turn that ends meanwhile, such as a
    new request, is deferred, and the Stop that ends the review starts the review of the
    deferred turns; they leave the list only once that review holds its turn. The fixes
    made in a turn whose prompt brings a reviewer's report (it names the reviewer's id)
    are not reviewed again, as in a turn the review held. A reviewer Claude Code no
    longer lists at work is named "didn't return", not "still working". The Stop decides
    the review's result under the record's lock, from the record as it is then: a
    reviewer's return written at that moment is in the result, or late, its problems
    given with the next prompt;
  - the review's instructions no longer ask Claude for the foreground.

  What still works comes from the Stop payload's `background_tasks`, by agent id, so two
  subagents of one type are told apart: for at most 30 minutes after the launch of the
  edit or check subagent, and the review's time and 2 minutes for a reviewer. Without
  that list, a review ends at the Stop after its hold, as before.
  `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` keeps subagents in the foreground.
- **A subagent that stops twice is read at its last stop (SDK-2158).** In auto mode
  Claude Code asks a subagent that ended without handing its answer back to hand it
  back, and the subagent stops a second time. The plugin kept the first stop of the
  edit and check subagents, which can lack the conclusion list, and a reviewer's second
  stop, with no text, replaced the list of its first: the review ended "incomplete".
  Now a stop without a list and without a hand-back waits for the next one
  (`handover.returned` `final: false`); a hand-back ends the subagent, with a list or
  without. A reviewer that stopped without a list is waited for while Claude Code lists
  it at work, and its later stop keeps the earlier list and is logged with `again`.
- **The work of a subagent in the background counts once (SDK-2158).** The turn that a
  subagent's report starts often begins with a transcript record that has no time. The
  Stop hook then read every subagent transcript of the session as that turn's: one
  edit of the edit subagent started a learning run at each of four Stops of a real
  session. The turn now starts at the earliest time its records carry. A subagent in the
  background works between two turns, and after the last record of the turn that
  started it: each Stop reads the subagents' transcripts up to 2 seconds before it runs,
  keeps that time (`subagents_read_until`, next to the turn's mark), and the next Stop
  reads from there. A subagent's call counts in the one turn that holds its result's
  time, a call that runs across that time included.
- **Edits are classified when enola warns of a stale snapshot, and test files no longer
  hold up the review (SDK-2155).** enola starts its answers with `⚠️ Snapshot may be
  stale: …` after any commit since its last build. The plugin read that line as part of
  the answer, so every edit got `enola_unparseable`, nothing was stopped and no review
  started. The line is now taken off every enola answer, `cognee-enola`'s included. With it
  gone, two features work again in such a checkout: a search for a name the index knows is
  refused once and answered from the index, and a dependency cycle or other structure
  problem an edit added is given to Claude. Both were quiet there before. The line is
  matched by its words; should enola word it otherwise, `edit.classified` logs the start
  of the answer it could not read in `answer_start`. enola
  also leaves test files out of its index, and the plugin took such a file for one the index
  was behind on: Stop waited 10 s for it and ended with "the code index didn't catch up in
  time". A file a finished build has no code of, although that build started after the file
  last changed, is now `not_indexed` and is not waited for, at Stop or by `cognee-enola`;
  `review.index_waited` counts these files as `left_out`. Right after an edit no build has
  seen it yet, so the edit itself is still logged `index_behind`. A file moved or copied by
  a command keeps its old modification time; on Linux and macOS its status-change time
  tells it apart from a file the index left out. On Windows that time is the creation
  time, which a move keeps, so there a moved file is told apart only by the build the
  command's hook asks for.
- **The end of a turn is shown again when the plugin venv is installed (SDK-2156).** The
  Stop hook read its payload and only then imported `_plugin_common`, which re-execs a
  hook into the plugin venv. The new process found stdin empty and did nothing: the
  review's result ("review passed", "review found 1 problem", "review incomplete"), the
  lessons the turn applied and its other lines never reached the chat, and no learning run
  started from that Stop. On one machine 60 of 79 Stops were lost. The Stop hook now
  stays under the interpreter that read its payload, as before SDK-2027; re-execing it
  before the read would risk its output on Windows (SDK-1010). `_plugin_common` also no
  longer re-execs any hook that has already read its payload: the hook goes on under the
  host's interpreter, and `venv.reexec_skipped` names it.
- **A refused git URL is no longer reported as a credentials problem (SDK-2153).** cognee
  1.6.13 answers a git URL with HTTP 403 unless the server runs with
  `ALLOW_HTTP_REQUESTS=true`. Indexing reported that 403 as "unauthorized — check
  COGNEE_API_KEY"; it now quotes the server, which names the setting. The plugin still sets
  neither `ALLOW_HTTP_REQUESTS` nor `ACCEPT_LOCAL_FILE_PATH` on the server it starts.
- **Log lines are stamped to the millisecond (SDK-2022).** Every `ts` in `hook.log`, the
  activity, recall-audit and observer logs and the runner's crash log comes from one helper,
  `_logfiles.log_stamp` (`2026-12-09T10:43:15.482+00:00`), so hooks that run in the same
  second keep their order on one timeline. The `hook_run` record also names its turn
  (`prompt_id`) and its tool call (`tool_use_id`), and `context-record.py` logs its pid, so
  every line can be tied to the run that wrote it.
- **Two hooks that open a new lock file at once no longer fail on Windows (SDK-2025).** On
  Windows, `_file_lock.py` writes one byte into a new lock file and then locks that byte. When
  two processes opened the new file at the same time, Windows refused the second write,
  because the first process had already locked the byte, and Python raised `PermissionError`.
  The second process now skips the write and waits for the lock.

## [1.8.17]

### Removed
- **The plugin writes no permission rules.** `cognee-adhoc --allow` and `--decline` are
  gone. `--allow` added rules to the checkout's `.claude/settings.local.json` that ran
  `cognee-adhoc` and `cognee-enola` and wrote under `.cognee/adhoc/` without a prompt.
  `cognee-adhoc` runs any script, so those rules approved whatever a script did. Check
  scripts now ask for permission each time. In a checkout where `--allow` was used, session
  start takes out exactly the rules it wrote, once, and keeps every other rule and setting;
  it logs `adhoc.allow_rules_removed`.

### Added
- **One line about the check-script prompt.** The first session start in coding mode on a
  machine shows `Cognee · reviewers ask once per project to run their check scripts
  ("don't ask again" in that prompt covers the later ones)`. That answer in Claude Code's own
  prompt saves a rule for the launcher, so later check scripts in the project run without
  asking; the user makes that choice, not the plugin.

## [1.8.16]

### Changed
- **The plugin folder is smaller.** The tests of the hooks module and the changelog
  entries for 1.7.8 and earlier are no longer shipped with the plugin. Both are still in
  the repository: `integrations/tests/claude-code-hooks/` and
  `docs/changelogs/claude-code.md`. Nothing the plugin runs has changed.

### Fixed

- **The Cloud worker no longer checks a server it knows is up (CLO-1811).** It sent an
  authenticated `GET /api/v1/datasets` every 20 seconds while a session was open or recently
  active, and each one kept the tenant's database awake. It now checks only when the answer
  can change something: the server or key changed, the last check did not answer, a send
  failed, or a session shows a failure. A failure is still checked every 20 seconds until it
  clears. Session start checks once when the session's record is older than five minutes.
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
  Cognee Cloud address the plugin never tries a password login. While a key is refused, the
  Cloud worker marks its queue once, looks again for a changed key every 30 seconds, and
  exits when no session is active.
- **The dataset list is asked for at the address each server answers.** Cognee Cloud routes
  `/api/v1/datasets/` and the open-source server `/api/v1/datasets`, and each answers the
  other spelling with a redirect, a second request. The spelling now follows the server.

## [1.8.15]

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
- **A graph recall without a session no longer sends an empty session id (CLO-1780).** The
  server took the empty string as a session, rejected it and logged a warning on every
  prompt; the key is now left out when there is no session.

## [1.8.14]

### Fixed

- **A sync run from the shell finds its conversation (#559).** `/cognee-sync` and the
  forget skill's `cognee-forget.sh sync` run from Claude's shell, which gets no hook
  payload, so the sync did not know which session it belonged to. On Cognee Cloud it
  stopped with `ValueError: unsafe session id`; on a local server it synced a new, empty
  session and left the live one unflushed. It now finds the launch the way a dataset
  switch does: Claude's own session id first, then the process and the working directory.

## [1.8.13]

### Changed

- **You are asked before a repository is indexed.** A session that opens inside a git
  repository holding code that is not in the code graph yet has Claude ask once, with
  your first message: index it, not now, or never for this repository. Nothing is
  submitted without a yes, on a local server or on Cognee Cloud. Until now a local
  server indexed a new repository without asking. The question names the server, and
  a yes covers that server only: the command it gives says which, and how the server
  reads the repository
  (`cognee-index-repo.sh <repo> --server <url> --expect-server local|remote`).
  "Never" is remembered per repository and per kind of server (`--decline`), holds
  against `always` too, and indexing the repository yourself lifts it. `COGNEE_CODE_AUTOINDEX` is now `ask` (default),
  `always` (index without asking) or `off` (never ask, never index); `auto` is read as
  `ask`. Repositories already indexed keep refreshing as before.
- **`always` indexes a repository of any size.** A repository of more than 3000 source
  files used to be skipped without a word. A yes and the index command already indexed
  any size; the question states the size, counting up to 10000 files.
- **A failed index is not recorded as indexed.** A repository counted as indexed as soon
  as the server took the request, even when the run then failed (a repository the
  server cannot clone), so it was never asked about again and recall queried an empty
  dataset. A run that fails while the command waits records nothing; one it did not wait
  for is checked at the next session start. A failed first index is then forgotten and
  asked about again (`always` retries it after a backoff), and a failed refresh is
  submitted again.
- **Runs with nobody to answer are not asked.** Print mode (`claude -p`), the Agent
  SDK, the GitHub Action and scheduled triggers skip the question
  (`code.index_offer_skipped`), and the agent no longer falls back to asking in prose
  when it has no `AskUserQuestion` tool.

### Fixed

- **Indexing a checkout works on Cognee Cloud.** A remote server cannot read your disk,
  and a checkout was either skipped there or submitted as a local path the server
  rejected. It is now indexed by its git remote: the server is sent the `https` URL
  (`git@github.com:org/repo.git` becomes `https://github.com/org/repo`, a token in the
  remote URL is dropped) and clones it, so no file is uploaded. The checkout stays
  linked to that graph, so `--code` searches, the per-prompt code lane and file context
  on `Read` resolve it from the folder, and it is re-indexed at the first session start
  after a push to the default branch (`origin/HEAD`; without it, the remote's only
  branch, `main` or `master`). A checkout that cannot tell which branch that is, such as
  a single-branch clone of another branch, says so instead of silently never
  refreshing; fetching the default branch and `git remote set-head origin --auto` fix it.
  The server must be able to clone the URL without credentials; a
  checkout with no git remote is reported as such instead of being submitted.
- **A code graph is used and refreshed only on the server that built it.** Each graph
  records its server (the URL's scheme, host and port; `localhost` and `127.0.0.1`
  count as one). On any other server (Cognee Cloud after a local index, a second Cloud
  tenant, another local port) the repository counts as not indexed: it is asked about
  there, and nothing is submitted to that server, not even a refresh after a push,
  until it gets its own yes. Code recall, file context on `Read` and `--code` searches
  no longer ask one server for another's dataset. A checkout indexed on several
  servers keeps every graph. Graphs indexed before this release match any server of
  their kind, and are bound to the server of their next refresh.
- **`cognee-index-repo.sh` reads `~/.cognee/.env` the way the hooks do.** A setting kept
  there (`COGNEE_CODE_SERVER_SHARES_FILES`) now decides how the command reads a
  repository just as it decides what the session-start question says.
- **Code-graph settings take effect from the next session on Cognee Cloud.** The
  background worker that runs the startup pass there kept the `COGNEE_CODE_AUTOINDEX`,
  `COGNEE_CODE_SERVER_SHARES_FILES` and `COGNEE_CODING_MEMORY` it was started with, so
  removing `always` could still index a new repository without asking. Each session now
  hands the worker the values its own SessionStart read, and a value the plugin does
  not know means `ask`. A pass that runs only after the session's registration had to
  be retried indexes nothing new: the standing yes may have been withdrawn by then.
- **A repository under a path with non-ASCII characters is found on Windows.** git's
  output was read in the console code page instead of UTF-8, so such a checkout's root
  came back as a path that does not exist, and it was never indexed or refreshed.
- **`cognee-index-repo.sh` no longer reports a local failure as an unreachable
  server.** An error on this machine (the index state or a "never" that could not be
  saved) printed nothing, which the script read as "server unreachable, nothing was
  submitted". It now prints the error.

### Upgrade note

- **A server that is not on `localhost` but reads your files.** Until now such a server
  (a container, a LAN host that mounts the same paths) was sent a repository's path.
  It is now treated like Cognee Cloud and sent the git remote to clone, and a graph it
  built from a path is no longer used or refreshed. Set
  `COGNEE_CODE_SERVER_SHARES_FILES=true` to keep indexing by path there.

## [1.8.12]

### Added

- **`COGNEE_RECALL_ANSWER` — recall the server's answer instead of the retrieved
  context.** The per-prompt graph recall is an `only_context` request: the server
  returns what it retrieved and the agent writes the answer. When a deployment's
  retrieved context is far larger than the 9,000-character injection limit, most of it
  is dropped to fit and the agent answers from a fragment. With
  `COGNEE_RECALL_ANSWER=true` the request asks for the server's completion with its
  sources (`only_context=false`, `include_references=true`) and the answer is injected
  without the context trimming. It is injected as one text: it keeps its line breaks,
  so a table or a source list arrives as the server wrote it, and it is not
  deduplicated against what earlier prompts of the session injected. Off by default; with the variable unset every request
  is unchanged. Each prompt that reaches recall then costs one server-side completion
  and waits for it, so set `COGNEE_RECALL_BUDGET` to cover the answer time and
  `COGNEE_RECALL_MIN_PROMPT_CHARS` to skip short prompts. The guidance request,
  `cognee-search`, pre-compact and the recap skills keep asking for context.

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

## Older versions

Entries for 1.7.8 and earlier are in the repository, outside the plugin folder:
[docs/changelogs/claude-code.md](https://github.com/topoteretes/cognee-integrations/blob/main/docs/changelogs/claude-code.md).
