<div align="center">
  <a href="https://www.cognee.ai">
    <img src="https://raw.githubusercontent.com/topoteretes/cognee-integrations/main/assets/cognee-logo.svg" alt="Cognee" width="260">
  </a>
  <p><strong>Cognee memory for Claude Code</strong> — persistent knowledge-graph memory with automatic capture of prompts and tool traces, and relevant lessons or memories with each prompt.</p>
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
- syncs session memory into graph memory at session end, and at some points during a session

## What this plugin runs, stores and sends

Everything below is the plugin's own readable Python, shell and TypeScript under this
folder. In local mode it also runs the `cognee` package it installs from PyPI, as the
local server (see **Other network calls**).

**Captured.** Your prompts, the tool calls Claude makes (name, arguments and output,
filtered by the [capture controls](#automatic-capture-controls)), and Claude's
answers. Which tool calls are kept depends on the mode:

- With [coding memory](#coding-memory), the local default: every tool call, MCP and web
  results included, except the plugin's own commands.
- Without it: `Bash`, `Agent`, `Write` and `Edit`, and in local mode also `Read`, `Grep` and
  `Glob`. Simple shell lookups that succeed, such as `ls` or `git status`, are left out, and in
  cloud mode also commands that succeed without output.

`COGNEE_CAPTURE_TOOLS` narrows both. Each prompt also carries the folder and the transcript's
path; with coding memory also the branch and the commits.

Common credentials, private keys and database URLs are redacted by pattern before captured text
is stored or uploaded; this is best effort. A tool call is not captured when its path, or a whole
word of its shell command, is on a list of secret files (`.env`, `*.pem`, `id_rsa`,
`credentials.*` and a few more). A call that reaches such a file in another way can be captured,
see [capture controls](#automatic-capture-controls). Text you wrap in `<private>…</private>` is
cut out before the plugin stores or sends anything, but Claude still sees it and can repeat it,
see [private spans](#private-spans). A file given to `remember` is sent unchanged.
`COGNEE_CAPTURE=false` turns automatic capture off; recall and explicit remember keep working.

**What Claude gets.** In cloud mode, by default, the memory that matches each prompt and, when a
recent one is ready, a short digest of the project at session start. In local mode, by default,
lessons learned in earlier sessions and open to-do items: with your prompts, and when a
conversation is resumed or compacted. From a server that may read your files, Claude also gets a
file's lessons when it first reads the file. `COGNEE_CODING_MEMORY=false` brings the recall on
every prompt to local mode instead (see [Coding memory](#coding-memory)). Sessions with that
recall also get a line about the last session, in an indexed repository what the code index knows
about a file before it is read, and before a compaction the recalled memory or, when there is
none, the last turns.

**What Claude is asked.** Mostly in context you do not see, the plugin asks Claude to:

- write a short [credit line](#the-credit-line) under a message that used something from
  Cognee (`COGNEE_CREDIT_LINE=off` stops this);
- write a lesson's tag, such as `[L-3f2a1c]`, next to the step that follows the lesson, and
  check the code first when a lesson may be out of date (`COGNEE_CODING_LESSONS=false` turns
  the lessons off);
- in sessions with the recall on every prompt: search and save memory with Cognee's skills, and
  say "Searching Cognee…" before a search (`COGNEE_PREFER_MEMORY=false` stops this); ask you
  whether to index a new repository (`COGNEE_CODE_AUTOINDEX=off`); use `/cognee-report` when you
  ask how Cognee performs (`COGNEE_REPORT_HINT=false`);
- with `COGNEE_MANAGED_ENDPOINT` set for a server on this machine, and that server down at
  session start, remind you of it when your task needs memory.

The text of the skills applies in every mode. The one of `cognee-remember` says that a plain
"remember this" goes to Cognee, not to Claude's built-in memory. The edit checks and the review
below add requests of their own while you have them on.

**Tool calls it can refuse.** None of Claude's own tools by default. These settings, all off
until you set them, change that:

- *Reads*, with `COGNEE_CODING_READS=true`. It refuses a repeated read of an unchanged file:
  once for the whole file and once for a part of it, in the conversation and again in each
  subagent. It can also answer the first search of the whole repository for a name, the first
  listing of all its files and the first full read of a large code file from the code index
  instead of running them (see [Reads](#reads)).
- *Edit checks*, with `COGNEE_CODING_MEMORY=true`, or in local mode with
  `COGNEE_CODING_EDITS=true` or `COGNEE_CODING_REVIEW=true`. It refuses an edit that changes
  code other files use, and asks Claude to hand the change to one subagent and its check to
  another (see [Edits of a turn](#edits-of-a-turn)). When Claude sends the same edit again, or
  the subagent makes the change, later edits to that file go through for the rest of the turn.
  It can also hold the end of the turn, at most once for each edit subagent that came back, to
  ask for that check.
- *The review*, with `COGNEE_CODING_MEMORY=true`, or in local mode with
  `COGNEE_CODING_REVIEW=true`. It holds the end of a turn and asks Claude to start reviewer
  subagents. When the review's time is over (5 minutes), it refuses every further tool call of a
  reviewer.

The edit checks and the review work only in a repository that a server with access to this disk
has indexed from its folder, so not with Cognee Cloud. The edit checks send that server changes as
diffs, with nothing redacted. The subagents of both use the session's model.

A read, search or edit it refused goes through when Claude sends it again. The subagents that
check and review are meant to test only: the `Write` tool is refused to them outside
`.cognee/adhoc/`, and so are a reviewer's shell commands that change files with git, `sed -i`,
`perl -i`, `tee` or a redirect. That is no sandbox: other commands, such as `rm`, go through. The
plugin also changes two inputs: it sets Claude's `Agent` call for the edit, check and
review subagents to run in the foreground (Claude Code 2.1.198 and later ignores this), and it
runs a reviewer's shell commands in the foreground and ends them when the review's time is over.

**Files the local server can read.** Of your files, only what the plugin sends it and a `.env` in
`~/.cognee-plugin` or your home folder, unless you turn on all of coding memory, the edit checks
or the review, or set `ACCEPT_LOCAL_FILE_PATH=true` yourself. Until a server started that way
stops, any program on this machine can have it read any file you can read: its login is a
documented default, unless you set `DEFAULT_USER_PASSWORD`. `COGNEE_ALLOWED_LOCAL_FILE_ROOTS`
limits it to the folders you list.

**Where it goes.** The plugin sends what it captures to the Cognee server you configure, and
nowhere else. That server passes text on to a model, to build the graph.
- *Local mode* (default): a cognee server the plugin starts on this machine, bound
  to `localhost:8011`. Memory is stored on this machine, unless your settings name a database
  elsewhere. That server sends captured text to the LLM provider you configured (`LLM_API_KEY`,
  `LLM_PROVIDER`) or to Claude Code through the observer below, and to your embedding provider
  (`EMBEDDING_PROVIDER`). **If you set up an LLM but no embedding settings, that is OpenAI, also
  when your LLM is another one or runs on this machine.** With no LLM set up, or with the
  observer, it is a model on this machine.
- *Cloud mode*: your Cognee Cloud instance, or another remote server, at `COGNEE_BASE_URL`,
  authenticated with your `COGNEE_API_KEY` or with a key of its own that the plugin makes with
  it (see [Auth](#auth)). Use an address that starts with `https://`; one without it is called over
  plain HTTP. The status line's credit balance comes from the Cognee platform API
  (`api.aws.cognee.ai`).

The knowledge graph is kept until you delete it (the `cognee-forget` skill, or deleting the
dataset). So are your prompts and answers in the server's search index, and its log of searches;
both go with the dataset. The server drops the rest of a session's raw record about 7 days after
its last entry, unless it is set up otherwise (`SESSION_TTL_SECONDS`). The plugin itself expires no
memory on the server.

**Other network calls.** Local mode installs `cognee==1.6.19` from PyPI into
`~/.cognee-plugin/venv`, and with `uv` again when a plugin update brings another version or your
configuration needs a driver that is missing; a newer cognee found there is kept. Without `uv`
the first install stays. The install is `scripts/session-start.py`, which runs `uv pip install`
with that pinned version (a `uv` already on PATH, or the copy an earlier plugin version left under
`~/.cognee-plugin/uv`), or `python -m pip install` in a venv built from a Python 3.10–3.14 already
on the machine when there is no `uv`. Neither `uv` nor a Python is ever downloaded, and nothing
fetched is piped into a shell. Cloud mode installs nothing.

In local mode, the background idle watcher fetches the `marketplace.json` of the repository your
`cognee` marketplace names from `raw.githubusercontent.com`, at most once an hour, to offer
updates (`COGNEE_UPDATE_CHECK=off` stops this), and tests your `LLM_API_KEY` with a tiny request
to your LLM provider (`COGNEE_LLM_KEY_CHECK=off`). The local server's libraries can also download
public files: a local embedding model, or the tokenizer files of an embedder you set up, from
`huggingface.co`, token tables from `openaipublic.blob.core.windows.net` (with OpenAI models) and
a model price list from `raw.githubusercontent.com`. With no LLM set up and without the observer
below, the server also gets PyTorch from `download.pytorch.org`, `gliner2` from PyPI and its model
from `huggingface.co`. When you store a CSV file, the server's `dlt` library also sends usage
events to its maker (`telemetry.scalevector.ai`; `TELEMETRY_DISABLED=1` stops these too).

A repository that you index by its address, or with a remote server from its folder, is cloned by
the server from its git address. `cognee-report --export-notion` sends a report to Notion when you
run it. The plugin sends usage [telemetry](#telemetry) to Cognee, at `https://test.prometh.ai`,
unless you turn it off, and in local mode the server sends its own to the same address. Beyond
what this section and **Where it goes** name, the plugin itself sends nothing to Anthropic, Cognee
or any third party.

**Claude settings.** The plugin does not change Claude's auto-memory setting unless you ask.
In cloud mode, the button "only Cognee" of the question under the status row, the plugin
option "Turn off Claude's auto memory" (asked when you enable the plugin, off by default) or `COGNEE_DISABLE_AUTO_MEMORY=true` sets `autoMemoryEnabled: false`
in `~/.claude/settings.json` (the option and the variable leave a `true` there alone). To turn it
back on, also after removing the plugin: `/memory`, or delete that line from the file. Existing
memory files are retained. See [Memory preference](#memory-preference).

**Stored locally.** `~/.cognee-plugin/claude-code/` (logs, status markers, buffered
turns, swept automatically; see [Logs and state](#logs-and-state)),
`~/.cognee-plugin/venv/`, `~/.cognee-plugin/api_key.json`,
`~/.cognee-plugin/rejected-api-keys/` (one file per key a workspace refused, named by a
hash of the address and key; the key is paused for 24 hours, and deleting a file, or the
folder, sends it again at once),
your settings in `~/.cognee/.env`, and in local mode the memory itself, in
`~/.cognee/system`, `~/.cognee/data` and `~/.cognee/cache`, the server's log in `~/.cognee/logs`,
clones of repositories you index by their address in `~/.cognee/repos`, and the files of the
observer in `~/.cognee-plugin/observer/`. Models the local server downloads
are kept in `~/.cache/huggingface/`. The check of the auto-memory setting can leave an empty
lock file, `~/.claude/.cognee-settings.lock`. A repository that the local server indexes from
its folder gets a folder `.enola/`, and `~/.enola/` keeps the history of its index. With the edit
checks or the review on, every git repository a session starts in also gets a folder for check
scripts, `.cognee/adhoc/`, which the plugin adds to `.git/info/exclude`.

**Settings it writes.** It can change three things in your Claude Code settings, and touches
nothing else there:

- The `statusLine` entry in `~/.claude/settings.json`, without being asked
  (`COGNEE_STATUSLINE=0` stops this). In a session where the hooks module does not draw the
  status row (an older Claude Code, an organisation that allows only its own mods, or the row
  switched off in `/config` before the conversation began), session start installs the entry that
  draws the line below the prompt, and refreshes it when the plugin moved. In a session whose row
  the module draws above the prompt, session start removes it. An entry whose command contains
  `cognee-statusline` counts as the plugin's own, also one you wrote yourself; any other status
  line is never touched. A change of this entry writes the whole file anew: a symlinked `settings.json`
  becomes a normal file, indented by two spaces, and its permissions can change.
- `autoMemoryEnabled` in the same file, in cloud mode and only when you asked for it (see
  **Claude settings** above). The plugin gives the earlier value back when you take the request
  back or when a session starts in local mode. A value that a version before 1.8.18 turned off
  without asking is given back too, unless version 1.8.2, 1.8.3 or 1.8.4 ran after that: those
  dropped the plugin's record of the change and only told you how to undo it.
- The allow rules that `cognee-adhoc --allow` of a version before 1.8.17 added to a project's
  `.claude/settings.local.json`. With [coding memory](#coding-memory) on, the local default,
  session start takes them out, once.

The `statusLine` entry is in one file for every session, and
each session start writes what its own session needs: with two sessions open at
once where only one has the module (an older CLI beside the Desktop app), the one
with the module removes the entry and the one without puts it back, so the line
below the prompt in the session without the module can go away until its next
session start. When the plugin is not on where you work (you disabled or removed it, or it is on
only in another project) but the entry and the plugin's files are still there, the entry's script
removes the entry and gives back auto memory.

**Claude's own files.** The plugin reads the hook payloads Claude Code sends it, and
transcripts of your sessions:

- At the end of a turn, the `Stop` hook reads the turn's messages of the main conversation,
  to count the [credit lines](#the-credit-line) Claude wrote (`COGNEE_CREDIT_LINE=off` stops
  this).
- With [coding memory](#coding-memory), **on by default in local mode**, the `Stop` and
  `SessionEnd` hooks and the background run that learns from a turn read the transcripts of
  the session and its subagents. They send your Cognee server what was not sent yet: your
  prompts, Claude's final answers and the tool calls, those of subagents included.
  `COGNEE_CODING_MEMORY=false` stops this reading; the hooks then send them as they happen.
  `COGNEE_CAPTURE=false` stops the sending, but your prompts still go to the server as search
  queries.
- With the edit checks or the review on (both off by default), the hooks that follow a
  subagent can read its transcript to find its report.
- The `cognee-report` skill reads transcripts when you ask for a report.

None of the plugin's hooks writes to a transcript. The plugin also reads your Claude Code
settings (`~/.claude/settings.json` and the project's `.claude/settings.json` and
`.claude/settings.local.json`) and the plugin lists in `~/.claude/plugins/`, and sends none of
them, except that the update check asks GitHub for the repository your `cognee` marketplace names.

By itself the plugin does not open Claude's auto memory files. When Claude reads or writes them
with its file tools, those calls are captured like any other. With the edit checks or the review
on, the plugin opens any file just before Claude edits it, a memory file too, and keeps a copy on
this machine, normally until the edit is done (see [Edits of a turn](#edits-of-a-turn)).

In coding memory the plugin also reads the project's `CLAUDE.md` files and what they import, to
leave out lessons they already hold; it compares them on this machine and sends nothing.
Indexing a repository from its folder does send its `CLAUDE.md`, `AGENTS.md` and README to the
server's model, see [Lessons of an indexed repository](#lessons-of-an-indexed-repository).

**Code that runs inside Claude Code.** `hooks/register.ts` is a hooks module (a
[Claude Code mod](https://code.claude.com/docs/en/plugins/mods/overview)) that draws
the memory status row above the prompt (in a terminal and in the Desktop app),
shows what memory is doing while it works, makes the dataset name a picker, draws
Claude's [credit lines](#the-credit-line), asks in cloud mode which memory to use and
serves two tools Claude can call directly. What it reads, writes, starts and sends:

- *Files it reads.* The plugin's own activity marker,
  `~/.cognee-plugin/claude-code/phase/<session>.json`, which the settings hooks
  write, and its own icon, `assets/icon-lavender.svg`. It does not read your
  transcript, your files or Claude Code's memory. The `remember` tool reads
  the size of a file Claude asks it to store, and the script it runs uploads that
  file (see below).
- *What it gets from Claude Code.* The list of your settings, of which it uses the theme, to
  pick a colour that fits; the session's id; and the text of Claude's messages as they are
  drawn, to draw the credit lines in them. Your prompts and Claude's tool calls pass through
  its handlers; of calls to tools that are not its own, they look only at the tool's name and
  the type of a subagent. It stores the session's id, hands it to `switch-dataset.py` (both
  below) and sends nothing itself.
- *Files it writes.* One, `~/.cognee-plugin/claude-code/band/<session>.json`
  (`{session_id, at, plugin}`), and only while the status row is on. It tells
  the plugin's own settings-file status line (`cognee-statusline.sh`) to print
  nothing for that session, so the row is not drawn twice, and session start that the
  session needs no `statusLine` entry. That you saw the tour is kept in Claude Code's own
  store for the plugin. When you answer the question which memory to use, the script below
  keeps the answer in `auto-memory-choice.json` and, for "only Cognee", the earlier value of
  the setting in `auto-memory.json`.
  The state folder is the fixed path `~/.cognee-plugin/claude-code`; `HOME`
  (`USERPROFILE` on Windows) is the only part read at runtime. The scripts below keep their
  state and logs there or elsewhere in `~/.cognee-plugin/`. In the fix dialog, on your explicit
  action, a value you typed is appended to `~/.cognee/.env`, or the file that `COGNEE_ENV_FILE`
  names (created `0600`), through `scripts/_env_file.py --append <NAME>`, the value on stdin, never
  on the command line.
- *Programs it starts.* Only the plugin's own Python scripts, each named in full
  at its call site and started directly, never through a shell, a
  `-c` or heredoc script, or a script name built at runtime. The interpreter is
  the first of `python3`, `python`, `py` that starts (the settings hooks try
  `python3`, then `python`); the one that answered last is tried first. The scripts and when they
  run:

  | Script | When | Network |
  |---|---|---|
  | `scripts/cognee_statusline_render.py --json` | on the events the hooks fire, and every few seconds while a session connects or reviewers work, to draw the row | none |
  | `scripts/switch-dataset.py --list --json --session-key <session id>` | at session start, after `/clear`, `/resume` or a switch, when the picker gets the focus, on `/cognee-dataset` without a name, and again until one listing succeeded | lists your datasets on the Cognee server |
  | `scripts/switch-dataset.py <name> --json --session-key <session id>` | you pick a dataset or run `/cognee-dataset <name>` (`pin` for the dataset in use, `auto`, or a dataset's id when it is named `pin`) | moves the session to that dataset on the Cognee server, creates the dataset when it is new, and starts saving the session you leave; `pin` and `auto` only set the recall mode |
  | `scripts/cognee_search.py <query> <top_k> --graph\|--code [--dataset-id <id> [--user-picked]]` | Claude calls the `search` tool | `POST /api/v1/recall` on the Cognee server, plus `GET /api/v1/agents/connections/me` first when no session id is on record for this launch |
  | `scripts/recall-trim.py --query <query>` | on the search result, before Claude sees it | none |
  | `scripts/cognee_remember.py <text>\|--file <path> --node-set <set>` | Claude calls the `remember` tool | `POST /api/v1/remember` on the Cognee server, then `GET /api/v1/datasets/status` for about 8 seconds; in cloud mode, then the credit balance from the Cognee platform API |
  | `scripts/doctor.py` | you press **run doctor** in the fix dialog | `GET /health` on the Cognee server; with coding memory on, also its `/openapi.json`, your user, your datasets and your delete permission. With the Claude observer, also `GET /health` of its process on this machine. Locally it also asks each candidate Python (the plugin venv's, then the `python3.x` on PATH) for its version, and the venv's for the version of cognee, with fixed one-line `-c` probes |
  | `scripts/_env_file.py --append <NAME>` | you save a value in the fix dialog | none |
  | `scripts/_auto_memory.py --choose cognee\|both` | you answer the question which memory to use | none |

  "The Cognee server" is the one you configured: `COGNEE_BASE_URL` in cloud mode; in local mode
  `http://localhost:8011`, unless `COGNEE_BASE_URL` or `COGNEE_LOCAL_API_URL` names another
  address on this machine. When that server cannot be reached, a memory
  search and a text to remember fall back to `cognee-cli`, if it is installed; that program
  uses its own local store and model provider. These are the same scripts the skills run
  (`cognee-search.sh` and `cognee-remember.sh` are one-line wrappers around them),
  with the same server traffic.
- *What it sends, and where.* The module itself makes no network requests. What
  leaves the machine is the traffic of the scripts above: the search query, or the
  text or file Claude asked to remember, goes to the Cognee server you configured,
  authenticated with your Cognee key; the dataset listing and switch go to the same
  server. In cloud mode the credit balance comes from the Cognee platform API
  (`api.aws.cognee.ai`), asked with the same key.
- *Tool calls it answers.* Only its own two tools, which it registers:
  `mcp__cognee-memory__search` (runs `cognee_search.py`) and
  `mcp__cognee-memory__remember` (runs `cognee_remember.py`), each when Claude calls
  it. `tools: false` in the plugin options leaves both unregistered. Its catch-all
  `tool.call` hook answers nothing: it hands every other call straight on to the
  real tool (`next(e)`) and only watches the activity marker afterwards. A second hook does
  the same for `Agent` calls, to show that reviewers are at work.
- *Environment and settings.* It reads `HOME`, `USERPROFILE` and
  `COGNEE_STATUSLINE_THEME`, and sets no variable. The module writes no settings itself;
  the script behind the button "only Cognee" sets `autoMemoryEnabled: false` in
  `~/.claude/settings.json`. `claude plugin validate` lists the module's hooks, the calls
  it makes and the variables it reads.

**Background processes.** Detached helpers that outlive a hook. In local mode: a setup run that
installs cognee and starts the server, the server itself and a small process that writes its
console log, the idle watcher (update and key checks, shared memory), the exit watcher (status,
last sync) and, when enabled, the Claude observer shim. In cloud mode: one cloud worker. In both:
short runs that save or sync a session, learn from a turn, ask how an index run ended or post
telemetry. All but the server run code from this folder.

**Credentials it reads.** `COGNEE_API_KEY`, `COGNEE_BASE_URL` and `LLM_API_KEY` from
`~/.cognee/.env` or the environment, plus the plugin's own key files:
`~/.cognee-plugin/claude-code/agent_key.json` (the plugin's own identity,
provisioned on your Cognee server) and `~/.cognee-plugin/api_key.json` (a key cached
from an earlier mint). Without a key, `COGNEE_USER_EMAIL` and `COGNEE_USER_PASSWORD`, to log in to
a server that is not Cognee Cloud. With the observer, its own token in
`~/.cognee-plugin/observer/`. `cognee-report` reads `NOTION_TOKEN` or `NOTION_API_KEY` for its
export and `EVAL_MODEL_API_KEY` for its outcome test, when you run those. The order is under
[Auth](#auth).

The API key goes to the Cognee server you configured and, when that server is not on this machine,
to the Cognee platform API for the credit balance, also when you host the server yourself (`COGNEE_PLATFORM_API_URL`
names another address). The LLM key goes to the local server's process, and from there and from
the plugin's key check (see [Status line](#status-line)) to your LLM provider. The server also
uses it for embeddings when you set no `EMBEDDING_API_KEY`: **with no embedding settings, the key
of another LLM provider is sent to OpenAI too** (with `LLM_PROVIDER=custom`, no key is sent). The
local server starts with a copy of your shell's environment, and cognee also loads a `.env` file it
finds in `~/.cognee-plugin` or your home folder.

**Your Claude subscription.** In local mode with no LLM key or provider set (or with
`COGNEE_LLM_OBSERVER=true`) and the `claude` CLI installed, the server's own LLM calls (cognify,
improve) run as `claude -p --safe-mode` under your Claude Code login and count against its usage:
your subscription, or the account Claude Code is set up to bill. The plugin does not read your
login: that `claude` process finds it the way Claude Code always does. Session start says so every time it is in use;
`COGNEE_LLM_OBSERVER=false` turns it off from the next start of the local server. Details under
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

On startup you should see a "Cognee · connected" system message.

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

Turn it off with `COGNEE_SHARED_AGENT_MEMORY=false`. An agent identity the plugin already has then
gets separated, per-plugin memory (name-addressed, agent-owned datasets); a new install runs as
your user instead (see the table below). Opting out removes the agent from the shared role — it can no
longer read or write your datasets, but keeps the `delete` right it got on the dataset it used
with [coding memory](#coding-memory) on — and starts it on a private dataset; it does not move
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

**Self-hosted deployments on loopback:** when the configured URL is a loopback address (`127.0.0.1`, `localhost`) and the server is down at session start, the plugin normally boots its embedded local server on that port. If the URL actually belongs to an externally managed deployment (docker compose stack, systemd service), set `COGNEE_MANAGED_ENDPOINT=true`: an outage is then reported instead of silently booting an unrelated fallback instance over the deployment's port. The row above the prompt and the status line show a red `✕ (unreachable)`, for 30 minutes after the last check, and Claude is told that memory is offline for the session. There is no chat line for it; a session that shows neither the row nor the plugin's status line only learns of the outage from Claude.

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

## Coding memory

Coding memory is a mode built for the server's coding distillation (`DISTILLATION_MODE=coding`,
cognee PR #6568). It has three parts: the [lessons](#lessons-at-the-moments-they-matter), the
[edits](#edits-of-a-turn) area, which can refuse an edit once, and the review of the whole
change at the end of a turn, which asks Claude to start reviewer subagents. With nothing set, a
local session gets the lessons only. The other two hold up Claude's work and use its tokens, so
they run only when you ask for them.

| `COGNEE_CODING_MEMORY` | Lessons | Edits and review | Recall on every prompt |
|---|---|---|---|
| unset, local mode | on | off | off |
| unset, cloud mode | off | off | on |
| `false` | **off** | off | on |
| `true` | on | on | off |

Local mode means no server address, or one on this machine such as `http://localhost:8011`
(`COGNEE_BASE_URL`, else `COGNEE_LOCAL_API_URL`), or `COGNEE_BACKEND=local`. Set the variables in
the environment or in `~/.cognee/.env`.

**`false` turns the lessons off too.** It is not only a switch for the coding features: Claude
then gets no lessons, and the recall on every prompt, which can find what earlier sessions
stored, takes their place. The lessons are useful without the edits and the review as well. To
have the lessons alone:

- in local mode, leave `COGNEE_CODING_MEMORY` unset;
- in cloud mode, set `COGNEE_CODING_MEMORY=true`, `COGNEE_CODING_EDITS=false` and `COGNEE_CODING_REVIEW=false`.

To add one part to the default in local mode, set `COGNEE_CODING_EDITS=true`, or
`COGNEE_CODING_REVIEW=true`, which turns on the edits area too because the review reads its
record. With coding memory off, nothing below applies.

**By default, only lessons, open to-do items and the request for the credit line are added while
the agent works.** No trace per tool call, no recall per prompt, no file context on `Read`, no
pre-compact anchor, no session-start steer or recap, no
code-graph indexing and no `improve` every 150 entries; see
[Lessons](#lessons-at-the-moments-they-matter) for what Claude does get. The edits area and the
review add requests of their own while they are on, and so does
the [reads](#reads) area (off unless `COGNEE_CODING_READS=true`), which also runs in coding memory: with
`COGNEE_FILE_CONTEXT_SCOPES=code,graph`, a search, `git log` or `git blame` can still get notes
from memory. Claude's native auto memory is handled as outside coding mode: left alone unless
you asked the plugin to turn it off (see [Memory preference](#memory-preference)).

**Each request is sent once, at its end.** The `Stop` hook (`send-unit.py`) reads the
transcript and queues:

- every tool call not sent yet, as a `trace` entry: failed calls, reads and `ls` included,
  with the same byte caps as per-call capture. Only what the
  [capture controls](#automatic-capture-controls) exclude and the plugin's own commands are
  left out, and everything is redacted. Subagent calls come from the session's `subagents/` transcripts.
- one `qa` entry: the request, the final message (at most 8,000 bytes) and the context
  `{"cwd", "transcript_path", "date", "start_commit", "end_commit", "branch"}`.

At session end the `SessionEnd` hook reads the transcript once more and queues what the last
`Stop` did not send.

Each entry carries the time of its event (`time`; `prompt_time` on the QA entry), and the server
pairs calls to requests by time. Calls are remembered by id, so when the agent stops twice for
one request (a background task finished, a stop hook made it continue) the second `Stop` sends
only the new calls, with a QA entry marked as a continuation. Entries go through the existing
queue (the cloud spool in cloud mode, the replay buffer otherwise), so nothing is lost while the server is
down. `improve` runs at session end (after the queue is drained), once a day in long sessions
(`COGNEE_IMPROVE_COOLDOWN`), and right after a turn that holds a learning signal
([Learning from a turn](#learning-from-a-turn)). With a server on this machine every `improve`
carries the session's checkout, so the server can judge and stamp the lessons it writes. A
server refuses a path from an API request unless it runs with `ACCEPT_LOCAL_FILE_PATH=true`.
The plugin sets it on a server it starts only when you asked for coding memory
(`COGNEE_CODING_MEMORY=true`, or the edits or review switch), unless you set the variable
yourself. **With it, every client that can log in to that server can have it read any file you can
read**, and the login of the local server is the documented default password unless you set
`DEFAULT_USER_PASSWORD`. Without it, which is the default, lessons are stored without being
judged against your code and none are found by file. When you asked for coding memory and the
server still cannot read the checkout, session start says
`Cognee · lessons are not checked against your code`. When the server fails on a request with the
checkout (HTTP 5xx), the plugin asks again without it: Claude gets the lessons unchecked and none
by file, and the same line names the HTTP status, once per session.

#### Lessons of an indexed repository

When a repository is indexed from a folder, cognee writes its first lessons from its `CLAUDE.md`,
`AGENTS.md` and README, with the server's LLM. It does so only when it is asked to
(`extract_first_lessons`, cognee PR #7400). In coding memory the plugin asks for them, stores them under the project
of its sessions, and gives them with the project's other lessons. **Writing them makes model calls
and sends these files to the model:** `CLAUDE.md`, `AGENTS.md` and the README of its root,
and the `CLAUDE.md` and `AGENTS.md` of its sub-folders. The server reads them again only when one
of them changed, and stores at most 20 lessons. They are in the dataset of the
code graph, so each lessons request then has one more. A repository that was indexed by an earlier
version gets them the next time it is indexed after its code changed. A repository that is cloned
from a URL gets none.

#### The mode of the shared server

Your settings alone decide what a session gets, not the server and not whether the repository is
indexed. A project has lessons once Cognee has learned from its sessions. Until then Claude gets
none, and what the plugin stored before can still be searched for.

Every Cognee plugin on this machine uses the same local server, on `localhost:8011`.

**With cognee that takes the mode per call** (1.6.19 and later, cognee PR #7400), each session of coding memory names
its mode with every tool call it sends and with every `improve`. It makes coding lessons on any such server, whoever started it, and the sessions of the
other plugins on that server learn as they always do. The server the plugin starts stays in the
default mode.

**With an older cognee,** a server has one mode for everybody and keeps it until every session that
uses it has closed. Claude Code then starts it in coding mode by default; Codex, Cursor and
Antigravity do so only with `COGNEE_CODING_MEMORY=true`, and Hermes always starts it in normal
mode. New coding lessons are made only in coding mode. Session start reads the server's mode from
its `/health` (`modes.distillation`, cognee PR #7204), else from the record the plugins keep of
the servers they start. When it differs from the session's, it names both modes and how to end the
mismatch. It never restarts the server, because other sessions use it.

Codex, Cursor and Antigravity say at session start when they join a server in coding mode,
because their memory learns less while it runs: no learning from feedback on their answers, and
new lessons only when a session ends. To have one mode for all of them, set it in
`~/.cognee/.env`, which Claude Code, Codex, Cursor and Antigravity read:

| Goal | Setting |
|---|---|
| Normal mode everywhere, with the recall on every prompt and no lessons: the behaviour before this default | `COGNEE_CODING_MEMORY=false` |
| Coding mode in every plugin except Hermes, which does not read the setting | `COGNEE_CODING_MEMORY=true` |

The running server keeps its mode until it restarts. Close every session that uses Cognee
(the server stops on its own when the last one closes) and start a new one, or run the
`kill <pid>` that the session-start note names.

The first session that gets the lessons by default says so once, with both settings.

### Lessons at the moments they matter

A lesson is a short statement about the project that Cognee learned in an earlier session, for
example "Run the plugin tests with `ENV=test pytest`". Claude gets lessons at three moments
(SDK-2027), each from the server's lessons request (`POST /api/v1/datasets/{id}/lessons`), and
the user sees a line about them. The start of a conversation lists every lesson; the other
lines quote the first lesson and count the rest:

| Moment | What Claude gets | What the user sees |
|---|---|---|
| Start of a conversation | Up to 10 lessons of the project and the to-do items earlier sessions on this branch left open. A new conversation (a fresh start or `/clear`) has asked nothing yet, so its first prompt gives them, the nearest to that prompt first, with no cutoff. A resumed session and a compaction get them at session start, the most used first. When the server is not up at session start, the first prompt gives them. | `Cognee · shop · 12 lessons · 1 open item`, then one line per lesson with when and from what it was learned (`learned 3 Dec from a session on main`, or `from README.md` for a lesson written from the project's Markdown), then the open items |
| Each prompt | The project's lessons within distance 0.5 of the prompt (`COGNEE_LESSON_CUTOFF`) that the conversation has not got yet, at most 3 | `Cognee · 2 lessons for this prompt: "…" and 1 more`; nothing when no lesson matches |
| The first read of a file in a context | The lessons stamped on that file. When the [reads](#reads) area refuses the read as a repeat, or answers it with the file's map, the lessons come with that answer | `Cognee · 1 lesson for queue.py: "…"` |

- **Once per context.** The main conversation and each subagent are contexts of their own
  (`sessions/<id>/contexts/`): a context gets a lesson at most once, and a second read of a file
  asks nothing. A subagent's line is shown when the turn ends. Only the `Read` tool gives a
  file's lessons: a file that Claude reads with `cat`, `head` or `sed -n` gets none.
- **Not what Claude already has.** A lesson whose statement stands word for word in one of the
  checkout's instruction files is not given at any of the three moments, because Claude Code
  gives Claude those files itself: `CLAUDE.md`, `.claude/CLAUDE.md` and `CLAUDE.local.md` of
  each folder from the repository's root down to the session's folder, and the files they
  import (`@AGENTS.md`), up to four imports in a row. The server still counts such a lesson and takes it into its limit, so
  the start may give fewer than 10 (`coding.lessons_restated` in the log names them).
- **Stamps.** A lesson stamped on code says what happened to that code since: `(code changed)`,
  `(moved to worker.py)`, `(code removed)` or `(several matches)`. `(code may have changed)`
  means that the code's file changed after the server's last code index, so the server could
  not check the code yet. Only a server on this machine can read the checkout, so only there
  are stamps checked. The first read of a file sends the file's path, relative to the
  repository (`src/queue.py`), to any server, remote ones included.
  A server that names the files with a stamped lesson in its answers at session start and on
  each prompt (cognee #7313) is asked only on the first read of those files; a lesson stamped
  during a session is found by file from the next prompt on. A server that does not name them
  is asked on the first read of every file.
- **Other datasets.** A project's lessons are in the dataset of the session that learned them,
  which is another one after a switch (`/cognee-memory:cognee-switch-datasets`). The plugin
  records, on this machine, the datasets a learning run of the project was sent to (the last 6,
  per server), and while recall is auto each of these moments also asks those for the project's
  lessons. So a session gets them whichever dataset it writes to, and a project that learned in
  one dataset costs no extra request. While recall is restricted to a dataset, only that one is
  asked. The record is local: lessons that a session on another machine learned in another
  dataset are not found this way, and neither are those learned before this version.
- **Other projects.** While the project has no lessons of its own, each prompt asks for lessons
  of the user's other projects, from the datasets recall may read: only lessons that name no code,
  at most 5, within distance 0.8 (`COGNEE_LESSON_CROSS_CUTOFF`). They are shown with their
  project: `Cognee · 1 lesson from cognee: "…"`.
- **Applied lessons.** Every lesson carries a tag, `[L-3f2a1c]` (the start of its id), and
  Claude is asked to write the tag where it follows the lesson. When a turn ends, a lesson counts
  as used when the turn's text (Claude's or a subagent's) cites its tag in brackets. A bare
  `L-3f2a1c` does not count, and neither does running a command the lesson quotes. A turn that a
  task notification or a message from another session started reads only what came after the
  previous turn, so an earlier citation is not counted again. The user sees `Cognee · applied "…"` and the server adds
  one to the lesson's use count (`POST …/lessons/use`), which orders the start list of a
  resumed or compacted session.
- **Waiting.** Inside a turn, all the requests of one hook share one limit: 2 s
  (`COGNEE_HOOK_SERVER_WAIT`), or 8 s for the first prompt when it has to give the start
  lessons, which is the first prompt of every new conversation. Before a `Read`, the reads
  area and the lessons share that limit, and on a prompt the
  lessons are asked before the result of the last learning run. A late answer gives nothing,
  and the prompt or the read goes through. It also pauses the requests for lessons for 60 s,
  so that a slow server does not hold up every prompt and every first read. A file whose
  lessons came too late is asked for again on its next read after the pause.
- **Lines.** The lines about lessons count against the four lines that a turn shows (see
  [Logs and state](#logs-and-state)). A line about lessons given, applied or learned may use all
  four places; `learning from this turn` is a routine line and uses only the first two.
- **Server.** The lessons request needs a cognee server with the capability `coding_lessons_v1`
  (SDK-2023). On an older one no lessons are given and session start says `Cognee · lessons are
  off`. `COGNEE_CODING_LESSONS=false` turns all of this off.

### Learning from a turn

A learning run (`improve`) normally waits for the end of the session. When a turn ends, two
signals in its tool calls start one in the background, with no model involved:

- **A command was fixed:** a command failed and a later run of the same program in the turn
  passed (`pytest`, then `ENV=test pytest`). Programs that answer with exit code 1 (`grep`, `rg`,
  `test`, `diff`, `cmp`) do not fail that way, and a call that never ran (denied, or blocked
  before it started) has no exit code and is not a failure.
- **A change reached a file that uses it:** Claude edited a file and also a file that imports it
  (Python and JavaScript/TypeScript imports, read from the edited files). Tests are left out,
  since a test changes with its code in most turns.

The user sees `Cognee · learning from this turn (a command failed, then passed)`, and later, on
the first prompt after the run reported, `Cognee · learned "…"` when it stored a lesson. A run
that stores nothing is silent. Before it asks the server to learn, the run waits for the
session's queued capture to reach the server: for a hook that is sending it at that moment,
then for what that hook left, for up to `COGNEE_DRAIN_BUDGET_FINAL` (120 s). What is still queued
after that is tried up to twice more, each try with the same limit, so on a very slow server a run
can take about 6 minutes before it asks. A project runs one learning run at a time and at most one every
10 minutes (`COGNEE_LEARNING_GAP`, seconds); a turn that signals inside that time is learned
from at the end of the session, like every turn without a signal. `COGNEE_LEARNING_SIGNALS=log`
only logs the signals (`coding.learning_signal` in `hook.log`), and `off` ignores them.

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
`~/.cognee-plugin/claude-code/coding/`.

**Check scripts.** A check script is a short throwaway script that tests a change. It lives in
`.cognee/adhoc/`, which the plugin adds to `.git/info/exclude` so git never lists it, and in
which it writes a `.gitignore` holding `*` (at session start and at each run, when there is
none) so the code index leaves the scripts out: a Cognee server whose enola is 0.5.8 or later
reads that file, an older one indexes the scripts as the repository's code. A script runs
through `~/.cognee-plugin/claude-code/bin/cognee-adhoc <script>`, which stops a script after 100
seconds (`--timeout`, `COGNEE_ADHOC_TIMEOUT`), and stops it too when the command itself is
stopped. The limit is below the 120 seconds after which Claude Code's shell tool ends a command.
The command refuses a script that git tracks: it
came with the repository, so nobody in this checkout wrote it. It also refuses when git cannot
say, for example with a damaged index. The reviewers of the whole change (below) write and
run check scripts, and each run asks for permission as usual: the plugin writes no permission
rules. The first check script in a project gets Claude Code's own prompt, and its "Yes, and don't
ask again" answer saves `Bash(~/.cognee-plugin/claude-code/bin/cognee-adhoc *)`, which covers the
later ones there; `cognee-enola` is asked about once in the same way. The first session start in
coding mode on a machine says so in one line: `Cognee · reviewers ask once per project to
run their check scripts ("don't ask again" in that prompt covers the later ones)`. Versions before 1.8.17 offered `cognee-adhoc --allow`, which added allow rules to the
repository's `.claude/settings.local.json`; in a checkout where it was used, session start takes
out exactly those rules once and leaves every other rule and setting alone.

**Review of the whole change.** When Claude is about to finish a turn that changed code other
files use (a non-trivial edit), the plugin holds the end of the turn once and tells Claude to
start reviewers: subagents that test the change as a whole before Claude answers. The user sees
`Cognee · reviewing 3 changed files before Claude finishes (behaviour, cross-system)`. A large
change is reviewed too, whatever its verdicts: a code file whose edits in the turn add and
remove more than 100 lines, counted together, or an edit that changed more symbols than the
plugin asks about (64) without one of those it asked about being used in another file. A
file an edit or a Bash command creates in the turn does not count, nor do the edits made to
it after. A Bash command counts only the change it made: the plugin keeps, before every
command that may write, the text of the code files that already have changes not committed
(at most 4 MB in all, each file up to 1 MB). Changes from earlier turns and the user's own
are not counted again, and neither is a change the command also commits. A file the
command put back as the last commit has it counts 0. The lines of a code file that is
removed count: removing a code file of more than 100 lines starts the review. A file of
more than 2,000 lines is counted without the order of its lines, so a line that only
moved does not count.

Each reviewer gets the user's request and the review's inputs, a file the hook writes once when
it holds the turn (`sessions/<id>/review-inputs/<hash>.json`): the commit the turn started from,
every file the turn changed, the check scripts this turn ran, with their arguments and exit
codes, and what the edit and check subagents of the turn concluded. Each run is marked `stale`
when one of the changed files no longer has the content it had when the script started
(`cognee-adhoc` keeps the hashes of the session's changed files with every run): such a script
tested other code, so a reviewer runs it again only as a starting point, and a recorded script
that fails now is never a problem by itself. Each entry of `checks` has the files it is about
and `unchanged`, whether they still have the content they had then: a conclusion that passed
on unchanged code is not tested again. The last 20 returns are given, each with at most 20
conclusions, the problems first; `checks_dropped` and `conclusions_dropped` count the others. The reviewers compare the code with that commit (`git diff <base_commit> -- <files>`),
so a commit Claude made in the turn is still part of the change, and so are the files past the
first 20 that Claude is shown. The commit is the one the prompt hook recorded for this prompt;
without that record it is `HEAD` at Stop, which misses what the turn committed. The security
check below reads the same diff. The inputs of the last 8 held turns are kept.

- The **behaviour** reviewer (`agents/cognee-review-behaviour.md`) checks that the change does
  what was asked. It runs again the check scripts in the inputs, as a starting point, and the
  project's tests that reach the change. It is not asked for when the change is reviewed only
  because it touches code other files use (not because it is large) and the check subagent has
  already tested every file with such an edit as it is now: the check was given the file by
  name, its conclusion list has at least one `passed` and neither a `problem` nor an
  `unchecked`, and the file still has the content it had for that check. The user then sees
  `Cognee · reviewing 3 changed files before Claude finishes (cross-system)`.
- The **cross-system** reviewer reads the whole diff, finds data that other components read or
  write, and runs a check script for each such component.
- The **security** reviewer is asked for only when the diff touches permissions, which user sees
  which data, file or network access, or deletion. The hook decides that from the changed lines
  and paths, with no model: names such as `permission`, `role`, `tenant`, `password` or
  `api_key`, calls such as `open(`, `os.remove`, `subprocess.run`, `requests.get`,
  `httpx.AsyncClient(` or `DELETE FROM`, and paths such as `auth/` or `permissions/`. Only code
  that can decide or reach something counts: not a test or a document (`.md`, `.rst`, `.txt`),
  and in a code file not a comment, a plain `import`, a sentence of a docstring, the sentence
  a string holds (for the names; one name in quotes, as in `user["role"]`, counts), or a module
  used only as a type (`httpx.Request`). A configuration file and a line with an SQL statement in
  capitals count as they are, and so does any line the hook cannot place.

The reviewers only test: they read, search and run commands, and write check scripts under
`.cognee/adhoc/` of the git checkout. The Write tool is refused anywhere else, and so is a Bash
command that changes the project as its words show: a git command that changes the working tree
or git state (`git stash`, `checkout`, `restore`, `reset`, `commit`, …), `sed -i` or `perl -i`,
and `>`, `>>` or `tee` into a file outside `.cognee/adhoc/`. That check reads the command's text,
so it is not a sandbox: a script that writes files, or a command inside `bash -c "…"`, is not
seen. The reviewers run with the session's model, and at most 30 turns each. In the background,
Claude Code's default (see [the edit and check subagents](#edits-of-a-turn)), Claude's turn ends
while they work: the user sees `Cognee · review running in the background (behaviour,
cross-system)`, each reviewer's report reaches Claude as a message, and the review's result is
shown at the end of the first turn after they have all returned. A turn that ends while the
review waits, such as a new request, is reviewed after it: the turn that shows the result
starts the review of those turns. Not the fixes Claude makes when a reviewer's report comes:
they handle the review's results, as in a turn the review held.
A review has 5 minutes (`COGNEE_REVIEW_LIMIT`, in seconds). Each Bash call of a reviewer is
stopped when that time is over, and so is each `cognee-adhoc` run in it; after it, every tool
call of a reviewer is refused, with the instruction to write its conclusion list and to mark what
it did not test as `unchecked`. A reviewer that is writing its answer is not interrupted, so a
long answer can end after the limit.

Claude is told to fix each problem a reviewer proved with a test, or to say why not, and to name
each one in its answer. The turn is never held a second time. When it ends, one line gives the
result:

| Line | When |
|---|---|
| `Cognee · review passed · 5 conclusions tested (behaviour, cross-system)` | every reviewer returned, none proved a problem, and at least one conclusion was tested |
| `Cognee · review found 2 problems · "retries stop after the first failure" (behaviour, cross-system)` | the count and the first problem |
| `Cognee · review reached its 5 min limit · 1 problem, 2 passed, 3 unchecked` | a reviewer's tool call was refused at the limit |
| `Cognee · review incomplete · cross-system passed, behaviour gave no readable list` | a reviewer did not return (`still working`, or `didn't return` when Claude Code no longer lists it at work in the background), was not started (`didn't run`), or ended without a conclusion list the plugin could read. Each reviewer that was asked for is named with its outcome. A problem a late reviewer proves is given to Claude with the next prompt |
| `Cognee · review incomplete · no conclusions tested` | every reviewer returned a list, but none of them tested anything: each conclusion is unchecked, or the lists are empty |
| `Cognee · review didn't run: Claude started no reviewer` | Claude ended the turn without starting the reviewers |
| `Cognee · no review needed: no edit changed code that other files used` | the turn made only trivial edits, none of them large |
| `Cognee · no review: couldn't check who uses the edits in sender.py` | no non-trivial edit and no large change, and some edits the code index could not classify, a file its index leaves out among them (enola leaves out test files). It ends in `(the code index is not working)` when the server could not use the index at all |
| `Cognee · no review: the code index didn't catch up in time for sender.py` | no non-trivial edit and no large change, and the index was behind for some edits. The hook waits for it once, at most 10 s (`COGNEE_REVIEW_INDEX_WAIT`), and all the review does at one Stop keeps to 15 s, below the hook's limit. A file the index leaves out is not waited for, nor named here |

The review's start and every result but "passed" are always shown, whatever else the turn showed.
When the user interrupts a turn while its review runs, the next prompt closes that review
(`review.result`, outcome `interrupted`). While a review runs, the status row
says which reviewer is working and which has returned
(`review: behaviour working, cross-system returned`). The proved problems are stored with the
turn (`sessions/<id>/review.json`) and in `hook.log` (`review.problem`, with secrets masked).
A turn in which a reviewer proved a problem also starts a learning run when it ends, like a
command that failed and then passed
(`Cognee · learning from this turn (a review proved a problem)`).

The review runs only when you ask for it, with `COGNEE_CODING_MEMORY=true` or in local mode with
`COGNEE_CODING_REVIEW=true`. It is off with `COGNEE_CODING_REVIEW=false`, with Cognee Cloud, and in a checkout that
is not indexed from this disk. It reads the plugin's record of the turn's edits and their
verdicts (trivial, non-trivial or unknown), so it also needs the edits area
(`COGNEE_CODING_EDITS`): without that record, nothing is held and nothing is shown.

## Hooks

| Hook | Behavior |
|---|---|
| `SessionStart` | mode select, identity setup, dataset readiness, watcher bootstrap; after `/clear` or a compaction, `context-record.py` also empties the record of reads (Claude Code waits for it) |
| `UserPromptSubmit` | dataset-scoped context lookup + async prompt staging; in [coding memory](#coding-memory), the [lessons](#lessons-at-the-moments-they-matter) for the prompt instead of the lookup; `review-hook.py` closes a review whose turn was interrupted and hands Claude a problem a reviewer proved after its turn had ended; `edit-handover.py` tells Claude what an [edit or check subagent](#edits-of-a-turn) that worked in the background returned |
| `PreToolUse` (`Read`) | [reads](#reads), only with `COGNEE_CODING_READS=true`: a read of unchanged content this context already read is refused once, and a first full read of a large code file gets the file's map from the code index. Otherwise [file-scoped context](#file-context-on-read): code-graph facts about the file about to be read, injected as `additionalContext`. In [coding memory](#coding-memory), the [lessons](#lessons-at-the-moments-they-matter) stamped on the file instead, also with a refusal or a map |
| `PreToolUse` (`Bash`, `Grep`, `Glob`) | [reads](#reads), only with `COGNEE_CODING_READS=true` (otherwise every call goes through untouched): `read-gate.py` refuses a `cat`, `head` or `sed -n` that repeats a `Read`, answers a search for a name and a listing of every file from the code index, and, with the `graph` lane of `COGNEE_FILE_CONTEXT_SCOPES`, adds matching memory notes to eligible text searches, `git log` or `git blame` (Claude Code waits for it); every other command goes through untouched |
| `PreToolUse` (`Read`, `Grep`, `Glob`, `Bash`, `Write`, `Agent`) | in [coding memory](#coding-memory), `review-hook.py` acts on a reviewer's tool calls only: the time limit, the write limit, the time left for a Bash call, and a reviewer started in the foreground. Every other call leaves at once |
| `SubagentStart`, `SubagentStop` (reviewers) | `review-hook.py` records which reviewer is working and the conclusion list it returned |
| `PreToolUse`, `PostToolUse` (`Agent`), `SubagentStop` (`cognee-edit`, `cognee-check`) | in [coding memory](#coding-memory), `edit-handover.py` asks for the edit and check subagents to run in the foreground, asks for the check when the edit subagent returns and shows the check's result; for a subagent in the background it reads the answer when the subagent ends |
| `PostToolUse` (`SendMessage`) | in [coding memory](#coding-memory), `edit-handover.py` keeps a message Claude sent to an edit subagent working in the background, for the request for the check. In a session that started no such subagent it leaves at once |
| `PostToolUse` | async trace write; `context-record.py` also records the lines each `Read` returned (Claude Code waits for it) |
| `PreToolUse` and `PostToolUse` (`Edit`, `Write`, `NotebookEdit`, `MultiEdit`) | [edits](#edits-of-a-turn): `edit-track.py` keeps the file before an edit and records the change with its verdict after it (Claude Code waits for both). For Bash the same is done inside `read-gate.py` and `context-record.py`, so that a command starts no third hook |
| `Stop` | assistant answer write + credits refresh; in [coding memory](#coding-memory), `send-unit.py` sends the request instead, and `turn-summary.py` counts the [applied lessons](#lessons-at-the-moments-they-matter) and starts a [learning run](#learning-from-a-turn) when the turn holds a signal; it may first hold the end of the turn once to ask for the check of a change an edit subagent made in the background, or for the review of the whole change |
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

In sessions with the recall on every prompt (cloud mode, or `COGNEE_CODING_MEMORY=false`),
relevant memory is recalled into context on each `UserPromptSubmit`, and the `SessionStart`
hook gives Claude a short instruction that you do not see: "Use cognee-search for memory and
cognee-remember to save it. Before searching, say 'Searching Cognee…' in progress text.", and
while the credit line is on also "Briefly credit recalled memory only when used."
With coding memory on, the local default, there is no such instruction. In every mode, the
`cognee-remember` skill tells Claude that a plain "remember this" goes to Cognee and not to
Claude's built-in memory.

The plugin does not change Claude Code's auto-memory setting unless you ask. The two
memories work side by side. In cloud mode, while both are on, a line under the status row
asks once whether to keep both or use only Cognee; it stays until you press a button, and
nothing changes before that. "Only Cognee" turns Claude's auto memory off from the next
session, also when the settings file says `true`; the answer is kept in
`~/.cognee-plugin/claude-code/auto-memory-choice.json`. Where the hooks module does not load,
or its row is switched off, the first session start says once that both memories are on. An app
other than a terminal and the Desktop app can show neither; nothing is changed there, and the
option and the variable below work.
You can also turn on the plugin option "Turn off Claude's auto memory" (Claude Code asks
for the plugin's options when you enable it; it is off by default) or set
`COGNEE_DISABLE_AUTO_MEMORY=true`, which wins over the option when set. In cloud mode,
SessionStart then sets `autoMemoryEnabled: false` in `~/.claude/settings.json` when you have not
chosen a value, and says so with how to undo it. An explicit `true` is preserved and reported once.
The change takes effect next session.

**Turning it back on.** After "only Cognee": `/memory`. Otherwise turn the option off (or unset
the variable): the next SessionStart
restores the previous value. The same happens when the plugin next starts outside cloud
mode, and for a setting that a version before 1.8.18 turned off without asking. In one case it
stays off until you run `/memory`: when version 1.8.2, 1.8.3 or 1.8.4 ran after the change. Those
dropped the plugin's record of it and only told you how to undo it. **After
removing the plugin** no hook runs that could restore it, so do it yourself: run `/memory`
and switch auto memory on, or delete the `"autoMemoryEnabled": false` line from
`~/.claude/settings.json`. The file is edited in place: a symlinked `settings.json`, its
permissions and its indentation are kept. It is always this file, also when `CLAUDE_CONFIG_DIR`
names another folder. `cognee-doctor.sh` reports the setting and
whether the plugin set it.
See [Claude Code's auto-memory settings](https://code.claude.com/docs/en/memory#enable-or-disable-auto-memory).

`COGNEE_PREFER_MEMORY=false` independently disables the memory preference instruction.

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_PREFER_MEMORY` | `true` | Give Claude the instruction above at session start |
| `COGNEE_PLUGIN_CITE_MEMORY` | `on` | Mark recalled memory with the dataset it came from; say on resume whether the chat was sent to long-term memory; the credit line's default |
| `COGNEE_CREDIT_LINE` | unset | Ask Claude for the [credit line](#the-credit-line) (`on`/`off`); unset, it follows `COGNEE_PLUGIN_CITE_MEMORY` |

### Where recalled memory came from

The recall hook no longer asks the agent to end its answer with a credit line (`> Cognee
memory: …`, SDK-2027) in its own words; the [credit line](#the-credit-line) asks for one
when a message uses what Cognee gave. What stays here:

- The recall hook marks every injected graph item with the dataset it came from:
  `[dataset live_context_support_agent_demo]`. With recall set to auto the server
  picks the dataset, and this mark is the only place the answer can learn which one.
  An item from a server that names no dataset, and every other item, says where it
  came from instead, e.g. `[agent trace, …]` or `[code graph]`.
- A credit line in an older answer is still drawn with the Cognee mark when the chat is shown
  again.

### The credit line

Claude is asked to close a message that used something Cognee gave it in the conversation
with a block whose language is `cognee`, at the end of the message or right before the
question the message ends with. It holds one short sentence, at most 20 words, that names
Cognee and the source that helped (a lesson, memory, the code graph, a check, a review), then
what it changed in the answer. The plugin's own lines already say what Cognee did, so the note
names it in a few words and does not retell it:

````
```cognee
Cognee's code graph found three callers of process_payment, so I kept its signature.
```
````

A message is any block of a reply, the text between two tool calls too, so a turn can hold
several such lines; the plugin draws at most four a turn. The request comes at every session
start, in both modes, and again with the first text of a turn that gives Claude something from
Cognee: memory recalled for the prompt, the code graph's context of a file read first, memory
about a search, lessons (session start, a prompt, the first read of a file), the request to
check a change to shared code, what a review of the whole change found and a problem a change
added to the structure of the code. It rides on text Claude Code does not show you: a
stopped edit, a read or search answered from the code index, and a review or a check request
that holds the end of the turn are shown under their row, so they carry no request (they start
with the `## Cognee ·` header the request names), except a refused read that brings the file's
lessons. For a `--code` query of the `cognee-code` and
`cognee-architecture` skills, the search script prints the request after the result, so
`COGNEE_CREDIT_LINE=off` covers the two skills too. Until an answer of the session has credited
Cognee, the request also asks how a lesson or memory connects to the earlier work. The plugin's
in-process module draws each block in its place, set off from the reply, with the Cognee
logotype in a terminal and the wave mark on the desktop; past four in a turn it draws nothing,
and the stored message keeps the block. A terminal is asked about a block while the reply still
streams, so there the note shows as soon as Claude has written it, in the middle of a turn too.
The line asked for before the block, `> Cognee · …` at the end of a message, is still drawn.

The hooks ask only the main conversation; after a `--code` query, a subagent that ran it is
asked too. Claude decides whether a message relied on what Cognee
gave it, so not every such turn has a line. The Stop hook counts the turn's lines and logs
whether the turn gave Claude something from Cognee (`credit.written`, see `EVENTS.md`); the
notes it logs are masked like any stored text (credentials, `<private>` spans).
`COGNEE_CREDIT_LINE=off` turns it off and `on` keeps it on; unset, it follows
`COGNEE_PLUGIN_CITE_MEMORY`. Off means off everywhere: no request at session start or in a
turn, none after a `--code` query, no "credit recalled memory" in the session-start steer,
and no read of the transcript to count the lines.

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

`COGNEE_PLUGIN_CITE_MEMORY=off` turns off the dataset marks, this notice and, unless
`COGNEE_CREDIT_LINE` is set, the credit line.

## Session sync and watchers

Session→graph sync runs through Cognee's session-aware `improve` endpoint: the server bridges the session from its own session cache (feedback weights, Q&A persist, compact trace-feedback persist, distillation, enrichment) instead of the plugin re-posting the full accumulated session text — which used to trigger a complete re-cognify of the whole transcript on every sync. There is no fallback: a server without session-aware improve (`/api/v1/improve` answering 404/405/422) is logged as `improve_unsupported` and the session is reported as not synced.

A background watcher runs for the lifetime of each launch. It runs the update and LLM-key checks at start, then wakes every `COGNEE_IDLE_POLL` seconds to refresh shared agent memory when due and to notice a stop. An automatic improve fires every `COGNEE_AUTO_IMPROVE_EVERY` stored tool calls/stops (`0` disables it).

That automatic trigger honours a **per-session cooldown**: after any successful improve of a session (auto, manual or final), no further auto improve runs for `COGNEE_IMPROVE_COOLDOWN` seconds, and none runs at all until at least one new prompt, tool call or answer has been stored since. The timestamp and turn count are persisted per session under `~/.cognee-plugin/claude-code/improve-state/`, so they survive across hook processes. (Until 1.4.4 the cooldown lived only in that process's memory and was reset on every respawn, so in practice an improve ran after every prompt.) The session-end final sync, the `/cognee-memory:cognee-sync` skill and the dataset-switch sync ignore the cooldown and always run. Leaving a chat syncs it once per exit that has something new: the two workers one exit can start (the `SessionEnd` hook and the exit watcher) share a marker keyed on the session and its running stored-item count, so a resumed chat that is left again after new turns syncs again, and an exit with nothing new is skipped. A final sync whose every attempt failed releases its marker, so the next exit retries.

A **failed** attempt arms the same window as a **backoff**: if the submit timed out, the server was unreachable, or the server answered *busy* (its per-session improve lock is held by another run), no automatic improve of that session runs again until `COGNEE_IMPROVE_COOLDOWN` seconds have passed. A busy answer is never retried by the plugin — the in-flight improve persists everything above the session's server-side watermark, and the next trigger covers whatever landed after it. (Until 1.5.3 only a success armed the cooldown, the plugin held its own per-session lock, and a busy answer was re-submitted every 15 seconds for up to ten minutes, each re-submit counted by the server as one more improve.)

| Env var | Default | Effect |
|---|---|---|
| `COGNEE_IDLE_POLL` | `10` | Poll interval in seconds |
| `COGNEE_IMPROVE_COOLDOWN` | `86400` (24 h) | Minimum seconds between auto improves of one session; persisted per session |
| `COGNEE_CODING_MEMORY` | unset (lessons only in local mode, off in cloud mode) | `true` turns all of [coding memory](#coding-memory) on, in either mode. `false` turns all of it off, **the lessons too**, and brings back the recall on every prompt. Unset, a local session gets the lessons. Coding memory is capture once per request, and [lessons](#lessons-at-the-moments-they-matter) at session start, on each prompt and on the first read of a file |
| `COGNEE_CODING_LESSONS`, `COGNEE_CODING_READS`, `COGNEE_CODING_EDITS`, `COGNEE_CODING_REVIEW` | unset (`LESSONS`: on; `EDITS` and `REVIEW`: on only with `COGNEE_CODING_MEMORY=true`; `READS`: off) | `false` turns that area of coding memory off and leaves the others on; with `EDITS=false` the review has nothing to review either. In local mode, `EDITS=true` or `REVIEW=true` adds that area to the default, and `REVIEW` brings `EDITS` with it; no area runs with `COGNEE_CODING_MEMORY=false`, except `READS`. `LESSONS` stops every lesson moment (session start, each prompt, the first read of a file), the counting of applied lessons and the learning runs a turn starts; the other two switch the edit checks and the review. `READS` is the exception: the [reads](#reads) area is off until `COGNEE_CODING_READS=true`, because it can refuse a tool call, and it is the one area that also runs without coding memory. In coding memory it does not stop the record of what each context has read, because the edits area uses it too |
| `COGNEE_LESSON_CUTOFF` | `0.5` | Largest distance from the prompt of a project lesson given on a prompt; a value outside `0` (excluded) to `2` falls back to the default |
| `COGNEE_LESSON_CROSS_CUTOFF` | `0.8` | The same for lessons of other projects, while the project has none; same range |
| `COGNEE_LEARNING_GAP` | `600` | Seconds between two learning runs of one project started by turn signals; `0` or more, else the default |
| `COGNEE_LEARNING_SIGNALS` | unset (on) | `log` only logs the signals and starts no run; `off` (or `0`, `false`, `no`) ignores them |
| `COGNEE_REVIEW_LIMIT` | `300` | Seconds a review of the whole change may take, from the hold. After it, each tool call of a reviewer is refused and the reviewer writes its conclusion list |
| `COGNEE_REVIEW_INDEX_WAIT` | `10` | Seconds the Stop hook waits for the code index to hold edits it could not classify because the index was behind, before it decides whether the turn is reviewed |
| `COGNEE_AUTO_IMPROVE_EVERY` | `150` | Stored tool calls/stops between automatic improves (`0` disables) |
| `COGNEE_IMPROVE_SUBMIT_TIMEOUT` | `420` | Read timeout for the improve POST (agent-context extraction and distillation run inside the request) |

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
| `cognee-architecture` | "explain the architecture of this repo", "where are the hotspots?" |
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
imports, endpoints, dependencies) via cognee's enola-backed pipeline. Building the graph
makes **no LLM or embedding calls** — it is fast and costs no tokens. In coding memory,
indexing a folder also writes [first lessons](#lessons-of-an-indexed-repository), which does
use the server's model. Requires a cognee server >= 1.5.3.

**With [coding memory](#coding-memory) on, which is the default in local mode, the plugin
neither asks whether to index a repository nor refreshes one that is indexed.** Ask Claude to
index it, or run `cognee-index-repo.sh` yourself, and again after changes: until then,
code searches answer from the graph as it was. The rest of this section describes the
question and the refresh of sessions with the recall: cloud mode, or
`COGNEE_CODING_MEMORY=false`.

**You decide whether a repository is indexed.** When a session opens inside a git
repository that holds code and is not indexed yet, Claude asks once, with your first
message: index it, not now, or never for this repository. Nothing is submitted without
a yes. "Not now" asks again in a later session; "never" is remembered for that
repository and is not asked again. The question says what indexing costs: the number
of source files and a rough duration ("1240 source files, about 2 minutes to index").
The duration is an estimate from the number of files, not a measurement. This holds on a local server and on Cognee
Cloud; the question says what each one does with the code:

- **Local server**: it reads the folder in place. The code stays on the machine, and
  the graph is re-indexed after any turn that changed the working tree. The server refuses a
  local folder unless it runs with `ACCEPT_LOCAL_FILE_PATH=true`. The plugin sets that only
  when you asked for coding memory. Otherwise put it in `~/.cognee/.env` before the server
  starts, together with `COGNEE_ALLOWED_LOCAL_FILE_ROOTS`, the folders you want to index
  (separated by `:`, on Windows by `;`). Without that limit, any program on this machine can have
  the server read any file you can read. Take both out again when you no longer index folders.
- **Cognee Cloud, or any remote server**: it cannot read your disk, so it is sent the
  repository's git remote as an `https` URL and clones it itself. No file is uploaded
  and no credential from your git config is sent (`git@github.com:org/repo.git`
  becomes `https://github.com/org/repo`; a token in the remote URL is dropped). The
  server must be able to clone that URL without credentials, so a private repository
  fails, and a checkout with no remote is not offered. The graph is the default
  branch as last pushed, and it is re-indexed at the first session start after a push.
  Which branch that is comes from the checkout: `origin/HEAD`, which a full `git clone`
  writes; without it, the remote's only branch (in a checkout that fetches all of them),
  `main` or `master`. A checkout that cannot tell, such as a single-branch clone of
  another branch, is not re-indexed, and says so in the index result and the log
  (`code.reingest_skipped`, `no_default_branch`) until the default branch is fetched
  and `git remote set-head origin --auto` is run in it.

Index one yourself — this repository, a different one, a git URL, or one you answered
"never" for — with:

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-index-repo.sh" <repo-path-or-git-url> [--branch <name>] [--server <url>] [--dataset <name>] [--index-vectors] [--wait <seconds>]
```

`--branch` indexes that branch instead of the remote's default. It applies when the
server clones the repository: a git URL, or a path while the server is remote.

```bash
cognee-index-repo.sh https://github.com/org/repo --branch dev
```

- The graph holds the branch as last pushed, and a checkout's graph follows pushes to
  that branch. Indexing the checkout again without `--branch` keeps the branch; naming
  another one, the default included, moves it.
- Each branch gets its own dataset, so two branches never replace each other's graph.
  `--code` searches from a checkout use the branch it was last indexed at. While a new
  branch is being indexed they keep using the earlier one, and if that index fails (a
  mistyped branch, say) the checkout stays on the earlier branch.
- A checkout with no copy of the branch (never fetched, or deleted on the remote) says so
  in the index result, with the command that fetches it, and is not re-indexed
  (`code.reingest_skipped`, `branch_not_fetched`) until it has one.
- A folder the server reads in place takes no branch, since it is indexed as it is
  checked out: the command stops with an error.
- It needs cognee 1.6.18 or later on the server. On an older one the command stops with an
  error; it never indexes the default branch instead.

Given a path while the server is remote, the command indexes the repository that path
is a checkout of, by its git remote. `--server` picks the server instead of
`COGNEE_BASE_URL`; the session-start question passes the server it named, so a yes
indexes there, and `--expect-server local|remote` with it, so the command stops
rather than clone a repository the question said would be read in place (or the
other way round). The command reads `~/.cognee/.env` as the hooks do. `cognee-index-repo.sh <repo-path> --decline` records a "never" without
indexing; the answers are kept per kind of server, so declining Cognee Cloud leaves a
local server free to ask.

A graph belongs to the server that built it. Switching to another server (another
Cognee tenant, Cloud after a local index, another local port) makes the repository
count as not indexed there: the session asks again, and nothing is submitted to that
server until it gets its own yes. Each server's graph is kept and refreshed on its
own.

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
indexer's own output never triggers a re-index.

### What the graph reflects: working tree vs. pushed commits

**The freshness model differs by where the server runs.** This is a property of the
architecture, not a limitation to work around — but it is worth knowing which one you
are using, because the output looks identical either way.

| Server | Indexed from | Graph reflects | Updated by |
|---|---|---|---|
| **Local** (default) | The repository path on this machine | Your working tree, **including uncommitted and untracked changes** as of the last index | Every turn that changes a file; in coding memory, indexing it again |
| **Cloud / remote** | A git URL the server clones (for a checkout: its git remote) | The **last pushed commit** on the default branch, or on the one given with `--branch` | Pushing; a checkout is re-indexed at the next session start, a bare URL when you index it again |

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
| `COGNEE_CODE_AUTOINDEX` | `ask` | `ask`: ask before indexing a new repository, on a local or a remote server · `always`: index new repositories without asking, on a local or a remote server (not one answered "never") · `off`: never ask and never index new repositories (indexed ones still refresh) · `off` also turns off the answers from the code index (see Reads) |
| `COGNEE_CODE_SERVER_SHARES_FILES` | unset | `true`: the Cognee server is not on `localhost` but mounts this machine's files at the same paths (a container, a LAN host), so a repository is indexed by its path, as on a local server, instead of being cloned from its git remote. Without it, any server that is not on `localhost` is treated as unable to read this disk |

No question is asked for a directory that is not a git repository or holds no source
files, or in a run with nobody to answer it: print mode (`claude -p`), the Agent SDK,
the GitHub Action and scheduled triggers (`code.index_offer_skipped` in the log). There
is no size cap: a repository you said yes to, one `always` indexes, and one you index
yourself are indexed whatever their size (the question states the file count, or "more
than 10000").

A repository counts as indexed once the server has built its graph, not when it takes
the request. An index whose run fails (a repository the server cannot clone, say) is
not recorded: the question comes again in a later session, and `always` retries it
after a backoff. Whether a run the command did not wait for succeeded is checked at the
next session start; a refresh that failed is submitted again.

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

The context is additive (it never alters the read), deterministic (a
`query_facts` lookup filtered to the file — no LLM, no embedding call), and cheap: one
request against the repo's own dataset, typically ~100 ms warm, bounded by a budget.
Each file is served **once per session** (per `COGNEE_FILE_CONTEXT_TTL`) — the model
already has the map after the first read. It stays silent for files outside every
indexed repo, non-code files, sensitive paths (the capture deny list: `.env`, keys,
credentials), a server known to be down, or an open circuit breaker; every skip is
logged as `file_context_skipped` with its reason.

| Variable | Default | Effect |
|---|---|---|
| `COGNEE_FILE_CONTEXT` | `true` | `false` turns the hook off. |
| `COGNEE_FILE_CONTEXT_SCOPES` | `code` | Lanes to run. Add `graph` (`code,graph`) to also inject up to 3 knowledge-graph hits about the file (notes, decisions, prior-session facts) — a HYBRID_COMPLETION search over the session dataset, so it costs a graph round trip on every first read of a file. The same lane turns on [memory on a search](#reads). |
| `COGNEE_FILE_CONTEXT_BUDGET` | `3.0` | Seconds for the whole hook; a lane that cannot finish inside it is dropped. |
| `COGNEE_FILE_CONTEXT_TTL` | `1800` | Seconds before the same file is served again in the same session. |
| `COGNEE_FILE_CONTEXT_MAX_SYMBOLS` | `40` | Cap on listed symbols (the rest is summarised as a count). |

### Reads

The reads area handles repeated reads, answers from the code index and memory on a
search. **It is off by default**, because it can refuse a repeated read of a file (`Read`, or a
`Bash` command such as `cat`), and answer a first search, listing or large read (`Grep`, `Glob`,
`Bash` or `Read`) from the code index in place of running it.
Set `COGNEE_CODING_READS=true`, in the environment or `~/.cognee/.env`, to turn it on; the
switch works with and without coding memory. With it unset, this area refuses and answers
nothing. In coding memory the record of reads described next is still kept, because the edits
area uses it.

The plugin records the paths, line ranges, sizes and change times of files returned by
`Read`. The main conversation and each subagent have separate records. A compaction or
`/clear` empties the record of the affected context. Only those two events empty it.
If Claude Code drops text some other way, the plugin cannot detect it. Claude can
repeat the read to get the text back.

A later `Read`, `cat`, `head` or `sed -n` can repeat unchanged content. Only `Read`
records lines, so reading a file with `cat` alone never makes the next read a repeat.
Each context can receive one refusal for each kind of repeat while the file is unchanged.

- A whole-file read when the context already read the whole file and it is at least 4 KB.
- A range of at least 50 lines entirely inside the lines the context already read.

Claude receives the reason for every refusal and can repeat the call to let it through.
The user sees a line such as `Cognee · skipped a repeated read of queue.py (unchanged
since you read it)`. This is a routine line. A turn shows it only once, and only while
fewer than two lines have been shown in that turn; lines about problems do not count.
Skips that are not shown are counted in the summary at the end of the turn (see
[Logs and state](#logs-and-state)). A refusal inside a subagent is logged, and its line
is shown the next time the main conversation ends a turn. Any failure lets the read
through.

**Memory on a search.** This part is off by default, because each lookup costs a round
trip to the server. The `graph` lane of `COGNEE_FILE_CONTEXT_SCOPES` (`code,graph`) turns
it on, together with memory before the first read of a file (see
[File context on Read](#file-context-on-read)). A text search (`grep`, `rg`, or the
`Grep` tool with `output_mode: content`), `git log -- <file>` or `git blame <file>` goes
through. With the lane on, the first time a context asks about the text or file, Claude
can also receive up to three matching passages under
`## Cognee · memory about "<text>"`. The first memory addition of the turn can show
`Cognee · added 2 notes from memory about "send_batch"`. Later additions count toward
the turn summary.

Memory is asked only about plain text, including dotted names. Patterns containing
operators such as `|`, `*` or `?`, and text that the capture policy would change, are skipped. A note must mention the text or
file. An empty answer adds nothing. The default wait is 2 seconds
(`COGNEE_HOOK_SERVER_WAIT`). A late recall pauses further memory queries for 60 seconds.

The Bash hook recognises commands in the forms described here, alone or in a chain of
reads (see **Chains of commands** below). A `VAR=value` prefix, `git -C`, and options
such as `rg -l`, `rg -C` and `grep -A` pass through unchanged.

**Answers from the code index.** With a local Cognee server that has enola, the code
analyser, three reads get the index's answer in place of the call, once each per context:

- A search of the whole checkout for a name the index knows in exactly one place
  (`grep -rn send_batch .`, `rg send_batch`): where it is defined, how many places use
  it, and the calling functions' files and start lines. When enola lists only the first
  20 callers, the answer gives the total and the number omitted. `Cognee ·
  answered grep send_batch from the code index: defined in queue.py:24, used in 5
  places in 4 files`.
- The first listing of every file (`ls -R`, `find .`, `tree`, a `Glob` over everything):
  the repository's modules and the scripts it declares in `pyproject.toml` or
  `package.json`. A repository with many modules gets as many as fit in 6,000 characters,
  plus the number omitted. `Cognee · sent the repository overview instead of ls -R: 1 entry
  point, 12 modules`. A listing with a depth limit (`find -maxdepth 1`, `tree -L 1`) is a
  look at the top level and goes through. So does a listing of folders only
  (`find -type d`, `tree -d`).
- The first full read of a code file of 32 KB or more: its classes and functions with the
  line each starts at. A list that fits within 6,000 characters also includes methods.
  A longer list shows classes and functions and reports any that were omitted. `Cognee · sent the map of uploader.py instead of the full file
  (48 KB, 31 classes and functions)`. A large file that is not code (a lockfile, a
  Markdown or CSV file) goes through, and so does a read whose text this context already
  holds.

The `Grep` tool counts only when it returns matching lines (`output_mode: content`).
Its default file-list mode, counts, multiline searches and searches with context
lines pass through, as do `grep -l`, `grep -c`, `grep -A`, `rg -l` and `rg -C`.

Each answer explains its coverage. Repeating the call gets the tool's full result.
An unknown or ambiguous name, a narrowed search, or an incomplete lookup lets the call
through. A late index answer pauses index queries for the same checkout for 60 seconds.

The index date is the later of two times: the date on enola's receipt, and the time
when the server's latest build of the index started. enola keeps the date of its receipt
when a new build finds the same content, for example after `git add`.
For a file map, the plugin compares the index date with that file's modification time.
For a checkout-wide answer, it checks the files git lists as changed, deleted or new,
and git's own index file. Operations such as `git add`, `git restore`, `git commit`,
`git checkout`, `git stash` and `git reset` can update that file. A stale index lets the
read through and triggers at most one refresh per checkout in 30 seconds. When the age
is unknown, for example outside git or without a date from enola, the read goes through
without requesting a new index.

Session start asks the server to load a git checkout. `COGNEE_CODE_AUTOINDEX=off`
disables both this request and index answers. These answers require a server with
enola routes and access to the checkout. The default Cognee Cloud service and releases
through 1.6.12 lack this capability.

If the server refuses local file paths at startup, the plugin shows one line that explains
how to enable them: set `ACCEPT_LOCAL_FILE_PATH=true` in the server's environment and
restart the server. With this setting, any client of that server can name a path on this
disk for the server to read. `COGNEE_ALLOWED_LOCAL_FILE_ROOTS` limits the folders that
clients can name. The plugin sets `ACCEPT_LOCAL_FILE_PATH=true` only on a server it starts when
you asked for [coding memory](#coding-memory), and never sets `COGNEE_ALLOWED_LOCAL_FILE_ROOTS`. After a
server refusal, the plugin pauses index requests for that checkout, on that server, for five
minutes: pointing the hooks at another server (`COGNEE_BASE_URL`, or `COGNEE_LOCAL_API_URL`
when no base URL is set) asks it at once.

If the server has no enola routes at all (its `/api/v1/enola` answers 404, as the releases
through 1.6.12 do) and the edits area is on, session start says so in one line: `Cognee ·
edits are not checked or reviewed: this Cognee server has no code index service (...)`.
The edits area asks those routes who uses the code an edit changes; without them every
verdict stays unknown and no change is checked or reviewed. The line comes with the first
session that meets the server, and with every session within the five-minute pause.

**Chains of commands.** A Bash command can join parts with `&&`, `||` or `;`. Each part
can end in `2>/dev/null` and pipe its output into `grep`, `sort`, `uniq`, `head`,
`tail`, `wc` or `cut`. When every part is a read or a search in the forms above, each
part gets the rules it would get alone, once per context. When at least one part is
refused or answered, the whole command is refused once. Claude receives the answer for
each of those parts and the list of parts that did not run, and can run them alone or
repeat the command to run all of it. The user gets one message with a line for each
command: what it is (`read`, `search`, `listing`, `history`) and what happened to it.
After a `Read` of `queue.py`, `cat queue.py && grep -n send notes.py` shows:

```
Cognee · cat queue.py · read: skipped a repeated read of queue.py (unchanged since you read it)
Cognee · grep -n send notes.py · search: not run
```

The turn counts the message as one line. A command longer than 60 characters is cut
in the message; Claude gets it whole.

A search piped into filters that print some of its lines as they came (`head`, `tail`,
or `grep` without `-c`, `-l` or `-o`, as in `grep -rn send_batch . | head -20`) gets the
same answer as the search alone. Piped into `wc`, `cut`, `sort`, `uniq` or `grep -c`
(`rg send_batch | wc -l`), it asks for a count or a list, as `grep -c` or `grep -l` does
alone, so it runs with nothing added, not even memory.

A read or a listing piped into a filter (`cat queue.py | wc -l`, `ls -R | head`) prints
less than it reads, so it is neither refused nor answered with a map or the overview.

A chain that runs anything else (`pytest -q && cat queue.py`), or that has another
redirect (`> file`, `2>&1`), runs untouched. With the `graph` lane on, its searches,
`git log` and `git blame` still get memory. Multi-line commands, `$(…)`, backticks,
subshells, `{ …; }` groups and an operator in quotes (`grep -n '|' queue.py`) pass
through. So do the parts after a `cd`, whose paths the hook cannot know.

`COGNEE_CODING_READS=true` turns the area on, with and without coding memory; unset or
`false`, it is off. Each refusal is logged as `read.refused`, and each search that was looked up as
`read.passed` (see `EVENTS.md`).

### Edits of a turn

**Off unless you ask for it:** with `COGNEE_CODING_MEMORY=true`, or in local mode with
`COGNEE_CODING_EDITS=true`. Then, in a folder the local server has
indexed (a whole checkout, or one subfolder of it), the plugin records every change
Claude makes there in a turn and says whether it is trivial. An edit to code that
other files use is [stopped once](#an-edit-to-shared-code-is-stopped-once). The record
is what the review at the end of a turn reads.

| Claude changes | Verdict | The user sees |
|---|---|---|
| code that no other file uses | trivial | `Cognee · small edit to queue.py: nothing outside it uses _backoff` for the first of a turn; the others are counted in the turn's summary |
| code that another file uses | non-trivial, with those files | `Cognee · send_batch is used in 3 other files: stopped once, to hand the change to a subagent`, when the edit is stopped |
| a file that is not code (a README, a configuration file) | trivial | nothing |
| a code file that the edit or the command creates | trivial (`new_file`): no file can use code that was not there. A file a command creates while a code file is gone may be that one, moved, and waits for the index | nothing |
| a code file the index leaves out (a test file), when the last build saw the file | unknown (`not_indexed`) | nothing |
| code in a language enola does not read (`.sh`, `.sql`, a notebook) | unknown | nothing |
| anything, while the code index is behind the file or does not answer in 2 seconds | unknown, with the reason | nothing |

A change to many symbols, a whole-file rewrite for one, is asked about up to 64 of them,
the module's public classes and functions first, then public members, then private ones.
One of them used in another file makes it non-trivial, and it is stopped as any other.
When none of those 64 is, it stays unknown (`too_many_symbols`), and the review of the
whole change takes it.

- **What counts.** `Edit`, `Write`, `NotebookEdit` and `MultiEdit`, and the files a Bash
  command changed (`sed -i`, a `>` redirect, a formatter), found by comparing what git
  sees as changed before and after the command. A command that only reads is not
  compared. Every subagent's changes count, except those of Cognee's reviewers, and
  nothing under `.cognee/adhoc/` does, nor the bytecode Python writes by itself
  (`__pycache__`). Files git ignores are not seen. Whatever else
  writes in the checkout while a command runs (your editor during a long test run, a
  server that generates files) is taken for the command's change; only an edit that
  an edit tool made meanwhile is told apart. A command started in the background is
  compared when it starts, so what it writes later is not seen.
- **Unknown is never trivial.** enola places a change in the index it holds. So the
  plugin first asks which content of the file the index has, by hash, and asks who
  uses the changed code only when that is the file just before the edit or just after
  it. Otherwise the edit is unknown, a new index is asked for, and the end of the turn
  settles it. The answers must come from that same index. Each one says which content
  of the file its index holds, and one from other content, or from an index the server
  cannot name, is not taken: the edit is unknown. So an edit is also judged while a new
  index is being built. A server from before those hashes (cognee #7314) does not say:
  with it, an edit is unknown when the index holds the file from before the edit while
  a new one is being built. With either server, it is unknown when an answer carries
  another build time than the server gave with the hashes. An edit that happened is always recorded: when anything about its
  verdict fails, as unknown. A change outside every function and class (an import, a constant) is
  unknown too: enola does not say who uses those lines.
- **What is kept.** For the moment between the two hooks of an edit, the file's text
  from before it, in the session's folder under `~/.cognee-plugin/claude-code/`
  (`edits-pending/`); not for a path the plugin treats as sensitive, nor for a file above
  1 MB. Around a Bash command that may write, the same for the code files that already
  have changes not committed, at most 4 MB in all, to count the lines of the command's
  own change. The hook after the call removes it once the change is recorded. For a call
  that never reaches that hook (refused, interrupted), the next call's hook removes it
  after an hour, or after 15 minutes for a command, and the end of the session removes
  all of it. The record itself, `sessions/<id>/edits.json`, holds paths,
  hashes, verdicts and the files that use the changed code, for the last 8 turns. Never
  the content of an edit, which is not logged either. It also holds what the edit and check
  subagents concluded, in their own words with secrets masked (each conclusion, its command
  and the lines of output it quoted, 600 characters each), for the review of the whole change.

Two commands come with it, for the subagents the plugin starts. Both are installed at
session start beside each other in `~/.cognee-plugin/claude-code/bin/`. That folder is not on
`PATH`, so the skill `cognee-subagent-rules` gives the subagents the full path of each command:

- `cognee-adhoc <script>` runs a check script, as before. Each run a session starts is
  now added to that session's manifest, `sessions/<id>/adhoc-runs.jsonl`: script,
  arguments, exit code, duration and turn, never the output.
- `cognee-enola <tool> [json-arguments]` asks the code index from a command line and
  prints the answer. Right after an edit it waits until the index has the session's
  changes of that turn, up to 20 seconds (`COGNEE_ENOLA_INDEX_WAIT`), and otherwise says
  on stderr that the answer may be older. A file the index leaves out, such as a test
  file, is not waited for.

None of this happens with Cognee Cloud, in a checkout that is not indexed, or without
coding memory. `COGNEE_CODING_EDITS=false` turns the area off. Each verdict is logged as
`edit.classified` (see `EVENTS.md`).

The verdict depends on a route of the server that says which content its index holds
(`POST /api/v1/enola/refresh/status`). Cognee 1.6.14 and later have it, the release the
plugin installs among them. On an older server every edit to code is unknown, and no edit
is stopped.

#### An edit to shared code is stopped once

Before an edit tool changes code that another file uses, the plugin refuses the call
once. Nothing is lost: Claude is told which function is used in which files, and to
hand the change to the `cognee-edit` subagent, one to-do item at a time. That
subagent makes the change with the files that use the code in view, and tests it.

- **Sending the same edit again goes through.** That is the way out for a change that
  cannot affect the other files, such as a comment. Claude then makes the change itself,
  and later edits to that file in the turn are not stopped. "The same" is meant exactly:
  until then, another edit to the file is judged on its own, and stopped as
  well when it changes shared code. Each of them can be sent again. The log says which
  happened: `handed` or `repeated` (`hold.released`).
- **Only a verdict stops an edit.** When the plugin cannot tell before the edit (the
  code index is behind, enola is late, the file is new), the edit goes through.
- **Only the main conversation is stopped.** A subagent cannot start another one, so it
  could not hand the change over. Its edits are recorded with their verdict.
- **A change a Bash command makes cannot be stopped:** nothing names its files before
  it runs. It is recorded after it, and when it changed code other files use, Claude
  is asked right then to have it checked: the request names the symbols that changed
  and the files that use them, since no refusal did. It is asked for the command's own
  change, once per file per turn, and never in a subagent. A command's change is placed
  in the file as it was before the command: the text kept for a file git already listed
  as changed, or the text the last commit has for a file that was as that commit has
  it, when the code index holds that text. While a new index is being built, the rule
  above for an edit holds for it too.
- `COGNEE_CODING_EDIT_STOP=false` keeps the record and the verdicts, and stops nothing.

A second subagent, `cognee-check`, tests a finished change. When `cognee-edit` returns,
the plugin asks Claude to start it, and names the files that changed and those that use the changed code and that nobody has
opened in the session. It is not meant to change the project. The plugin enforces that
for its edit tools, which are refused outside `.cognee/adhoc/`. It does not for a
command the subagent runs (`sed -i`, a formatter, `git checkout`): there the rule is
only in the subagent's instructions.
After an edit Claude sent again and made itself, nothing is asked: Claude repeats an
edit it judges harmless, and the review of the whole change at the end of the turn
tests it. Where that review is off (`COGNEE_CODING_REVIEW=false`), or has already
run for the turn, the check is asked for right after the edit. When it returns, the user sees
`Cognee · check approved (4 check scripts run)`, or `Cognee · check found 1 problem: …`.
When Claude starts the edit subagent, the user sees `Cognee · handed a change to shared
code to the edit subagent`.

The plugin asks for both subagents to run in the foreground, on Claude's `Agent` call.
Claude Code 2.1.198 and later start subagents in the background and no longer read that
request: only `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`, set before Claude Code starts,
keeps them in the foreground, for the whole session. In the background the call returns
at once, Claude's turn can end, and the subagent's report reaches Claude later as a
message, in a turn of its own. The plugin reads the subagent's answer when it ends, and
tells it at the start of that turn, or else at its end, which it then holds once: the
request for the check, or the check's line. In auto mode a subagent that ends without
handing its answer back is asked to and ends a second time: its answer is read then.
The request for the check quotes the item Claude started the edit subagent with (its
first 600 characters, marked where cut) and, after it, each message Claude sent that
subagent by its id while it worked, in order: such a message can add to the item or
replace it. Claude is asked to give the check subagent the item as it last stood, in
its own full words, not the plugin's copy. While one of them still works when a turn
ends, the user sees `Cognee · the edit subagent is still working in the background (the
review of the whole change waits for it)`: the review of the whole change comes at the
end of the first turn after they have returned, and covers the turns that waited. One
still at work 30 minutes after it started is no longer waited for, and one that ended
without a return the plugin saw is told once: `Cognee · the edit subagent didn't return`.
Only the plugin's own two agents are treated this way (`cognee-memory:cognee-edit`, or
the name alone): another plugin's agent of the same name is left alone.

#### What an edit did to the structure

Some damage is not in the lines an edit changed: an import that closes a dependency
cycle. Once the code index has an edit, the plugin asks enola what the new index added
to the structure of the code. A finding goes to Claude with the next result of an edit
or a command in the main conversation, or of a subagent that returns, and the user
sees `Cognee · the edit to queue.py added a dependency cycle: app → tools → app (sent
to Claude)`. A subagent's edits are compared while it works, and what is found is kept
for the main conversation: a subagent may not be able to edit, and a finding is given
once. A turn that ends before that leaves the finding for a later one. enola finds cycles between
packages, not between two files of one package.

Two kinds of finding are left out, because the edits did not add them to the project:

- one about a check script under `.cognee/adhoc/`. enola reads neither `.gitignore` nor
  `.git/info/exclude`, so it indexes those scripts as any other file;
- a dead-code candidate that is the `upgrade` or `downgrade` function of a file in a
  `versions/` folder: Alembic calls a migration's two steps by name. Other functions a
  framework calls by name (a plugin entry point, a hook looked up with `getattr`) are
  still reported: enola 0.5.4 has no setting that declares one, so say in your answer
  why it stays.

Your own `enola check` or `enola --generate` in the checkout counts the check scripts
too, as new symbols and new coupling. `ignore:` in the checkout's `mcp-arch.yaml`
leaves a folder out (`".cognee/adhoc/**"`), but in enola 0.5.4 that list replaces the
built-in one (test files and `.venv/` among them), so list those again with it. The plugin does not write that file, and the Cognee server's own index does not
read it.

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
> the module (older versions, an organisation that allows only
> its own mods) the same renderer draws the line below the prompt instead,
> through a settings-file `statusLine` that session start installs there; see
> [A line below the prompt](#a-line-below-the-prompt). One or the other, never
> both. Everything in this section describes the row's content, which is the
> same either way.

The status row highlights `cognee` between the connection glyph and a purple
square, with bold dataset and location and what memory is doing. As a text
line it can read:

```text
● cognee · manual · cloud · code index on · 3 memories used
```

The glyph in front of `cognee` is the connection: a green `●` once the server is
confirmed up and authenticated, a dim `○` while nothing is known yet (warming up),
and on a failure the line leads with the red `✕ (<reason>)`; see the health
rules below. The wordmark is bold in the brand purple, the dataset plain and the
mode purple, the same row the mod draws above the prompt.

- **States stay here, not in chat.** Whether the repository the session opened in
  has a code index on this server: `code index on`, `not indexed`, `code index off`
  (nothing indexes it here: `COGNEE_CODE_AUTOINDEX=off`, or a server that does not
  read this disk and no git remote it could clone), `indexing repository` or
  `index refreshing` while a run the server took has not said how it ended. Session
  start notes the checkout; the row reads the rest from local state, so an index
  built during the session shows. While a run is pending, a prompt has the server
  asked how it ended, in the background and at most every 30 seconds. Nothing is shown outside a repository. Memory
  that is offline shows as `✕ (unreachable)` and no longer as a chat line.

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

Each writer keeps two records: the machine-wide marker (`server-ready.json`, `llm-state.json`) which stays **coordination** state — it gates recall in local mode and is shared with the Codex plugin, since both talk to one server — and a per-session copy under `conn-state/<session_key>.json`, `llm-state/<session_key>.json`, and `recall/<session_key>.json`, which is the **display** state the bar reads; in Cloud mode the hooks read this per-session record too, and the shared marker only when the session has none or it holds a newer outage of the same server. Without the split, a single file meant the last writer decided what every other bar showed: a keyless launch's `not_set` reddening a healthy session, or a healthy one's `ok` hiding a genuinely missing key.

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
before the module would show as a blank row. An entry whose command contains
`cognee-statusline` counts as the plugin's own; any other status line is left alone either
way. The last session to start decides: a terminal that cannot load the module (an older
Claude Code) installs the line again, and the next session with
the module removes it. `COGNEE_STATUSLINE=0` stops session start touching the entry
at all. If you prefer the line below the prompt, switch the row above it off (`band` in
`/config`). The next session start then installs this entry:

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
together. The renderer removes the entry itself where the plugin is not on (disabled,
uninstalled while its files linger, or on only in another project), and gives back Claude's auto
memory if the plugin had turned it off.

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

A credit line inside an older answer (`> Cognee · …`) is the agent's own; the recall hook no
longer asks for one (see [Where recalled memory came from](#where-recalled-memory-came-from)).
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
no row is drawn, and the next new conversation gets the
[line below the prompt](#a-line-below-the-prompt) instead), `spinner`, `tour`. Two more are
described elsewhere: `tools` [below](#dataset-picker-and-tools) and `disable_claude_memory`
under [Memory preference](#memory-preference).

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
older version, or where an organisation allows only its own mods, the module does
not load and the settings hooks run the memory pipeline without it. The status row
is the module's, so there session start installs the
[line below the prompt](#a-line-below-the-prompt) instead. With `--safe-mode` or
`disableAllHooks`, Claude Code runs none of the plugin's hooks, so nothing is
captured or recalled automatically. The hooks of a plugin that your organisation manages still
run.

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
| `search` | `query` (required), `top_k` (1–50, default 10), `scope` (`graph` default, or `code` for the indexed repository), `dataset_id` (read another readable dataset by UUID; the session stays on the active one), `user_picked` (the person chose that dataset; required for another dataset while recall is restricted) | `cognee_search.py "<query>" <top_k> --graph\|--code [--dataset-id <id> [--user-picked]]`, its output trimmed by `recall-trim.py` the way the prompt hook trims a graph hit | `Cognee · found N results in memory` (`in the active dataset` once recall is restricted to it) then each hit as `### n. <source>` (`### n. <source> · dataset <name>` when the server names the hit's dataset) and its text. An empty list from a reachable server is the line alone, `Cognee · found 0 results in memory`; an unreachable server is an error result, never an empty answer. |
| `remember` | `content` (the text, up to 16,000 characters) or `file` (a path, stored under its real name so code rides the code path, up to 64,000 bytes), `category` (`user` default, `project`, `agent`) mapped to the node set the skill documents. Past either cap, or past the session's allowance of 5 calls and 64,000 bytes in all, the call is refused with a pointer to the `cognee-remember` skill, which has neither: each call runs a cognify on your key. The description tells Claude to store only what you asked to remember, never its own working notes | `cognee_remember.py "<content>" --node-set <set>` or `--file <path> --node-set <set>` | One `Cognee · …` line: stored and already in the graph, stored and still being built, or an error (the server unreachable, the write rejected, the cognify failed). |

The credit line the model writes under an answer that used memory
(`> Cognee · …`) is drawn as the mark and the note alone, the
label left to the stored line: the engine still draws the reply,
with the line taken off its text, and the mod draws the row under it. The mark
is the wave on the desktop; a terminal draws no vector image, so there it is
the display logotype from the brand resources, which is built on a grid of
squares, in two rows of braille (11 columns, one dot a square), bold in the
darker brand purple so the thin dots read on light and dark backgrounds, the
letters in the logotype's own proportions. Other surfaces keep the line as
written. The stored message is
never changed, so ctrl+o shows the original. The `icon` row in `/config` turns the mark off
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

Every hook run leaves one `hook_run` line in `hook.log`: which hook ran, how long it
took, the line you were shown (or that it stayed silent) and the text it added for
Claude. To see only those:

```bash
grep '"event": "hook_run"' ~/.cognee-plugin/claude-code/hook.log | tail -5
```

The line never copies your prompt or a tool's input from the hook's own input. The text
added for Claude is stored like the plugin's other logs store text: `<private>` spans are
removed and secrets are masked. It can still quote memory, such as an earlier prompt.
The line is never sent anywhere, and `hook.log` is readable only by you.
The fields are listed in [`EVENTS.md`](EVENTS.md#hook-runs).

A turn (your prompt and the work until Claude answers) shows at most four `Cognee ·`
lines in chat, plus one summary line at the end when more happened, such as
`Cognee · this turn: 3 lessons given, 2 checks approved`. A line about a problem is
always shown and does not count. A line about something Cognee gave Claude, or a change
it made to Claude's work, may use all four places; a routine line only the first two.
Each kind of line shows once per turn, and a repetition is only counted. A line sent
from inside a subagent, which chat would not show, waits for the next time the main
conversation ends a turn: a subagent in the background runs on after its own turn. Every
line, shown or not, is in `hook.log` as `turn.line`
([`EVENTS.md`](EVENTS.md#turn-lines)).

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

Shared state (used by both Claude Code and Codex plugins):

```bash
~/.cognee-plugin/api_key.json     # cached API key
~/.cognee-plugin/venv/            # shared Cognee virtualenv
```

### Inspector (development tool)

`tools/inspector/inspector.py` serves a local, read-only page (http://127.0.0.1:8030) with
one live timeline of the plugin's hook events, the server's pipeline runs (improve stages
included), the enola commands it ran and its errors, each row with its session, and pages
back through everything the logs and their rotated copies hold. Every
hook run is a row too, from the runner's `hook_run` records: its duration, the line the
user was shown and the text added for Claude, and the page filters by hook. See
[`tools/inspector/README.md`](tools/inspector/README.md).

## Usage metrics

For an offline usage rollup compiled purely from the local files above — no
network, no `cognee` import — run:

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-plugin" metrics          # readable rollup
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-plugin" metrics --json   # JSON
```

It reports sessions, recalls and hit-rate, saves (prompt/trace/answer), the
local-vs-cloud mode split, and how often an open recall breaker skipped recall.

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

In local mode, when a newer version is published, the plugin surfaces it automatically — no
configuration needed to receive them. Cloud mode does not check.

- **Status line:** an amber `⬆ Cognee update available <installed>→<latest>`
  segment appears, and disappears once you update.
- **SessionStart:** a one-time message per new version, e.g. *"Cognee · update
  available · 1.0.0 → 1.1.0 (run `/plugin update cognee-memory@cognee`, or enable
  marketplace auto-update)"* (the id
  names whichever marketplace you installed from, e.g. `@anthropic-plugin-directory`)

In local mode, the idle watcher checks when it starts, **at most once an hour**. It fetches a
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

From the next session on, no hook of the plugin runs. What can stay behind, and how to undo
it:

- **Claude's auto memory**, if you had asked the plugin to turn it off: run `/memory` and
  switch it on, or delete the `"autoMemoryEnabled": false` line from
  `~/.claude/settings.json`.
- **The `statusLine` entry** in the same file, if it still runs `cognee-statusline.sh`:
  delete it.
- **Files on this machine**: `~/.cognee-plugin/` and `~/.cognee/`, which holds your settings
  and, in local mode, your memory. Some of Cognee's plugins for other agents, such as the Codex
  one, use these folders too. Also the models in `~/.cache/huggingface/`, the empty file
  `~/.claude/.cognee-settings.lock`, `~/.enola/`, and in your repositories `.enola/`,
  `.cognee/adhoc/` and its line in `.git/info/exclude`.

Memory on Cognee Cloud stays until you delete it there.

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
| local URL override | `COGNEE_LOCAL_API_URL` | `http://localhost:8011` | Local API base URL, used when `COGNEE_BASE_URL` is unset (`COGNEE_BASE_URL` wins when both are set). The hooks, and the session start that boots and registers on it, all follow it |
| local LLM | `LLM_API_KEY`, `LLM_MODEL` | unset | Required for local mode runtime |
| idle watcher poll | `COGNEE_IDLE_POLL` | `10` | Idle watcher poll interval in seconds |
| improve cooldown | `COGNEE_IMPROVE_COOLDOWN` | `86400` (24 h) | Minimum seconds between auto improves of one session |
| auto-improve threshold | `COGNEE_AUTO_IMPROVE_EVERY` | `150` | Stored tool calls/stops between automatic improves (`0` disables) |
| improve submit timeout | `COGNEE_IMPROVE_SUBMIT_TIMEOUT` | `420` | Read timeout for the improve POST |
| recall minimum prompt length | `COGNEE_RECALL_MIN_PROMPT_CHARS` | `5` | Prompts shorter than this (surrounding whitespace not counted) skip the per-prompt recall. Values below `5` or non-numeric fall back to `5`. Capture is unaffected. |
| recall answer | `COGNEE_RECALL_ANSWER` | `false` | `true` makes the per-prompt graph recall ask the server for its answer with sources (`only_context=false`, `include_references=true`) instead of the retrieved context. For a server whose retrieved context is far larger than the injection limit, so the agent would otherwise see a fragment of it. Every prompt that reaches recall then costs one server-side completion and waits for it: raise `COGNEE_RECALL_BUDGET` to cover the answer time and `COGNEE_RECALL_MIN_PROMPT_CHARS` to skip short prompts. An answer over the injection limit loses its last lines first. The guidance request, `cognee-search` and the other recalls are unchanged. |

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
| `COGNEE_HOOK_SERVER_WAIT` | `2` | Seconds shared by index requests and memory recall within a tool call. Use a finite value greater than 0 and at most 60. Other values use the default. A late answer lets the call through. The first late answer in a session can show a line. Further requests to the same checkout index, or to memory after a late recall, pause for 60 seconds. |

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
With [coding memory](#coding-memory) on, the local default, inspections are kept too.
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
Sensitive-path exclusions look at a call's path arguments and at each whole word of a shell
command. They do not recognise a path joined to other text (`HEAD:.env`, `--env-file=.env`), in
quoted code or in the pattern of a `Grep` or `Glob`, one that a wildcard or a variable stands for,
or what a search of a whole folder prints.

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

The plugin sends usage telemetry, the same way the cognee SDK does: on by default, to the
same endpoint, `https://test.prometh.ai` (a server Cognee runs; the plugin posts its events
there over HTTPS, and nowhere else), and off with the same switch. It carries no content, and
it is linked to this machine's Cognee install (see the ids below). The first session in which telemetry is on
shows a notice once that says what the plugin sends and how to turn it off. The plugin
sends nothing before that notice, and nothing for the session that shows it: its events
start with the next session. A run without a screen, such as `claude -p`, can be that first
session too.

In local mode the cognee server the plugin starts also sends the cognee SDK's own events, from
its first start, so also in the session that shows the notice (see **What the local server
sends** below). To have nothing sent at all, turn telemetry off before the first session.

**Turn it off:** set `TELEMETRY_DISABLED=1` in `~/.cognee/.env` or in your shell. It is also
off when `ENV` is `test` or `dev`. The local cognee server the plugin starts reads the same
variable when it starts. A local server that is already running keeps sending the SDK's telemetry until it restarts (it stops once every session using it has closed), and a session start says so for a server that this plugin started. Any value turns telemetry off, `0` and `false` included.

**What the plugin sends.** Two events, `Plugin Session Started` and `Plugin Session Ended`, each
with its time and:

- the plugin version, the plugin (`claude-code`), the operating system and the Python version;
- the app running it: `platform` is `claude-desktop` when the Claude desktop app runs Claude
  Code and `claude-code` otherwise, and `entrypoint` is Claude Code's own
  `CLAUDE_CODE_ENTRYPOINT` (`cli`, `claude-desktop`, `claude-vscode`, `sdk-py`, ...) when it is
  a short lowercase name. The Codex, Cursor and Antigravity plugins send the same events with
  `platform` `codex`, `cursor` or `antigravity`;
- a random id of your Cognee plugins (`~/.cognee-plugin/.plugin_id`), not derived from
  anything about you. It is one id for the Claude Code, Codex, Cursor and Antigravity plugins of a user;
  `plugin` and `platform` say which of them sent an event. `TRACKING_ID`, when set, is the telemetry id of the plugin and of the cognee SDK alike.
- the cognee SDK's machine id (`~/.cognee/.persistent_id`), when the SDK has created one on
  this machine: the local cognee server is the SDK, and it sends that id with its own
  telemetry. The plugin's events and the SDK's events of one machine therefore count as one
  install and can be joined. The plugin only reads that file; where it does not exist, the
  plugin id is sent in its place;
- a session token: a fingerprint of the session id under a random secret that stays on this
  machine (`~/.cognee-plugin/.session_secret`, never sent), so the token cannot be matched back
  to a session id. It is the same on every event of one session;
- at start: how the session began (`startup`, `resume`, `clear`, `compact`), whether the
  server is `local` or `cloud`, and whether coding memory is on. A start event is sent each
  of those times, so one session can send several; to count sessions, count distinct session tokens;
- at end: the session's counters (recalls, hits, entries injected, saves, improves landed
  and the others in `_session_stats.COUNTERS`). Numbers only. They are the session's totals
  so far. A session can send the end event more than once: when it is resumed and ended
  again, and because the exit watcher sends it too, for a host that did not run the
  session-end hook. To get a session's totals, take the latest end event of its session token: adding the end events up counts a session more than once.

**What the local server sends.** In local mode the server is the cognee SDK, which posts its own
events to the same address while it works: which request or step ran and how it ended (an error
by its type, never its message), counts, sizes and file types, the names of the providers and
models in use, and ids (of your user and tenant on that server, of its datasets, documents and
runs, of this machine, and one derived from your LLM key, never the key). They carry no
prompts, answers or memory text. Dataset names, session ids and the addresses or file paths of
the server's databases are sent as hashes made without a secret, so a guessed one can be checked against its hash. The event of a request to store
something also carries its tag: a category such as `user_context`, or, for a repository you index with
[coding memory](#coding-memory) on, `project-<name>-<hash>`, which names the repository.
When you store a CSV file, the server's `dlt` library also sends usage events of its own to its
maker, at `https://telemetry.scalevector.ai`. `TELEMETRY_DISABLED=1` turns all of these off.

**What the plugin's events never carry:** prompts, answers, tool calls, file paths, repository, dataset or
session names, memory text, API keys. Besides the fields listed above, the code accepts only
numbers, booleans and a fixed list of words as event values (`scripts/_telemetry.py`), so a new
event cannot carry text by accident.

**How.** A hook never waits for this: it appends the event to
`~/.cognee-plugin/claude-code/telemetry/queue.jsonl` and starts a detached process that
posts the queue. Events that could not be posted are tried again at the next session start
or end; they are dropped after seven days or when the queue passes 256 KB, oldest first. Events
that the server refuses are dropped at once.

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
