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
| Hook runs | which hook fired (SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, Stop, SessionEnd), with which script, for how long and how it ended | `~/.cognee-plugin/claude-code/hook-trace.log` (hook tracing, see below) |
| Plugin events | every event the plugin logs (prompt, recall, capture, lessons, review) | `~/.cognee-plugin/claude-code/hook.log` |
| Server runs | pipeline and operation runs; an improve run expands to its stages | `GET /api/v1/activity/pipeline-runs` |
| enola | each enola command the server ran | the server log |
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
bookkeeping events; "Errors only" keeps failures; "Late answers only" keeps the enola
runs that missed their time limit (the server's `enola timed out after N seconds` log
line), which are also marked "late" in the list. A server run that failed with
`EnolaSnapshotError` is marked "enola failed": the run does not say whether enola timed
out or crashed, so it is not counted as late. The header shows the plugin's capture
backlog: how many captures are still waiting to be sent, and how old the oldest is.

## Hook tracing

Hook runs are recorded only while hook tracing is on. It is off by default:

```bash
touch ~/.cognee-plugin/claude-code/hook-trace.on    # on, from the next hook
rm ~/.cognee-plugin/claude-code/hook-trace.on       # off
```

While it is on, the hook runner appends two lines per hook run to `hook-trace.log`
(started, finished) with the host's event name, the script, the session id, the tool
name, the duration and the outcome. It writes names only, never the prompt, the tool
input or the reply. The file is rotated to `hook-trace.log.1` at 2 MB. The page header
says whether tracing is on.

## What it does not do

- It is read-only: it changes no plugin state and writes nothing to the server.
- It shows events and runs, not each raw HTTP request and response.
- It reads the Claude Code plugin's log only, and about the last 600 KB of each log.
- Improve stages appear only on a server that stores them on the run row.
- It shows no duration for an enola run: the server logs only its start, and its timeout.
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
environment. It uses the Python standard library and the plugin's own scripts only.
