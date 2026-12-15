# Cognee inspector

A small local page for watching what the Claude Code plugin and the Cognee server do
while you test: one timeline, newest first, refreshed 2.5 seconds after each answer
(not while the tab is hidden), and every older row the logs still hold, a page at a time.

```bash
python3 integrations/claude-code/tools/inspector/inspector.py
# open http://127.0.0.1:8030
```

It merges five sources:

| Source | What it shows | Where it comes from |
|---|---|---|
| Hook runs | which hook fired (SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, Stop, StopFailure, PreCompact, SessionEnd), with which script, for how long and how it ended, the line the user was shown and the text added for Claude | the `hook_run` records in `~/.cognee-plugin/claude-code/hook.log` (see below) |
| Plugin events | every event the plugin logs (prompt, recall, capture, lessons, review) | `~/.cognee-plugin/claude-code/hook.log` |
| Server runs | pipeline and operation runs; an improve run expands to its stages (the runs it started) and the lessons it stored and rejected, and says what started it | `GET /api/v1/activity/pipeline-runs`, and the plugin's `improve_fired` events |
| enola | each enola command the server ran, each code-graph question the plugin asked on a file read, with the time the answer took, and each question the read gate asked the code index that ran out of time | the server log, and the `file_context_*` and read-gate `late` events in `hook.log` |
| Server log | improve, distillation and enola lines, and errors; the code-graph logger's other lines only with "Show code-graph warnings" | the server log |

Each row has seven columns: time, source, session, hook, event, a one-line summary of
the event's details, and the duration of a hook run, a server run or a code-graph
question (5 seconds or more is highlighted). A row shows the session it belongs to, or
"–" when it belongs to none. An event that names no session takes the
session of its process when that process named exactly one; an event from a process
that serves several sessions (the cloud worker) shows none. The hook filter narrows the page to one hook
(for example `Stop`): its runs and the events those runs logged. Click a session id to show only that
session (the session list holds the 40 most recent sessions; clicking an older one adds it;
a server run that names several sessions, such as an improve that learned from two, shows
under each), click a row to expand its details. An event that names lessons (the lists a
session start and a prompt are given, and the first-prompt block) shows their text under the row, read from the
plugin's lesson cache. "Hide routine events" drops the plugin's
bookkeeping events (a fixed list of event names; a failure is never hidden); "Errors
only" keeps failures, including a hook that crashed or exited with a status other than
0 and 2 (a plugin event is a failure when its name says so: `fail`, `error`,
`exception`, `crash`, `timeout`, `rejected`, `invalid`, `denied` and a few more); "enola failures only" keeps the server runs that failed in enola; "Late answers
only" keeps the code-graph questions that missed the plugin's time limit, on a file read
or at the read gate. A hook that
exited 2 blocked what it was about (a tool call, a prompt) on purpose: it carries a
"blocked" badge and is not an error.

A server run that failed with `EnolaSnapshotError` carries a badge that says which enola
failure it was, read from the run's `error_message`: timed out (with the limit), crashed
(with the exit code), repository path is not a directory, no `facts.jsonl`, or an
unsupported snapshot format. The full message is in the row's details, and the duration
column shows how long the run took. A message the page does not recognise keeps the
"enola failed" badge, and so does a server that does not send `error_message`.

A code-graph question is one the plugin sent to the server, which answers from the graph
enola built: an answer (`file_context_injected`), no answer (`file_context_skipped`,
reason `empty`) or a failure (`file_context_error` at stage `code`). Its duration is the
time of the code-graph answer (`code_ms`); a failure shows the time of the whole lookup.
A failed question is one row: the lookup's outcome that the plugin logs after it repeats
its time and stays a plain plugin event. A question that ran out of time (the plugin
logs "read deadline exhausted"), or that took the whole time limit
(`COGNEE_FILE_CONTEXT_BUDGET`, 3 seconds by default, as set in the inspector's
environment, less 50 ms: the question gets only what is left of the limit when the
lookup reaches it), carries a "late" badge. For a failed question, the time of the whole
lookup counts only when the knowledge-graph lookup did not run after it: the hook starts
that lookup only when the code question left time, and its time is not the code
question's. The code lookup at prompt time logs no time and has no row.

