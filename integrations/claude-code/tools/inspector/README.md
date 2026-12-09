# Cognee inspector

A small local page for watching what the Claude Code plugin and the Cognee server do
while you test: one timeline, newest first, refreshed every 2.5 seconds.

```bash
python3 integrations/claude-code/tools/inspector/inspector.py
# open http://127.0.0.1:8030
```

It merges five sources:

| Source | What it shows | Where it comes from |
|---|---|---|
| Hook runs | which hook fired (SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, Stop, SessionEnd), with which script, for how long and how it ended, the line the user was shown and the text added for Claude | the `hook_run` records in `~/.cognee-plugin/claude-code/hook.log` (see below) |
| Plugin events | every event the plugin logs (prompt, recall, capture, lessons, review) | `~/.cognee-plugin/claude-code/hook.log` |
| Server runs | pipeline and operation runs; an improve run expands to its stages and says what started it | `GET /api/v1/activity/pipeline-runs`, and the plugin's `improve_fired` events |
| enola | each enola command the server ran, and each code-graph question the plugin asked on a file read, with the time the answer took | the server log, and the `file_context_*` events in `hook.log` |
| Server log | improve, distillation and code-graph lines, and errors | the server log |

Each row has seven columns: time, source, session, hook, event, a one-line summary of
the event's details, and the duration of a hook run or a server run (5 seconds or more
is highlighted). Every row shows the session it belongs to. An event that names no session takes the
session of its process when that process named exactly one; an event from a process
that serves several sessions (the cloud worker) shows none. The hook filter narrows the page to one hook
(for example `Stop`): its runs and the events those runs logged. Click a session id to show only that
session, click a row to expand its details. An event that names lessons (the lists a
session start and a prompt are given, and the first-prompt block) shows their text under the row, read from the
plugin's lesson cache. "Hide routine events" drops the plugin's
bookkeeping events; "Errors only" keeps failures; "enola failures only" keeps the server
runs that failed in enola.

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
The code lookup at prompt time logs no time and has no row.

An improve run shows what started it ("started by final", or "auto" with its reason)
from the plugin's `improve_fired` event. The run and the event share no id: an event
goes to the latest improve run of its session that started at or before it, so two
improves of one session close together can be matched wrongly.

The header shows the plugin's capture backlog: how many captures are still waiting to be
sent, and how old the oldest is.

## Hook runs

The hook runner writes one `hook_run` record to `hook.log` when a hook run ends: the
host's event name, the script, the session, the tool, the subagent, the duration, how it
ended (`ok`, an exit code, a crash), the line the user was shown, and the full text the
hook added for Claude. It never records the prompt or the tool input.

A hook row stands where the run started (the record's time less its duration), so the
events that run logged come after it. Its details show the line the user was shown, or
"silent" when they were shown none; expand the row to read the text added for Claude.
On the row of a prompt's hook, the details also give the turn's capture counts, read from
that line: how many captures (prompt, traces, answer) were saved, how many were held back
(buffered, not saved yet) and the backlog. A turn with captures held back carries a "held
back" badge. The counts are read from the line's wording (`saved last turn N prompt / N
trace / N answer`, `buffered last turn …`, `N awaiting replay`); if the plugin rewords
the line, the row shows the line without the counts.

The record has whole seconds, so a run's start can be up to a second early, and two
hooks that ran in the same second are not interleaved with each other's events. A hook
that is still running has no row yet.

## What it does not do

- It is read-only: it changes no plugin state and writes nothing to the server. It
  counts the backlog itself instead of importing the plugin's `_plugin_common`, which
  loads `~/.cognee/.env` and can restart the process in the plugin's venv.
- It shows events and runs, not each raw HTTP request and response.
- It reads the Claude Code plugin's log only, and about the last 600 KB of each log.
- Improve stages appear only on a server that stores them on the run row.
- The reason for an enola failure needs a server that returns `error_message` on its
  runs; an older one shows only that enola failed.
- The backlog is read from `~/.cognee-plugin/claude-code/`; `INSPECTOR_HOOK_LOG` does not move it.

## Settings

| Variable | Default |
|---|---|
| `INSPECTOR_PORT` | `8030` |
| `INSPECTOR_SERVER_URL` | the base URL in `~/.cognee-plugin/api_key.json`, else `http://localhost:8011` |
| `INSPECTOR_SERVER_LOG` | `~/.cognee-plugin/claude-code/server-console.log` (the server the plugin starts) |
| `INSPECTOR_HOOK_LOG` | `~/.cognee-plugin/claude-code/hook.log` |

It binds to `127.0.0.1`, uses the plugin's cached API key only to ask the server for
its runs, and only the server that key was cached for: with `INSPECTOR_SERVER_URL` set
to another server it sends no key and the page header says so.

Everything it shows goes through the plugin's own sanitizer (`_capture_policy.sanitize`,
the one the plugin runs on what it logs and sends): `<private>` spans are removed, and
secrets are masked, in free text (API keys, tokens, auth headers, connection URLs,
`key=value` credentials, private keys) as well as under keys named like a secret. The
page always masks: `COGNEE_CAPTURE_REDACT=false` does not turn it off here. Extra
patterns in `COGNEE_CAPTURE_REDACT_PATTERNS` apply when set in the inspector's
environment; an invalid one stops the inspector at start, with a message naming it.
It uses the Python standard library and the plugin's own sanitizer only.

What the sanitizer does not catch, the page shows:

- A key is treated as secret only when its name ends in a secret word (`api_key`,
  `token`, `password`, ...): `accessToken` or `password_hash` are not.
- A `<private>` span that opens on one server log line and closes on the next is not
  removed: each line is masked on its own.
- It sometimes hides harmless text that looks like a credential, such as the first word
  of a skipped command (`first_token`).