The read gate (the check before a tool call reads code) asks enola's code index too,
and waits for it at most 2 seconds (`COGNEE_HOOK_SERVER_WAIT`). When the wait runs out,
the plugin logs `late` (`server.late`) with `what` "the code index": that record is a
late question, with the time waited as its duration. Memory recall logs the same event
for "Cognee memory", which is not a code-graph question and stays a plugin event. A
read-gate question that was answered logs no time yet, and has no row of its own.

A reviewer's run (the review of the whole change before Claude answers) is one row, the
`reviewer_returned` event its return logs: the problems the reviewer proved with a test are
listed first under the row, in its own words, then how many conclusions passed and how many
it left unchecked. The row carries a badge with the number of problems, "no list" when the
answer ended without a conclusion list that could be read, and "after the turn" when the
reviewer returned after its turn had ended. The duration column shows how long the
reviewer ran. The other `review.*` events (the hold, a refused or rewritten tool call, the
result) are plain plugin events.

An improve run shows what started it ("started by final", or "auto" with its reason)
from the plugin's `improve_fired` event. The run and the event share no id: an event
goes to the latest improve run of its session that started at or before it, so two
improves of one session close together can be matched wrongly. An improve that failed
(`ok: false`) is matched only when that latest run failed too: a busy or unreachable
server ran nothing.

An improve run lists the runs it started as its stages (its memify runs, and the runs
those started), with their status and duration; they are not rows of their own. A run
whose parent is not among the runs fetched stays a row. When a stage failed, the run
carries a "stage failed" badge that names it, and "Errors only" keeps the run, which
still shows its own status: a successful improve can hold a failed search.

An improve run that distilled in coding mode also says how many lessons it stored and
how many it rejected (the lesson writer's own rejections, such as `already_known` or
`not_durable`, and the server's quality gate's), and so does a `first_lessons` run (the
lessons the server writes from a repository's `CLAUDE.md`, `AGENTS.md` and READMEs after
`cognify()`). Click the run to list them: each stored lesson with its type (a first
lesson also with the file it was written from), and each rejected one with its reason
(for example `names_nothing` or `not_an_instruction` from the gate, or none). The run keeps the level of its own outcome: a
rejection is the gate doing its job, so "Errors only" does not show it.

A server error is one row even though the server logs it several times (each layer that
re-raises it logs it, then the traceback): error lines within two seconds of each other
are merged, and the row names the exception, the request it failed (for example
`POST /api/v1/recall → 404`) and, in its details, the messages, where it was raised and
the last frames of the traceback. The log has no request id, so two errors from
concurrent requests in the same two seconds can share a row.

The header shows the plugin's capture backlog: how many captures are still waiting to be
sent, and how old the oldest is.

## Paging through history

The page shows 300 rows at a time. "Newest (live)" is the newest rows, refreshed 2.5
seconds after each answer and not while the tab is hidden; "Older" moves one page back and "Newer" one page forward (from the first
older page, back to the live one). Off the live page the rows stay put and only the
header refreshes. The URL keeps how many times Older was pressed (`#page=5`): a
reload presses it that many times again, from the newest rows at that moment. Older,
Newer, Newest and a filter change wait for the page they asked for, and the page number
changes only once its rows are shown. A second press of Older or Newer meanwhile does
nothing; a filter change replaces the request. A request that fails leaves the page
where it was (a reload, on the live page), with the header saying what failed: the
HTTP status and the inspector's message, or that the inspector cannot be reached. A
request for the newest rows that fails is made again on each refresh. A
refresh that brings the same rows leaves the list alone, so text selected in an expanded
row can be copied.

- **A cursor on a row.** "Older" asks for the rows just older than the last one shown,
  so rows arriving meanwhile do not shift the pages already open. Rows are ordered by
  time, then by source and by where they stand in their log, so rows that share a
  second are not lost or shown twice at a page boundary.
- **The whole of each log.** The inspector reads `hook.log` and the server log in full,
  their rotated copies (`.1`) included: once, on the first request (a second or so for
  a 20 MB log), then only what was appended. A rotation keeps what was read; a log
  rewritten from the start is read again. History goes back as far as the oldest copy,
  and a rotated copy that the next rotation replaces drops off.
- **Filters choose the page.** The source chips, session, hook, "Errors only", "enola
  failures only", "Late answers only", "Hide routine events", "Show code-graph warnings"
  and the text filter are applied by the
  inspector before the page is cut, so a page holds 300 rows that match, however far
  apart they are. Changing a filter goes back to the newest rows that match. The
  session and hook lists offer every session and hook read, not only those on the page.
- **The text filter matches what the page shows**, after masking: a secret or a
  `<private>` span cannot be found by typing it. To keep a request quick it reads at
  most 50,000 rows; when it stops there, the page says how far back it looked, and
  "Older" searches on from there.
- **Server runs** are asked for newest first. A thread of the inspector's own asks for
  the newest 100 and checks the server's health while a page is open, at most every
  2 seconds, and a page answers from what it last brought: on the live page, a
  server that accepts connections but does not answer (busy with a long cognify or
  enola run) does not hold up the rows from the logs. The header shows its error
  once the thread gives up, after 3 seconds for the health check and 8 for the runs:
  about 11 to 15 seconds after the server stopped answering. Right after the inspector
  starts, the header says the server is "checking". Older runs are asked for only
  when a page reaches back past them, and not while the request for the newest ones
  fails. Until the thread gives up, an "Older" press that needs older runs can wait
  up to 8 seconds for them, and live refreshes in other tabs wait with it.

## Hook runs

The hook runner writes one `hook_run` record to `hook.log` when a hook run ends: the
host's event name, the script, the session, the tool, the subagent, the duration, how it
ended (`ok`, an exit code, a crash), the line the user was shown, and the full text the
hook added for Claude. It never records the prompt or the tool input.

A hook row stands where the run started (the record's `started_at`, to the millisecond),
so the events that run logged come after it, and two hooks that ran in the same second
are not interleaved with each other's events. A record written before the runner kept
`started_at` has only its end, in whole seconds: its start is that end less the
duration, up to a second early. A hook that is still running has no row yet.

Its details show the line the user was shown; "no line shown" when the hook gave Claude
Code something else (text for Claude, a decision), and "silent" only when it gave
nothing at all. Expand the row to read the text added for Claude. The runner keeps at
most 65,536 characters of it (and 4,096 of the line shown): when it cut the text, the
heading says "first M of N chars", where M is the length after masking (masking can
make the text shorter or longer than what the runner kept).

On the row of a prompt's hook (`UserPromptSubmit`), the details also give the capture
counts of the turn before, read from the recall hook's status line: the prompts, traces
and answers saved, the traces and answers held back (buffered, not saved yet) and the
backlog. A turn with captures held back carries a "held back" badge. The counts are read
from the line's wording (`saved last turn N prompt / N trace / N answer`, `buffered last
turn …`, `N awaiting replay`), in the line shown or the first line added for Claude (after
a notice, if there is one); if the plugin rewords the line, the row has no counts.

## What it does not do

- It is read-only: it changes no plugin state and writes nothing to the server. It
  counts the backlog itself instead of importing the plugin's `_plugin_common`, which
  loads `~/.cognee/.env` and can restart the process in the plugin's venv.
- It shows events and runs, not each raw HTTP request and response.
- It reads the Claude Code plugin's logs only, not the Codex or Cursor plugins'.
- It keeps what it read in memory: about 1 KB per plugin event, so a full 20 MB
  `hook.log` and its `.1` copy take a few hundred MB.
- An improve's stages are the runs the server lists with that improve as their parent
  (`parent_operation_id`): a stage that is not among the runs fetched is not listed.
- The lessons of a run need a server that returns `lessons` on its improve and
  `first_lessons` runs (cognee #7094). A lesson's text stays on the run after
  `forget()` removes the lesson, so the page still lists it; when the whole dataset is
  deleted, the server no longer returns the run's lessons. A run that stopped before it
  distilled, or a `first_lessons` run that failed, lists none.
- A `first_lessons` run that wrote nothing does not say why (a repository cloned from a
  URL, no LLM, enola unavailable): the server keeps the reason but does not return it.
  A run that found no room for more lessons or no changed file shows 0 stored and 0
  rejected, with no reason; when no Markdown file changed, the server writes no run at all.
- Server errors come only from the first megabyte of each server start. The default
  server log, `server-console.log`, is the server's console output as the plugin keeps
  it: the first 1 MiB of each start (the previous start in `.1`), which a busy server
  fills within minutes. Later server errors do not reach the page; point
  `INSPECTOR_SERVER_LOG` at another log to read them. Cognee's own log in
  `~/.cognee/logs/` is not the default: each Cognee process starts a new file there
  and deletes all but the 10 newest, so the running server's file can disappear.
- The reason for an enola failure needs a server that returns `error_message` on its
  runs; an older one shows only that enola failed.
- The backlog is read from `~/.cognee-plugin/claude-code/`; `INSPECTOR_HOOK_LOG` does not move it.
  It does move the lesson cache: lessons are read from `coding/lessons` beside that log.

## Settings

| Variable | Default |
|---|---|
| `INSPECTOR_PORT` | `8030` |
| `INSPECTOR_SERVER_URL` | the base URL in `~/.cognee-plugin/api_key.json`, else `http://localhost:8011` |
| `INSPECTOR_SERVER_LOG` | `~/.cognee-plugin/claude-code/server-console.log` (the server the plugin starts) |
| `INSPECTOR_HOOK_LOG` | `~/.cognee-plugin/claude-code/hook.log` (the lesson cache is read from beside it) |

It binds to `127.0.0.1` and answers only requests addressed to `127.0.0.1`, `localhost`
or `[::1]` on its port, so a web page that points its own name at your machine (DNS
rebinding) cannot read it. It uses the plugin's cached API key only to ask the server for
its runs, and only the server that key was cached for: with `INSPECTOR_SERVER_URL` set
to another server, or a cache that names no server, it sends no key and the page header
says so. It never follows a redirect with the key. The runs on the page are the current
key's: when the cached key or the server changes, the key is removed, or the server
answers 401, the runs fetched so far leave the page, with the sessions only they named,
and an open page goes back to the newest rows. A timeout or a refused connection keeps
them, so a short outage does not empty the page.

Everything it shows goes through the plugin's own sanitizer (`_capture_policy.sanitize`,
the one the plugin runs on what it logs and sends): `<private>` spans are removed, and
secrets are masked, in free text (API keys, tokens, auth headers, connection URLs,
`key=value` credentials, private keys) as well as under keys named like a secret. The
page always masks: `COGNEE_CAPTURE_REDACT=false` does not turn it off here. Extra
patterns in `COGNEE_CAPTURE_REDACT_PATTERNS` apply as they do in the plugin's hooks:
set in the inspector's environment, or else in the plugin's config file
(`~/.cognee/.env`, or the file `COGNEE_ENV_FILE` names), which the inspector reads for
this setting only and does not change. An invalid one stops the inspector at start,
with a message naming it and where it was set.
The session picker is masked too. The page chooses a session by an opaque value that
the inspector makes (new on each start), never by the session's id, so a pattern that
hides session ids hides them everywhere; two sessions that look alike once masked get a
short suffix from that value. After a restart of the inspector, a page left open drops
the session it had chosen and shows the newest rows of all sessions.
It uses the Python standard library, the plugin's own sanitizer and the plugin's parser
of its config file only.

What the sanitizer does not catch, the page shows:

- A key is treated as secret only when its name ends in a secret word (`api_key`,
  `token`, `password`, ...): `accessToken` or `password_hash` are not.
- A `<private>` span that opens on one server log line and closes on the next is not
  removed: each line is masked on its own.
- It sometimes hides harmless text that looks like a credential, such as the first word
  of a skipped command (`first_token`).
