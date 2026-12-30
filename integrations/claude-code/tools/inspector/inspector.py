#!/usr/bin/env python3
"""Cognee inspector: one timeline of what the plugin and the server did.

A development tool, not part of the plugin's hooks. Read-only: it reads the
Claude Code plugin's hook event log and the Cognee server's log, and asks the
server for its pipeline/operation runs (an improve lists the runs it started as
its stages, and the coding lessons it stored and rejected, on a server that
sends them). It changes
nothing, sends requests only to the Cognee server the plugin already uses, and
binds to 127.0.0.1.

    python3 inspector.py            # http://127.0.0.1:8030

Settings (environment):
    INSPECTOR_PORT         port to listen on (default 8030)
    INSPECTOR_SERVER_URL   Cognee server (default: the plugin's cached base URL,
                           else http://localhost:8011)
    INSPECTOR_SERVER_LOG   server log to read (default: the console log of the
                           server the plugin starts)
    INSPECTOR_HOOK_LOG     hook event log (default: the plugin's hook.log); the
                           lesson cache is read from beside it (``coding/lessons``)

The whole of each log is read, its rotated copy (``<name>.1``) included: once
on the first request, then only what was appended. The page shows 300 rows at
a time: "Older" asks for the rows just older than the last one shown (a cursor
on that row, ``before``), so rows arriving meanwhile do not shift the pages.
Its filters are applied here, so a page holds 300 rows that match.

The server's newest runs and its health are fetched by a thread of their own
while a page is open (``_Poller``); a page answers from what it last brought,
so a server that does not answer does not hold up the live page's rows from
the logs. Older runs are still asked for inside a request (``_older_runs``).

An event that names lessons by id (the lists a session start and a prompt are
given) is shown with their text, read from the plugin's lesson cache.

Everything the page receives goes through the plugin's own sanitizer
(``_capture_policy.sanitize``): ``<private>`` spans are removed and secrets
(API keys, tokens, auth headers, connection URLs, ...) are masked, in free
text as well as under secret-named keys. The page always masks: the plugin's
``COGNEE_CAPTURE_REDACT`` switch does not turn it off here. Custom patterns
(``COGNEE_CAPTURE_REDACT_PATTERNS``) are taken as the hooks take them: from the
environment, else from the plugin's config file (``~/.cognee/.env``); an
invalid one stops the inspector at start. A text filter matches what the page
would show, after masking.

The page header also shows the plugin's capture backlog: the entries in its
bridge files and spool, counted here as the plugin's ``warmup_backlog`` counts
them. The inspector does not import ``_plugin_common``: importing it loads
``~/.cognee/.env`` and can re-exec the process into the plugin's venv.

Hook runs ("which hook fired, for how long, how it ended, what the user was
shown and what was added for Claude") come from the ``hook_run`` records the
hook runner writes to the hook event log, one per run.
"""

from __future__ import annotations

import calendar
import hashlib
import heapq
import hmac
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from operator import itemgetter
from pathlib import Path
from typing import NamedTuple

HOME = Path.home()
PLUGIN_DIR = HOME / ".cognee-plugin"
PORT = int(os.environ.get("INSPECTOR_PORT", "8030"))
KEY_FILE = PLUGIN_DIR / "api_key.json"
HOOK_LOG = Path(os.environ.get("INSPECTOR_HOOK_LOG") or PLUGIN_DIR / "claude-code/hook.log")
SERVER_LOG = Path(
    os.environ.get("INSPECTOR_SERVER_LOG") or PLUGIN_DIR / "claude-code/server-console.log"
)
LESSON_CACHE = HOOK_LOG.with_name("coding") / "lessons"
PAGE = Path(__file__).with_name("index.html")
# The plugin's capture backlog (``_plugin_common``: ``_BRIDGE_DIR``, the spool,
# ``_BUFFERED_AT_KEY``). A test checks this count against ``warmup_backlog``.
BRIDGE_DIR = PLUGIN_DIR / "claude-code" / "bridge"
SPOOL_DIR = PLUGIN_DIR / "claude-code" / "spool"
BUFFERED_AT_KEY = "_buffered_at"
# The plugin's scripts: the sanitizer comes from there, so the page masks
# exactly as the plugin does, and so does the parser of the plugin's config
# file. Neither ``_capture_policy`` nor ``_env_file`` has import-time effects.
PLUGIN_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
# First on the path: the other hosts' plugins have modules of the same names.
if str(PLUGIN_SCRIPTS) in sys.path:
    sys.path.remove(str(PLUGIN_SCRIPTS))
sys.path.insert(0, str(PLUGIN_SCRIPTS))

import _capture_policy  # noqa: E402
from _capture_policy import _list_env, sanitize  # noqa: E402
from _env_file import env_file_path, parse_env_file  # noqa: E402

# What masking writes in place of what it hides. A text filter compares with
# the masked row; it may look at the raw line first only for a query that
# cannot overlap one of these (no bracket, and not inside one).
MARKERS = [f"[redacted:{kind}]" for kind, _ in getattr(_capture_policy, "_COMPILED", [])] + [
    "[redacted:custom]",
    "[redacted:credential]",
    getattr(_capture_policy, "PRIVATE_PLACEHOLDER", "[private]"),
]


def _server_url() -> str:
    """The server the plugin talks to: the setting, else its cached base URL."""
    url = os.environ.get("INSPECTOR_SERVER_URL", "").strip()
    if not url:
        try:
            url = str(json.loads(KEY_FILE.read_text()).get("base_url") or "")
        except (OSError, ValueError):
            url = ""
    return (url or "http://localhost:8011").rstrip("/")


SERVER = _server_url()

# Rows on one page.
PAGE_ROWS = 300
# Rows a text filter reads and masks to answer one request. A filter that
# matches rarely stops there, and the page says how far back it looked.
TEXT_CHECKS = 50_000
# Server runs asked for on every refresh, and per request when a page reaches
# further back than the runs fetched so far (at most RUN_FETCHES of those).
RUNS_NEWEST = 100
RUNS_PAGE = 500
RUN_FETCHES = 20
# How long the server gets to answer a request for runs, and its health check.
RUNS_TIMEOUT = 8
HEALTH_TIMEOUT = 3
# The newest runs and the health are fetched in a thread of their own, at most
# once in this many seconds, and only while a page asks for them.
POLL_GAP = 2.0
# A pid names one process only for a while: pids are reused. Events of one pid
# more than this many seconds apart are not taken as the same process.
PID_GAP = 900
READ_BLOCK = 4 << 20

ANSI = re.compile(r"\x1b\[[0-9;]*m")
LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)\s+\[(\w+)\s*\]\s+(.*)$")
# Server log lines worth a row: enola, improve, distillation, code graph, reviews, failures.
SERVER_KEEP = re.compile(
    r"enola|improve|distill|Coding unit|code_graph|Code repo|review|locate|"
    r"PermissionDenied|raised \(Status|Traceback|abandoned|Applying migration|"
    r"Building memory|is indexed|memory is fully built",
    re.IGNORECASE,
)
# What the server raises when an enola run fails (cognee/tasks/code_graph/enola.py):
# a timeout, a non-zero exit, a path that is not a directory, no facts.jsonl, or
# an unsupported snapshot format. The run's ``error_message`` says which.
ENOLA_ERROR_CLASS = "EnolaSnapshotError"
# A short label for each of those messages. The page always shows the full
# message too, so a reworded message loses only the label.
ENOLA_REASONS = (
    (re.compile(r"timed out after ([\d.]+) seconds"), "enola timed out after {0} s"),
    (re.compile(r"exited with code (-?\d+)"), "enola crashed (exit {0})"),
    (re.compile(r"is not a directory"), "repository path is not a directory"),
    (re.compile(r"no facts\.jsonl"), "enola wrote no facts.jsonl"),
    (re.compile(r"format_version"), "unsupported enola snapshot format"),
)
# The record the hook runner writes for each run (hook_runner._log_run), under
# its legacy and its canonical event name.
HOOK_RUN_EVENTS = ("hook_run", "runner.hook_run")
# How far back in the log a run's record looks for the events the run logged:
# the record is written when the run ends, after them.
RUN_LOOKBACK = 60
# The capture counts in the line a prompt's hook shows (the plugin's
# ``saves_segment`` and ``buffered_saves_segments``). The last two parts are
# left out by the plugin when nothing was held back and nothing awaits replay.
CAPTURES_SAVED = re.compile(r"saved last turn (\d+) prompt / (\d+) trace / (\d+) answer")
CAPTURES_HELD = re.compile(r"buffered last turn (\d+) trace / (\d+) answer")
CAPTURES_BACKLOG = re.compile(r"(\d+) awaiting replay")
# Error lines this close together are one failure logged by several layers.
BURST_SECONDS = 2.0
# uvicorn's access line: the request an error burst failed, which ends it.
ACCESS_LINE = re.compile(r'^INFO:\s+\S+ - "(\w+) (\S+) HTTP/[\d.]+" (\d{3})')
TRACE_FRAME = re.compile(r'^\s+File "([^"]+)", line (\d+), in (\S+)')
TRACE_EXCEPTION = re.compile(
    r"^[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Timeout)\w*(?::|$)"
)
# The frames kept for an error row: the last ones, nearest to where it was raised.
TRACE_FRAMES = 8
# The logger name cognee writes after a line's message: ``[cognee.shared.logging_utils]``,
# at the end of the line or before the line's ``key=value`` fields.
LOGGER_TAG = re.compile(r"\s*\[([\w.()<>]+)\](?=\s*$|\s+[\w.]+=)")
# The code-graph logger: while a repository is indexed it writes a warning for
# every import it cannot resolve, thousands of lines that quote the repository's
# own paths. Its lines other than errors are rows only with the "code-graph
# log" filter on.
CODE_GRAPH_LOGGER = "code_graph"
# Plugin events the page hides with "Hide routine events" (unless an error), by
# their legacy name: the one ``event`` holds by default and ``legacy_event``
# holds under COGNEE_LOG_EVENT_SCHEMA=2. Exact names, so a failure that shares
# a prefix with routine events (``bootstrap_server_unhealthy``) is not hidden.
ROUTINE = frozenset(
    {
        "store_session_key",
        "mode_decision",
        "prompt_session_key",
        "context_lookup_session_key",
        "sync_session_key",
        "sync_payload",
        "runtime_state_connection_lookup_failed",
        "runtime_state_connection_not_found",
        "runtime_state_users_me_failed",
        "state_sweep",
        "observer_skipped",
        "exit_watcher_started",
        "endpoint_mode_selected",
        "bootstrap_complete",
        "bootstrap_owns_ready",
        "bootstrap_registered",
        "bootstrap_spawned",
        "bootstrap_waiting_for_peer",
        "final_sync_once_claimed",
        "final_sync_once_already_claimed",
        "final_sync_once_released",
        "final_sync_once_pruned",
        "final_sync_once_no_token",
        "sync_start_delayed",
        "sync_detached_skipped_duplicate",
    }
)
# State lookups that miss are frequent and harmless: not errors on the page.
HARMLESS_FAILURES = ("runtime_state_",)
# The words in an event's name that say it is a failure. A test runs every name
# the plugin logs (``event_names.EVENT_NAMES``) through this rule against a
# reviewed list, so a new event is classed on purpose.
FAILURE_WORDS = re.compile(
    r"fail|error|blocked|denied|exception|crash|timeout|rejected|invalid|unusable|"
    r"unreadable|unhealthy|unchecked|fatal|bad_response|exited_before|_down$"
)
# How a hook tells Claude Code to block what it is about (a tool call, a prompt):
# exit status 2. A deliberate refusal, not a failure of the hook.
BLOCK_EXIT_CODE = 2
# The time the plugin gives a code-graph question on a file read
# (``file-context.py``: COGNEE_FILE_CONTEXT_BUDGET, default 3 s). An answer that
# took the whole budget, or a question that timed out, is late.
FILE_CONTEXT_BUDGET_ENV = "COGNEE_FILE_CONTEXT_BUDGET"
FILE_CONTEXT_BUDGET_DEFAULT = 3.0
# The question gets only what is left of the budget once the lookup has begun,
# so a question that ran out of time stops a little short of the whole budget.
LATE_SLACK_MS = 50
# How the plugin's deadline says a question ran out of time
# (``_deadlines.bounded_call``: ``TimeoutError("read deadline exhausted")``), and
# how a socket timeout says it. The plugin logs only the message, so this
# matches text: a reworded message is no longer recognised here, though the
# time check above still catches a question that used the whole budget.
TIMED_OUT = re.compile(r"deadline exhausted|timed? ?out", re.IGNORECASE)
# How long after a failed code-graph question the same process may log the
# lookup's outcome (``file_context_skipped`` / ``_injected``): that event
# repeats the failed question's time and is not a question of its own.
QUESTION_FOLLOW_SECONDS = 30
# The read gate asks enola's code index and waits for it at most a few seconds
# (``_server_wait.read_within_limit``). When the wait runs out it logs ``late``
# (``server.late``) with ``what`` naming who did not answer, the time waited
# (``waited_s``) and the limit. Memory recall logs the same event for "Cognee
# memory": only the code index's is a late question.
READ_GATE_LATE = "late"
CODE_INDEX = "the code index"
SOURCES = ("hook", "plugin", "run", "enola", "server")

_order = itemgetter("order")


def _first_not_older(rows: list[dict], cursor) -> int:
    """The index of the first row (sorted by order) whose order is not below ``cursor``.

    ``bisect_left(rows, cursor, key=_order)`` does the same from Python 3.10 on.
    The inspector runs under the hooks' ``python3``, which can be 3.9.
    """
    low, high = 0, len(rows)
    while low < high:
        middle = (low + high) // 2
        if rows[middle]["order"] < cursor:
            low = middle + 1
        else:
            high = middle
    return low


def _mask(value):
    """The plugin's sanitizer, always on: ``<private>`` spans removed, secrets masked.

    The plugin lets ``COGNEE_CAPTURE_REDACT`` turn its secret patterns off. The
    page never shows a secret, so the switch is dropped from this process (the
    plugin's own processes are not touched).
    """
    os.environ.pop("COGNEE_CAPTURE_REDACT", None)
    return sanitize(value)


# The key of the opaque value that names a session to the page, new on each
# start: the page can choose a session without being given its id.
_SESSION_SECRET = os.urandom(16)
# Drawn at the same time, and sent in the page header: when it changes, the
# inspector restarted, and the page drops the session it had chosen, whose
# value no session has any more.
_START_ID = os.urandom(8).hex()


@lru_cache(maxsize=4096)
def _session_token(session: str) -> str:
    """The value the page sends back to choose ``session`` (the picker's value,
    a row's ``session_key``): it says nothing about the session's id, which a
    masking pattern may hide. The same session gets the same value until the
    inspector restarts."""
    digest = hmac.new(_SESSION_SECRET, session.encode("utf-8", "replace"), hashlib.sha256)
    return "s" + digest.hexdigest()[:16]


def _session_label(session: str, masked: str) -> str:
    """How the page names a session: its first 8 characters, or all of its
    masked form when masking changed it."""
    return masked[:8] if masked == session else masked


REDACT_PATTERNS = "COGNEE_CAPTURE_REDACT_PATTERNS"


def check_redact_patterns() -> None:
    """Take the custom masking patterns as the plugin's hooks take them, and exit
    with a message when they cannot be used.

    The plugin README has users set ``COGNEE_CAPTURE_REDACT_PATTERNS`` in the
    plugin's config file (``~/.cognee/.env``, or ``COGNEE_ENV_FILE``), and a
    shell export wins over the file. The inspector reads that one setting from
    the file with the plugin's own parser, which changes nothing, and puts it
    in its environment, where the sanitizer reads it.

    The sanitizer compiles the patterns on every call, so a bad one would fail
    every request and the page would only say the inspector is not reachable.
    The inspector never falls back to unmasked output.
    """
    name, where = REDACT_PATTERNS, "the environment"
    if name not in os.environ:
        path = env_file_path()
        value = parse_env_file(path).get(name)
        if value:
            os.environ[name], where = value, str(path)
    try:
        patterns = _list_env(name, separator="\n")
    except ValueError as error:
        raise SystemExit(f"{name} in {where} cannot be read: {error}") from None
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as error:
            raise SystemExit(
                f"{name} in {where} has an invalid pattern {pattern!r}: {error}"
            ) from None


def _session_of(detail) -> str:
    """The session a hook event names, without the host prefix."""
    if not isinstance(detail, dict):
        return ""
    for key in ("session", "session_id", "value"):
        value = detail.get(key)
        if isinstance(value, str) and re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", value):
            return value.replace("claude_", "")
    return ""


def _stamp(value) -> tuple[str, str]:
    """A timestamp as (the second the page shows, its fraction of a second).

    The plugin stamps its log to the millisecond (older lines have whole
    seconds); the server's log and its runs may carry a fraction too. The
    fraction orders rows inside one second.
    """
    text = str(value or "")
    match = re.match(r"\.(\d+)", text[19:])
    return text[:19], match.group(1) if match else ""


def _seconds(ts: str) -> float:
    """A shown second (UTC, as every log writes it) as a Unix time; 0 when unreadable."""
    try:
        return datetime.fromisoformat(ts[:19]).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def _one_session(named) -> str:
    """The session a process's unnamed events belong to: the only one it named.

    A hook process runs for one session. A process that serves several (the
    cloud worker) logs for all of them, so its unnamed events get none.
    """
    return next(iter(named)) if named and len(named) == 1 else ""


def _logger_of(text: str) -> tuple[str, str]:
    """A server line's logger name, and the line without it ("" when it names none)."""
    tag = LOGGER_TAG.search(text)
    if tag is None:
        return "", text
    return tag.group(1), text[: tag.start()] + text[tag.end() :]


def _json_of(line: str) -> dict | None:
    start = line.find("{")
    if start < 0:
        return None
    try:
        event = json.loads(line[start:])
    except json.JSONDecodeError:
        return None
    return event if isinstance(event, dict) else None


def _raw_says(q: str) -> bool:
    """Whether a query's absence from a raw line proves its absence once masked."""
    if not q.isascii() or any(c in q for c in '"\\[]'):
        return False
    return not any(q in marker.lower() for marker in MARKERS)


def _is_hook_run(event: dict) -> bool:
    return event.get("event") in HOOK_RUN_EVENTS or event.get("legacy_event") in HOOK_RUN_EVENTS


def _event_names(event: dict) -> tuple[str, ...]:
    """An event's names: the one it was logged under, and its legacy one if any."""
    return tuple(str(event.get(key) or "") for key in ("event", "legacy_event"))


def _run_start(detail: dict, ended: str) -> tuple[str, str]:
    """When a run started, as (second, fraction).

    The runner records it (``started_at``, to the millisecond). A record written
    before it did gives only its end, in whole seconds: the start is then that
    end less the run's duration, which can be up to a second early but never
    later than the run's first event.
    """
    started = str(detail.get("started_at") or "")
    if _seconds(started):
        return _stamp(started)
    return _end_less_duration(ended, detail.get("duration_ms"))


def _end_less_duration(ended: str, duration_ms) -> tuple[str, str]:
    """A run's start from its end (a whole second) and its duration."""
    try:
        end = calendar.timegm(time.strptime(ended, "%Y-%m-%dT%H:%M:%S"))
        start_ms = end * 1000 - max(0, int(duration_ms))
    except (TypeError, ValueError, OverflowError):
        return ended, ""
    second = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(start_ms // 1000))
    return second, f"{start_ms % 1000:03d}"


def _run_outcome(detail: dict) -> str:
    outcome = str(detail.get("outcome") or "")
    if outcome == "exit":
        return f"exit {detail.get('exit_code')}"
    return "crashed" if outcome == "crash" else outcome


def _status_lines(detail: dict) -> list[str]:
    """The lines that can hold a prompt hook's status line, in the order to try.

    The recall hook puts its status line first in what it adds for Claude; a
    notice (a changed server URL, an invalid capture pattern) goes before it,
    separated by a blank line, and is also what the user is shown. Only those
    places are read: the rest of the added text is recalled memory, which can
    quote an old status line.
    """
    lines = []
    shown = detail.get("shown")
    if isinstance(shown, str):
        lines += shown.splitlines()
    added = detail.get("added_for_claude")
    if isinstance(added, str) and added:
        lines.append(added.split("\n", 1)[0])
        _notice, gap, rest = added.partition("\n\n")
        if gap and rest:
            lines.append(rest.split("\n", 1)[0])
    return lines


def _captures(hook: str, detail: dict) -> dict | None:
    """The capture counts a prompt's hook reports, read from its status line.

    They describe the previous turn: the plugin reads its counter and resets it
    when the next prompt comes. Kept per kind: saved prompts, traces and answers,
    traces and answers held back (buffered, not saved yet), and the backlog
    waiting for replay. ``None`` for another hook, or when the line carries no
    counts (reworded, or recall did not run).
    """
    if hook != "UserPromptSubmit":
        return None
    for line in _status_lines(detail):
        saved = CAPTURES_SAVED.search(line)
        if not saved:
            continue
        held = CAPTURES_HELD.search(line)
        backlog = CAPTURES_BACKLOG.search(line)
        prompt, trace, answer = map(int, saved.groups())
        return {
            "saved": {"prompt": prompt, "trace": trace, "answer": answer},
            "held_back": dict(zip(("trace", "answer"), map(int, held.groups())))
            if held
            else {"trace": 0, "answer": 0},
            "backlog": int(backlog.group(1)) if backlog else 0,
        }
    return None


def _hook_level(detail: dict) -> str:
    """A crash is an error, and so is an exit with a status other than 0 (done)
    and 2 (a deliberate block)."""
    outcome = detail.get("outcome")
    if outcome == "crash":
        return "error"
    if outcome == "exit" and detail.get("exit_code") not in (0, BLOCK_EXIT_CODE):
        return "error"
    return "info"


def _hook_row(order, pid, hook, detail, ref) -> dict:
    """A hook run's row. Its detail (with the text added for Claude, which can be
    long) is read back from the log when the row is shown."""
    tool = f" [{detail['tool']}]" if detail.get("tool") else ""
    args = detail.get("args") if isinstance(detail.get("args"), list) else []
    script = " ".join([str(detail.get("script") or ""), *map(str, args)])
    state = ", ".join(filter(None, [f"{detail.get('duration_ms')} ms", _run_outcome(detail)]))
    return {
        "ts": order[0],
        "order": order,
        "source": "hook",
        "level": _hook_level(detail),
        "blocked": detail.get("outcome") == "exit" and detail.get("exit_code") == BLOCK_EXIT_CODE,
        "title": f"{hook}{tool}: {script} ({state})",
        "pid": pid,
        "hook": hook,
        "session": str(detail.get("session") or "").replace("claude_", ""),
        "captures": _captures(hook, detail),
        "_ref": ref,
    }


def _enola_question(event: dict, detail) -> int | float | None:
    """How long a code-graph question to the server took, in milliseconds; ``None``
    when the event is not one.

    The plugin asks the server, which answers from the graph enola built. Three
    events record a question that was sent: an answer (``file_context_injected``),
    no answer (``file_context_skipped``, reason ``empty``) and a failure
    (``file_context_error`` at stage ``code``). The first two carry the time of
    the code-graph answer (``code_ms``); the failure only that of the whole lookup.
    """
    if not isinstance(detail, dict):
        return None
    names = _event_names(event)
    took = None
    if "file_context_injected" in names or (
        "file_context_skipped" in names and detail.get("reason") == "empty"
    ):
        took = detail.get("code_ms")
    elif _failed_question(names, detail):
        took = detail.get("elapsed_ms")
    return took if isinstance(took, (int, float)) and not isinstance(took, bool) else None


def _code_index_late(legacy: str, detail) -> bool:
    """Whether a plugin event is the read gate's record of a question to the code
    index that ran out of time."""
    return (
        legacy == READ_GATE_LATE and isinstance(detail, dict) and detail.get("what") == CODE_INDEX
    )


def _waited_ms(detail: dict) -> int | None:
    """How long the read gate waited before it gave up, in milliseconds."""
    waited = detail.get("waited_s")
    if isinstance(waited, (int, float)) and not isinstance(waited, bool):
        return round(waited * 1000)
    return None


def _event_level(names, legacy: str) -> str:
    """A plugin event's level, from its names (the logged one and the legacy one)."""
    if legacy.startswith(HARMLESS_FAILURES):
        return "info"
    if any(FAILURE_WORDS.search(name) for name in names):
        return "error"
    return "info"


def _failed_question(names, detail) -> bool:
    return "file_context_error" in names and detail.get("stage") == "code"


def _question_budget_ms() -> float:
    """The plugin's time limit for a code-graph question, as this process sees it."""
    try:
        seconds = float(os.environ.get(FILE_CONTEXT_BUDGET_ENV) or FILE_CONTEXT_BUDGET_DEFAULT)
    except ValueError:
        seconds = FILE_CONTEXT_BUDGET_DEFAULT
    return max(0.0, seconds) * 1000


def _used_budget(took_ms) -> bool:
    """Whether a time (in milliseconds) took the whole budget, give or take the
    little the lookup spends before the question starts."""
    return (
        isinstance(took_ms, (int, float))
        and not isinstance(took_ms, bool)
        and took_ms + LATE_SLACK_MS >= _question_budget_ms()
    )


def _question_late(names, detail, took_ms) -> bool:
    """Whether a code-graph question missed the plugin's time limit: it timed
    out, or it took the whole budget."""
    if _failed_question(names, detail) and TIMED_OUT.search(str(detail.get("error") or "")):
        return True
    return _used_budget(took_ms)


def _enola_reason(message: str) -> str:
    """The short label for an enola failure's message; empty when none fits."""
    for pattern, label in ENOLA_REASONS:
        found = pattern.search(message)
        if found:
            return label.format(*found.groups())
    return ""


def _error_text(error: Exception) -> str:
    """An error for the page's header: masked first, then cut."""
    return _mask(f"{type(error).__name__}: {error}")[:120]


def _lesson(data_id: str) -> dict:
    """One lesson an event names by id, read from the plugin's lesson cache.

    A cached lesson is the stored document: ``Lesson-Type:`` / ``State-Key:``
    header lines, a ``# Session learning`` title, then the statement. Bytes that
    are not UTF-8 are replaced, as the log readers replace them.
    """
    safe = re.sub(r"[^A-Za-z0-9-]", "", str(data_id))
    try:
        raw = (LESSON_CACHE / f"{safe}.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"id": safe, "type": "", "text": "(not in the plugin's lesson cache)"}
    kind, body = "", []
    for line in raw.splitlines():
        if line.startswith("Lesson-Type:"):
            kind = line.split(":", 1)[1].strip()
        elif not line.startswith(("State-Key:", "#")) and line.strip():
            body.append(line.strip())
    return {"id": safe, "type": kind, "text": " ".join(body)}


def _lessons_of(detail) -> list[dict]:
    """The lessons an event names: its ``lesson_ids`` (``coding_start_lessons``,
    ``coding_prompt_lessons``, ``coding_block_delivered``)."""
    ids = detail.get("lesson_ids") if isinstance(detail, dict) else None
    if not isinstance(ids, list):
        return []
    return [_lesson(data_id) for data_id in ids if isinstance(data_id, str)]


REVIEWER_RETURNED = ("reviewer_returned", "review.reviewer_returned")


def _review_of(names, detail) -> dict | None:
    """A reviewer's run, from the event its return logs (``reviewer_returned``).

    The problems it proved come first, in its own words; then how many
    conclusions passed and how many it left unchecked. ``no_list`` says the
    answer ended without a conclusion list that could be read.
    """
    if not isinstance(detail, dict) or not any(name in REVIEWER_RETURNED for name in names):
        return None
    problems = detail.get("problems")

    def count(key: str) -> int:
        value = detail.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    return {
        "reviewer": str(detail.get("reviewer") or ""),
        "problems": [str(text) for text in problems] if isinstance(problems, list) else [],
        "passed": count("passed"),
        "unchecked": count("unchecked"),
        "no_list": detail.get("list") is False,
        "late": detail.get("late") is True,
    }


class _Log:
    """One log and its rotated copy (``<name>.1``), read forward: all of it
    once, then only the lines appended since.

    Files are known by inode, so a rotation (the log renamed to ``.1``, a new
    log started) keeps what was read. ``consistent()`` says whether the files
    still continue what was read; when they do not (truncated, rewritten), the
    owner clears its rows and calls ``restart()``. Each complete line goes to
    ``feed(line, (inode, offset, length))``; ``drop(inode)`` is called for a
    file that is gone (a rotated copy replaced by the next rotation).
    """

    HEAD = 64

    def __init__(self, path_of, feed, drop):
        self.path_of, self.feed, self.drop = path_of, feed, drop
        self.read: list[list] = []  # [inode, offset read up to, first bytes], oldest first

    def files(self) -> list[tuple[int, int, Path]]:
        """(inode, size, path) of the rotated copy and the log, oldest first."""
        path = self.path_of()
        found = []
        for candidate in (path.with_name(path.name + ".1"), path):
            try:
                stat = candidate.stat()
            except OSError:
                continue
            found.append((stat.st_ino, stat.st_size, candidate))
        return found

    def path_for(self, inode: int) -> Path | None:
        return next((path for ino, _, path in self.files() if ino == inode), None)

    @staticmethod
    def _head(path: Path) -> bytes:
        try:
            with open(path, "rb") as handle:
                return handle.read(_Log.HEAD)
        except OSError:
            return b""

    def consistent(self) -> bool:
        files = self.files()
        current = {ino: (size, path) for ino, size, path in files}
        kept = [entry for entry in self.read if entry[0] in current]
        # Only the oldest files may be gone, and what was read is still the
        # oldest of what is there, in the same order, and only grew.
        if self.read[len(self.read) - len(kept) :] != kept:
            return False
        if [ino for ino, _, _ in files[: len(kept)]] != [entry[0] for entry in kept]:
            return False
        for ino, offset, head in kept:
            size, path = current[ino]
            if size < offset or self._head(path)[: len(head)] != head:
                return False
        return True

    def restart(self) -> None:
        self.read = []

    def poll(self) -> None:
        files = self.files()
        inodes = {ino for ino, _, _ in files}
        for entry in [entry for entry in self.read if entry[0] not in inodes]:
            self.read.remove(entry)
            self.drop(entry[0])
        known = {entry[0]: entry for entry in self.read}
        for ino, size, path in files:
            entry = known.get(ino)
            if entry is None:
                entry = [ino, 0, b""]
                self.read.append(entry)
            if size > entry[1]:
                entry[1] = self._read(path, ino, entry[1])
            if len(entry[2]) < self.HEAD:
                entry[2] = self._head(path)[: min(entry[1], self.HEAD)]

    def _read(self, path: Path, inode: int, offset: int) -> int:
        """Feed the complete lines from ``offset``; return where the next read starts.

        The position moves past each line once it is fed, so a read that fails
        part way does not feed the same lines again on the next refresh.
        """
        reached = offset
        try:
            with open(path, "rb") as handle:
                if os.fstat(handle.fileno()).st_ino != inode:
                    return offset
                handle.seek(offset)
                pending = b""
                while True:
                    block = handle.read(READ_BLOCK)
                    if not block:
                        return reached
                    data, start = pending + block, 0
                    while True:
                        end = data.find(b"\n", start)
                        if end < 0:
                            break
                        text = data[start:end].decode("utf-8", errors="replace").rstrip("\r")
                        self._feed_one(text, (inode, reached, end - start))
                        reached += end - start + 1
                        start = end + 1
                    pending = data[start:]
        except OSError:
            return reached

    def _feed_one(self, text: str, ref) -> None:
        """Feed one line. A line the owner cannot turn into a row (a malformed
        record, such as a ``pid`` that is a list) is skipped: it costs its own
        row, not every request after it."""
        try:
            self.feed(text, ref)
        except Exception:
            pass

    def line(self, ref) -> str:
        """The line at ``(inode, offset, length)``, if its file is still there."""
        path = self.path_for(ref[0])
        if path is None:
            return ""
        try:
            with open(path, "rb") as handle:
                handle.seek(ref[1])
                return handle.read(ref[2]).decode("utf-8", errors="replace").rstrip("\r")
        except OSError:
            return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse to follow a redirect: urllib would resend every header, the API key
    included, to wherever it points. The redirect is reported as an error."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_KEYED_OPENER = urllib.request.build_opener(_NoRedirect)


def _open_with_key(request: urllib.request.Request, timeout: float):
    """Send a request that carries the API key: never past a redirect."""
    return _KEYED_OPENER.open(request, timeout=timeout)


def _run_lessons(value) -> dict | None:
    """The coding lessons a run stored and rejected, from the run's ``lessons``
    (cognee #7094). An improve run sends ``{"stored": [{session_id, data_id,
    statement, lesson_type}], "rejected": [{session_id, statement, reason}]}``; a
    ``first_lessons`` run, the lessons written from a repository's Markdown files
    after ``cognify()``, sends ``source_file`` instead of ``session_id``.

    ``rejected`` holds the lesson writer's own rejections (``already_known``,
    ``not_durable``, ...) as well as the quality gate's.

    None when the run kept no record of its lessons: from a server that does not
    send the field, for an improve run that did not distill in coding mode or
    stopped before it did, for a first-lessons run that was skipped or failed, and
    for a run whose dataset the key can no longer read (deleted, for one).
    """
    if not isinstance(value, dict):
        return None

    def items(key: str) -> list[dict]:
        listed = value.get(key)
        if not isinstance(listed, list):
            return []
        return [item for item in listed if isinstance(item, dict)]

    def session(item: dict) -> str:
        return str(item.get("session_id") or "").replace("claude_", "")

    return {
        "stored": [
            {
                "type": str(item.get("lesson_type") or ""),
                "text": str(item.get("statement") or ""),
                "session": session(item),
                "source": str(item.get("source_file") or ""),
            }
            for item in items("stored")
        ],
        "rejected": [
            {
                "reason": str(item.get("reason") or ""),
                "text": str(item.get("statement") or ""),
                "session": session(item),
            }
            for item in items("rejected")
        ],
    }


class Runs(NamedTuple):
    """What one request for the server's runs brought."""

    rows: list
    # Why there are no rows, if there are none because of a failure.
    error: str
    # Whose runs these are: a digest of the server and the key that was sent,
    # kept inside the inspector to notice when either changes. "" when no key
    # was sent.
    account: str
    # The server answered 401: it does not accept the key.
    refused: bool = False


def _account(key: str) -> str:
    return hashlib.sha256(f"{SERVER}\n{key}".encode()).hexdigest()


def server_runs(offset: int = 0, limit: int = RUNS_NEWEST) -> Runs:
    """One page of the server's runs, newest first, as rows; and an error, if any."""
    try:
        cache = json.loads(KEY_FILE.read_text())
        key = cache["api_key"]
    except Exception as error:
        return Runs([], _error_text(error), "")
    # The plugin caches the key with the server it is for: it is sent nowhere
    # else, and not at all when the cache does not say which server that is.
    cached_url = str(cache.get("base_url") or "").strip().rstrip("/")
    if not cached_url:
        return Runs([], "the cached API key names no server, so it is not sent", "")
    if cached_url != SERVER:
        return Runs([], f"the cached API key is for {cached_url}, not for this server", "")
    account = _account(key)
    try:
        request = urllib.request.Request(
            f"{SERVER}/api/v1/activity/pipeline-runs?limit={limit}&offset={offset}",
            headers={"X-Api-Key": key},
        )
        with _open_with_key(request, timeout=RUNS_TIMEOUT) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as error:
        return Runs([], _error_text(error), account, refused=error.code == 401)
    except Exception as error:  # the page says the server could not be asked
        return Runs([], _error_text(error), account)
    rows = []
    for run in data if isinstance(data, list) else []:
        if not isinstance(run, dict):
            continue
        ts, fraction = _stamp(run.get("started_at") or run.get("created_at"))
        name = run.get("operation_name") or run.get("pipeline_name") or run.get("kind") or "run"
        status = str(run.get("outcome") or run.get("status") or "")
        sessions = run.get("session_ids") if isinstance(run.get("session_ids"), list) else []
        enola_failed = run.get("error_class") == ENOLA_ERROR_CLASS
        # The server's error_message is scrubbed and capped at 512 characters;
        # a server older than that field sends none, and the row keeps the class.
        message = str(run.get("error_message") or "")
        # Runs are told apart by id; a server that sends none, by what they are.
        identity = str(
            run.get("id")
            or f"{ts}.{fraction}|{name}|{run.get('dataset_name')}|{','.join(map(str, sessions))}"
        )
        # The row's order ends with a digest of that identity, not the identity
        # itself: the page's paging cursor is a row's order, and is not masked.
        digest = hashlib.sha256(identity.encode("utf-8", "replace")).hexdigest()[:16]
        detail = {
            key: run.get(key)
            for key in (
                "id",
                "kind",
                "dataset_name",
                "origin",
                "started_at",
                "ended_at",
                "tokens_in",
                "tokens_out",
                "error_class",
                "error_message",
                "session_ids",
            )
            if run.get(key) not in (None, "", [])
        }
        # An improve run in coding mode, or a first-lessons run: the lessons it
        # stored and rejected. The details column counts them; the expanded row
        # lists them.
        lessons = _run_lessons(run.get("lessons"))
        if lessons is not None:
            detail["lessons stored"] = len(lessons["stored"])
            detail["lessons rejected"] = len(lessons["rejected"])
        rows.append(
            {
                "ts": ts,
                "order": (ts, fraction, 3, ("run", digest)),
                "source": "run",
                "_operation": str(name),
                "level": "error" if re.search(r"error|fail", status, re.IGNORECASE) else "info",
                "title": f"{name}: {status}"
                + (f" ({run.get('dataset_name')})" if run.get("dataset_name") else ""),
                "session": str(sessions[0]).replace("claude_", "") if sessions else "",
                # Every session the run is for: an improve can learn from several,
                # and the session filter finds it under each.
                "_sessions": [str(name).replace("claude_", "") for name in sessions if name],
                "detail": detail,
                # The runs it started, set once every fetched run is known, and
                # the first of them that failed ("" when none did).
                "stages": None,
                "stage_failed": "",
                "run_lessons": lessons,
                "enola_failed": enola_failed,
                # Which enola failure it was, from the message; the run's
                # duration comes from its started_at and ended_at.
                "enola_reason": _enola_reason(message) if enola_failed else "",
                # How runs nest: a run started inside another one (an improve's
                # memify runs, a search inside a pipeline) names that run's
                # ``pipeline_run_id`` as its ``parent_operation_id``.
                "_run_id": str(run.get("pipeline_run_id") or ""),
                "_parent": str(run.get("parent_operation_id") or ""),
                "_stage": {
                    "stage": str(name),
                    "status": _stage_status(status),
                    "duration_ms": _duration_ms(run.get("started_at"), run.get("ended_at")),
                    "error": message or str(run.get("error_class") or ""),
                    "ended": bool(run.get("ended_at")),
                },
            }
        )
    return Runs(rows, "", account)


def _stage_status(status: str) -> str:
    """A child run's status as the stage table colours it."""
    if re.search(r"error|fail", status, re.IGNORECASE):
        return "errored"
    if re.search(r"completed|succeeded", status, re.IGNORECASE):
        return "completed"
    return status.lower()


def _duration_ms(started, ended) -> int | None:
    try:
        took = datetime.fromisoformat(str(ended)) - datetime.fromisoformat(str(started))
    except (TypeError, ValueError):
        return None
    return max(0, round(took.total_seconds() * 1000))


class _Index:
    """Every row the logs and the server's runs hold, kept sorted, for paging.

    Rows are ordered by ``(second, fraction, source rank, position)``; the
    position of a log row is ``(inode, offset)`` of its line, so a cursor names
    the same row across refreshes and rotations. A plugin event or a hook run
    keeps only what filtering needs: its detail is read back from the log when
    it is shown.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.plugin = _Log(lambda: HOOK_LOG, self._plugin_line, self._drop_hooks)
        self.server = _Log(lambda: SERVER_LOG, self._server_line, self._drop_server)
        self._clear_hooks()
        self._clear_server()
        self.runs: dict[str, dict] = {}
        # How far down the server's run list (newest first) has been fetched.
        self.runs_reached = 0
        self.runs_more = True
        # What the last request for the newest runs brought: its error, and
        # whether it succeeded. Older runs are asked for only after it did.
        self.runs_error = ""
        self.newest_ok = False
        # Whose runs ``runs`` holds (``Runs.account``; None before the first
        # answer), and how many times runs were dropped because that changed.
        # The page gets the count, never the account: when it changes, the page
        # goes back to the newest rows and forgets its cursors and open rows.
        self.runs_account: str | None = None
        self.runs_generation = 0
        # The server's health, as the last check found it.
        self.health: dict = {"status": "checking"}

    # -- reading -------------------------------------------------------------

    def _clear_hooks(self) -> None:
        self.hook_rows: list[dict] = []
        self.plugin_rows: list[dict] = []
        self.spans: dict = {}
        self.sessions: dict[str, str] = {}
        self.hooks: set[str] = set()
        # The last failed code-graph question of each process, by time.
        self.failed_questions: dict = {}
        # What links an improve run to the plugin event that started it.
        self.improves_fired: list[dict] = []
        self.improve_reasons: dict = {}
        self.plugin.restart()

    def _clear_server(self) -> None:
        self.server_rows: list[dict] = []
        self.burst: dict | None = None
        self.server.restart()

    def _drop_hooks(self, inode: int) -> None:
        def kept(rows):
            return [row for row in rows if row["order"][3][0] != inode]

        self.hook_rows, self.plugin_rows = kept(self.hook_rows), kept(self.plugin_rows)
        self.improves_fired = kept(self.improves_fired)

    def _drop_server(self, inode: int) -> None:
        self.server_rows = [row for row in self.server_rows if row["order"][3][0] != inode]

    def _named(self, pid, at: float) -> set:
        """The sessions a process named, as one set per stretch of activity of its pid."""
        spans = self.spans.setdefault(pid, [])
        for span in reversed(spans):
            if span[0] - PID_GAP <= at <= span[1] + PID_GAP:
                span[0], span[1] = min(span[0], at), max(span[1], at)
                return span[2]
        spans.append([at, at, set()])
        return spans[-1][2]

    def _seen(self, session: str, ts: str) -> None:
        if session and ts > self.sessions.get(session, ""):
            self.sessions[session] = ts

    def _hook_run(self, event: dict, ref) -> None:
        """A ``hook_run`` record: the run's row, standing where the run started.

        The record is written when the run ends, after the events the run
        logged: those events (same pid, between its start and its end) take
        the run's hook now, and are placed after the run inside its second.
        """
        detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
        pid = event.get("pid")
        ended = _stamp(event.get("ts"))[0]
        ts, fraction = _run_start(detail, ended)
        hook = str(detail.get("hook") or "") or "(no event name)"
        self.hooks.add(hook)
        row = _hook_row((ts, fraction, 0, ref[:2]), pid, hook, detail, ref)
        self.hook_rows.append(row)
        floor = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(max(0.0, _seconds(ts) - RUN_LOOKBACK))
        )
        for event_row in reversed(self.plugin_rows):
            if event_row["ts"] < floor:
                break
            if event_row["pid"] == pid and ts <= event_row["ts"] <= ended:
                event_row["hook"] = hook
                # An event stamped in the run's first second, but (by rounding)
                # before its start, still comes after the run.
                order = event_row["order"]
                if order[0] == ts and order[1] < fraction:
                    event_row["order"] = (order[0], fraction, *order[2:])
        if row["session"]:
            # A run names its session; that process's other events take it too.
            self._named(pid, _seconds(ended)).add(row["session"])
            self._seen(row["session"], row["ts"])

    def _plugin_line(self, line: str, ref) -> None:
        event = _json_of(line)
        if event is None:
            return
        if _is_hook_run(event):
            self._hook_run(event, ref)
            return
        detail = event.get("detail")
        pid = event.get("pid")
        ts, fraction = _stamp(event.get("ts"))
        at = _seconds(ts)
        session = _session_of(detail)
        named = self._named(pid, at)
        if session:
            named.add(session)
            self._seen(session, ts)
        name = str(event.get("event") or "")
        names = _event_names(event)
        # The legacy name: what ``event`` holds by default, ``legacy_event`` under
        # COGNEE_LOG_EVENT_SCHEMA=2. The rules below are written against it.
        legacy = names[1] or names[0]
        gate_late = _code_index_late(legacy, detail)
        question_ms = None if gate_late else _enola_question(event, detail)
        if question_ms is not None:
            question_ms = self._question(pid, at, names, detail, question_ms)
        row = {
            "ts": ts,
            # Inside the second its run started in, an event is placed after
            # that run's start (set when the run's record comes).
            "order": (ts, fraction, 1, ref[:2]),
            "source": "enola" if gate_late or question_ms is not None else "plugin",
            "level": _event_level(names, legacy),
            "title": name,
            "pid": pid,
            # The hook of the run that logged it, set when the run's record comes.
            "hook": "",
            "session": session,
            "_routine": legacy in ROUTINE,
            # A hook process logs several lines and names its session in one of them.
            "_named": named,
            "_ref": ref,
        }
        if gate_late:
            # Late by the producer's own account; its duration is the wait.
            row["late"] = True
            if _waited_ms(detail) is not None:
                row["took_ms"] = _waited_ms(detail)
        elif question_ms is not None:
            row["took_ms"] = question_ms
            if _question_late(names, detail, question_ms):
                row["late"] = True
            if _failed_question(names, detail):
                self.failed_questions[pid] = (at, row)
        self.plugin_rows.append(row)
        names = _event_names(event)
        if isinstance(detail, dict) and ("improve_fired" in names or "auto_improve_fired" in names):
            self._improve_event(row, names, detail)

    def _question(self, pid, at: float, names, detail: dict, took_ms):
        """A code-graph question's time, or ``None`` when the event only repeats one.

        A failed question (``file_context_error`` at stage ``code``) is followed
        by the lookup's outcome (``file_context_skipped`` or ``_injected``), which
        carries the same question's time: one question, one row. That outcome
        also carries the time of the whole lookup (``elapsed_ms``): when it took
        the whole budget, the failed question ran out of time and is late.

        Unless the graph lookup ran after it (``lanes`` names ``graph``): the
        hook starts that lookup only when the code question left at least 0.3 s
        of the budget, so the code question did not run out of time, and the
        whole lookup's time is mostly the graph's. The failed question's own
        time then decides alone, as it did when its row was made.
        """
        if _failed_question(names, detail):
            return took_ms
        failed = self.failed_questions.pop(pid, None)
        if failed is not None and 0 <= at - failed[0] <= QUESTION_FOLLOW_SECONDS:
            lanes = detail.get("lanes") if isinstance(detail.get("lanes"), list) else []
            if "graph" not in lanes and _used_budget(detail.get("elapsed_ms")):
                failed[1]["late"] = True
            return None
        return took_ms

    def _improve_event(self, row: dict, names, detail: dict) -> None:
        """Keep what links an improve run to the event that started it."""
        session = str(detail.get("session") or "").replace("claude_", "")
        if "auto_improve_fired" in names:
            self.improve_reasons[(row["pid"], session)] = str(detail.get("reason") or "")
        if "improve_fired" in names and session:
            self.improves_fired.append(
                {
                    "order": row["order"],
                    "ts": row["ts"],
                    "pid": row["pid"],
                    "session": session,
                    "trigger": str(detail.get("trigger") or ""),
                    "ok": detail.get("ok") is not False,
                }
            )

    def _link_improves(self) -> None:
        """Say on each improve run what started it: the plugin's ``improve_fired`` event.

        The server's run and the plugin's event share no id, so they are matched
        by session and time. The plugin logs the event once the server has
        answered, so an event belongs to the latest improve run of its session
        that started at or before it; a run keeps the first event matched to it.
        An automatic improve also logs why it ran (``auto_improve_fired``, same
        process and session). Two improves of one session close together can be
        matched wrongly.

        A fire that did not succeed (``ok: false``) is matched only when that
        latest run failed: a busy server or one that could not be reached ran
        nothing, and a succeeded run before the fire was not started by it.
        """
        improves = [row for row in self.runs.values() if row.get("_operation") == "improve"]
        sessions_of = {}
        for run in improves:
            run["detail"].pop("started_by", None)
            # The run's checked sessions: its detail keeps what the server sent,
            # which may not be a list.
            sessions_of[id(run)] = set(run["_sessions"])
        if not improves:
            return
        for event in sorted(self.improves_fired, key=_order):
            session = event["session"]
            started = [
                run
                for run in improves
                if run["ts"] <= event["ts"] and session in sessions_of[id(run)]
            ]
            if not started:
                continue
            latest = max(started, key=_order)
            if not event["ok"] and latest["level"] != "error":
                continue
            trigger = event["trigger"]
            reason = self.improve_reasons.get((event["pid"], session), "")
            label = f"{trigger} ({reason})" if trigger == "auto" and reason else trigger
            if label:
                latest["detail"].setdefault("started_by", label)

    def _server_line(self, raw: str, ref) -> None:
        """A server log line worth a row, or part of an error's row.

        One failure is often logged several times (each layer that re-raises
        logs it) and then as a traceback whose exception line has no
        timestamp. Error lines that follow each other within ``BURST_SECONDS``
        are one row, with the exception, the frames it was raised from, and the
        request it failed (uvicorn's access line, which ends the burst).

        Each line is masked before its title is cut, so a ``<private>`` span or
        a key that crosses the cut is still recognised.
        """
        plain = ANSI.sub("", raw).rstrip()
        burst = self.burst
        if burst is not None:
            access = ACCESS_LINE.match(plain)
            if access:
                if int(access.group(3)) >= 400:
                    path = access.group(2).split("?", 1)[0]
                    burst["request"] = _mask(f"{access.group(1)} {path} → {access.group(3)}")
                    self._show_burst()
                self.burst = None
                return
        match = LOG_LINE.match(plain)
        if not match:
            if burst is not None:
                self._burst_line(plain)
            return
        ts, fraction = _stamp(match.group(1))
        level = match.group(2).lower()
        raw_text = match.group(3).strip()
        if level in ("error", "critical"):
            at = _seconds(ts)
            if burst is None or at - burst["at"] > BURST_SECONDS:
                self._open_burst(ts, fraction, at, ref)
            if not raw_text.startswith("Traceback"):
                self.burst["messages"].append(_mask(_logger_of(raw_text)[1]))
                self.burst["raw"].append(raw_text)
            self._show_burst()
            return
        self.burst = None
        logger, message = _logger_of(raw_text)
        # The code-graph logger's lines (its errors are rows like any other
        # error, above) are kept for the "code-graph log" filter, whatever words
        # they hold: they quote the repository's paths, which can hold any word.
        code_graph = logger == CODE_GRAPH_LOGGER
        # Other lines are matched without the logger name.
        if not code_graph and not SERVER_KEEP.search(message):
            return
        text = _mask(raw_text)
        session = (re.search(r"claude_([0-9a-f-]{36})", raw_text) or [None, ""])[1]
        self._seen(session, ts)
        self.server_rows.append(
            {
                "ts": ts,
                "order": (ts, fraction, 2, ref[:2]),
                "source": "enola"
                if "Running enola" in text or text.startswith("enola")
                else "server",
                "level": level,
                "title": text[:160],
                "session": session,
                "detail": {"line": text},
                "_code_graph": code_graph,
            }
        )

    def _open_burst(self, ts: str, fraction: str, at: float, ref) -> None:
        row = {"ts": ts, "order": (ts, fraction, 2, ref[:2]), "source": "server", "level": "error"}
        self.server_rows.append(row)
        self.burst = {
            "row": row,
            "at": at,
            "messages": [],
            "raw": [],
            "frames": [],
            "exception": "",
            "request": "",
        }

    def _burst_line(self, plain: str) -> None:
        """An unstamped line inside an error burst: a traceback frame or its exception."""
        frame = TRACE_FRAME.match(plain)
        if frame:
            path = frame.group(1)
            path = path.split("site-packages/", 1)[-1] if "site-packages/" in path else path
            self.burst["frames"].append(_mask(f"{path}:{frame.group(2)} in {frame.group(3)}"))
            del self.burst["frames"][:-TRACE_FRAMES]
        elif TRACE_EXCEPTION.match(plain):
            self.burst["exception"] = _mask(plain.strip())
            self.burst["raw"].append(plain.strip())
        else:
            return
        self._show_burst()

    def _show_burst(self) -> None:
        """Write what the burst gathered (each part already masked) into its row."""
        burst, row = self.burst, self.burst["row"]
        exception = burst["exception"]
        if exception:
            # The exception's class without its module: ``NoDataError: ...``.
            name, _, message = exception.partition(": ")
            short = name.rsplit(".", 1)[-1]
            # cognee's exceptions repeat their class name in their message.
            message = message.removeprefix(f"{short}: ")
            head = f"{short}: {message}" if message else short
        else:
            head = burst["messages"][0] if burst["messages"] else "Traceback"
        if burst["request"]:
            head += f" · {burst['request']}"
        detail = {}
        if burst["request"]:
            detail["request"] = burst["request"]
        if exception:
            detail["exception"] = exception
        if burst["frames"]:
            detail["raised at"] = burst["frames"][-1]
        if len(burst["messages"]) == 1 and not (exception or burst["frames"] or burst["request"]):
            detail["line"] = burst["messages"][0]
        elif burst["messages"]:
            detail["messages"] = list(burst["messages"])
        if burst["frames"]:
            detail["traceback"] = list(burst["frames"])
        raw = " ".join(burst["raw"])
        session = (re.search(r"claude_([0-9a-f-]{36})", raw) or [None, ""])[1]
        self._seen(session, row["ts"])
        row.update(
            {
                "source": "enola" if "enola" in raw.lower() else "server",
                "title": head[:240],
                "session": session,
                "detail": detail,
            }
        )

    def refresh(self) -> None:
        """Read what the logs gained. The server's runs come from ``poll_server()``."""
        if not self.plugin.consistent():
            self._clear_hooks()
        self.plugin.poll()
        if not self.server.consistent():
            self._clear_server()
        self.server.poll()
        for rows in (self.hook_rows, self.plugin_rows, self.server_rows):
            rows.sort(key=_order)
        # The runs may have come before the improve_fired events that started them.
        self._link_improves()

    def store_newest(self, fetched: Runs, health: dict) -> None:
        """Keep what one round of asking the server brought: its newest runs (or
        the error that kept them away) and its health.

        The runs kept so far go when they are no longer the current key's: the
        key or the server changed, the key is gone, or the server answered 401.
        A timeout or a refused connection keeps them, so a short outage does not
        empty the page.
        """
        self._runs_for("" if fetched.refused else fetched.account)
        self.health, self.runs_error = health, fetched.error
        self.newest_ok = not fetched.error
        self._add_runs(fetched.rows)
        self.runs_reached = max(self.runs_reached, len(fetched.rows))
        if not fetched.error and len(fetched.rows) < RUNS_NEWEST:
            self.runs_more = False

    def _runs_for(self, account: str) -> None:
        """Drop the runs, and how far down the server's list they reached, when
        they were fetched for another account."""
        if account == self.runs_account:
            return
        if self.runs_account is not None:
            self.runs_generation += 1
        self.runs_account = account
        self.runs, self.runs_reached, self.runs_more = {}, 0, True

    def _add_runs(self, rows: list[dict]) -> None:
        for row in rows:
            self.runs[row["order"][3][1]] = row
        self._nest_runs()
        self._link_improves()

    def session_choices(self) -> list[list[str]]:
        """The picker: the 40 sessions seen last (in the logs, and in the runs of
        the current key; a dropped run takes its sessions with it), each as
        ``[opaque value, masked label, last seen]``. Two sessions whose labels
        coincide once masked get a short suffix from their values."""
        seen = dict(self.sessions)
        for run in self.runs.values():
            for session in run["_sessions"]:
                if run["ts"] > seen.get(session, ""):
                    seen[session] = run["ts"]
        recent = sorted(seen.items(), key=lambda item: item[1], reverse=True)[:40]
        labels = [_session_label(session, _mask(session)) for session, _ts in recent]
        repeated = Counter(labels)
        choices = []
        for (session, ts), label in zip(recent, labels):
            value = _session_token(session)
            if repeated[label] > 1:
                label = f"{label} #{value[-4:]}"
            choices.append([value, label, _mask(ts)])
        return choices

    def _nest_runs(self) -> None:
        """Show each run started inside another one as a stage of the outermost
        fetched run it belongs to (an improve lists its memify runs), not as a
        row of its own. A run whose parent was not fetched stays a row.

        A pipeline run writes several rows (initiated, started, ended) under one
        ``pipeline_run_id``: its stage is the row that ended, else the latest.
        """
        by_run_id: dict[str, list[dict]] = {}
        for row in self.runs.values():
            row["stages"], row["stage_failed"], row["_nested"] = None, "", False
            if row["_run_id"]:
                by_run_id.setdefault(row["_run_id"], []).append(row)

        def outermost(row: dict) -> str:
            run_id, seen = row["_parent"], set()
            while run_id in by_run_id and run_id not in seen:
                seen.add(run_id)
                parent = by_run_id[run_id][0]["_parent"]
                if parent not in by_run_id:
                    return run_id
                run_id = parent
            return run_id if run_id in by_run_id else ""

        stages: dict[str, dict[str, dict]] = {}
        for row in sorted(self.runs.values(), key=_order):
            top = outermost(row) if row["_parent"] else ""
            if not top or top == row["_run_id"]:
                continue
            row["_nested"] = True
            key = row["_run_id"] or row["order"][3][1]
            kept = stages.setdefault(top, {}).get(key)
            if kept is None or row["_stage"]["ended"] or not kept["_stage"]["ended"]:
                stages[top][key] = row
        for top, children in stages.items():
            listed = [child["_stage"] for child in sorted(children.values(), key=_order)]
            failed = next((stage["stage"] for stage in listed if stage["status"] == "errored"), "")
            for parent in by_run_id[top]:
                parent["stages"] = [
                    {key: value for key, value in stage.items() if key != "ended"}
                    for stage in listed
                ]
                # "Errors only" keeps a run whose stage failed, at its own level.
                parent["stage_failed"] = failed

    def _older_runs(self) -> bool:
        """Fetch the next page of older runs; False when there are none (or no server).

        Nothing is asked while the last request for the newest runs failed: a
        server that did not answer that one would hold this request as long.
        """
        if not self.runs_more or not self.newest_ok:
            return False
        # Runs added at the top since shift the list down: overlap a little.
        offset = max(0, self.runs_reached - min(10, RUNS_PAGE // 2))
        fetched = server_runs(offset, RUNS_PAGE)
        # Fetched with another key than the runs kept: the next round of
        # poll_server() drops those, and these are not added to them.
        if fetched.error or fetched.account != self.runs_account:
            return False
        rows = fetched.rows
        before = len(self.runs)
        self._add_runs(rows)
        self.runs_reached = offset + len(rows)
        if len(rows) < RUNS_PAGE or len(self.runs) == before:
            self.runs_more = False
        return True

    # -- showing -------------------------------------------------------------

    def _session(self, row: dict) -> str:
        if "_named" in row:
            return row["session"] or _one_session(row["_named"])
        return row["session"]

    def shown(self, row: dict, raw: str | None = None) -> dict:
        """A row as the page gets it: its detail read back, masked.

        Its session also comes as ``session_key``, the value that chooses it in
        the session filter, and ``session_label``, how the page names it. Both
        are made here, not read from a log, and are added after masking, which
        must not change them.
        """
        out = {key: value for key, value in row.items() if key != "order" and key[0] != "_"}
        session = self._session(row)
        if "_ref" in row:
            event = _json_of(self.plugin.line(row["_ref"]) if raw is None else raw) or {}
            detail = event.get("detail")
            out["session"] = session
            if row["source"] == "hook":
                out["detail"] = detail if isinstance(detail, dict) else {}
            else:
                out["detail"] = detail
                out["lessons"] = _lessons_of(detail)
                review = _review_of(_event_names(event), detail)
                if review is not None:
                    # One row per reviewer run: its problems first, and how long it ran.
                    out["review"] = review
                    took = detail.get("took_s")
                    if isinstance(took, (int, float)) and not isinstance(took, bool):
                        out["took_ms"] = round(took * 1000)
        out = _mask(out)
        if session:
            out["session_key"] = _session_token(session)
            out["session_label"] = _session_label(session, out["session"])
        return out

    def _plain(self, row: dict, f: dict) -> bool:
        """The filters that need no text: source, session, hook, errors, enola
        failures, late answers, routine, code-graph log."""
        if row["source"] not in f["sources"]:
            return False
        if f["hook"] and row.get("hook") != f["hook"]:
            return False
        if f["errors"] and row["level"] != "error" and not row.get("stage_failed"):
            return False
        if f["enola_failed"] and not row.get("enola_failed"):
            return False
        if f["late"] and not row.get("late"):
            return False
        if f["quiet"] and row.get("_routine") and row["level"] != "error":
            return False
        if row.get("_code_graph") and not f["code_graph"]:
            return False
        if not f["session"]:
            return True
        sessions = row["_sessions"] if "_sessions" in row else [self._session(row)]
        return any(_session_token(session) == f["session"] for session in sessions if session)

    def _text(self, row: dict, q: str) -> dict | None:
        """The row as shown, if it contains ``q`` once masked; else None."""
        raw = None
        if "_ref" in row:
            raw = self.plugin.line(row["_ref"])
            # Masking only replaces text with a marker: a query that cannot
            # overlap a marker, and is not in the line, is not in the masked row.
            if _raw_says(q) and q not in raw.lower() and q not in row["title"].lower():
                return None
        shown = self.shown(row, raw)
        detail = json.dumps(shown.get("detail") or {}, separators=(",", ":"), ensure_ascii=False)
        return shown if q in f"{shown.get('title', '')} {detail}".lower() else None

    def _walk(self, before, f: dict, limit: int):
        """Up to ``limit`` matching rows older than the cursor (all: none), newest first.

        Returns (shown rows, order of the last row looked at, whether the end
        was reached, whether the text filter's budget ran out first).
        """
        lists = [
            self.hook_rows,
            self.plugin_rows,
            self.server_rows,
            sorted((run for run in self.runs.values() if not run["_nested"]), key=_order),
        ]

        def older(rows):
            end = len(rows) if before is None else _first_not_older(rows, before)
            for i in range(end - 1, -1, -1):
                yield rows[i]

        merged = heapq.merge(*map(older, lists), key=_order, reverse=True)
        out, last, checks = [], None, 0
        for row in merged:
            if not self._plain(row, f):
                last = row["order"]
                continue
            if f["q"]:
                if checks >= TEXT_CHECKS:
                    return out, last, False, True
                checks += 1
                shown = self._text(row, f["q"])
            else:
                shown = self.shown(row)
            last = row["order"]
            if shown is not None:
                out.append(shown)
                if len(out) >= limit:
                    return out, last, False, False
        return out, last, True, False

    def page(self, before=None, f: dict | None = None, limit: int | None = None):
        """The page older than ``before`` (none: the newest rows), and the
        cursor of the page after it (``None`` when the oldest rows were reached)."""
        f = f or filters({})
        limit = limit or PAGE_ROWS
        for _ in range(RUN_FETCHES + 1):
            rows, last, end, partial = self._walk(before, f, limit)
            # Rows reach further back than the runs fetched so far: fetch older ones.
            oldest_run = min((run["order"] for run in self.runs.values()), default=None)
            reach = last if not end else None
            if not self.runs_more or (
                oldest_run is not None and reach is not None and oldest_run <= reach
            ):
                break
            if not self._older_runs():
                break
        return rows, {"live": before is None, "older": None if end else last, "partial": partial}


_INDEX = _Index()


def filters(query: dict) -> dict:
    """The page's filters from a request's query: ``src`` (sources shown,
    comma-separated), ``session`` (a session's opaque value: the picker's value,
    a row's ``session_key``), ``hook``, ``errors``, ``enola`` (enola failures
    only), ``late`` (code-graph questions that missed the time limit only),
    ``quiet``, ``cg`` (the code-graph logger's lines other than errors, which
    are left out unless asked for), ``q``."""

    def one(name: str) -> str:
        return str((query.get(name) or [""])[0]).strip()

    sources = one("src")
    return {
        "sources": set(sources.split(",")) & set(SOURCES) if "src" in query else set(SOURCES),
        "session": one("session"),
        "hook": one("hook"),
        "errors": one("errors") == "1",
        "enola_failed": one("enola") == "1",
        "late": one("late") == "1",
        "quiet": one("quiet") == "1",
        "code_graph": one("cg") == "1",
        "q": one("q").lower(),
    }


def _cursor(text: str):
    """A cursor the page sent back: a row's order, as JSON."""

    def frozen(value):
        return tuple(frozen(item) for item in value) if isinstance(value, list) else value

    value = json.loads(text)
    if not isinstance(value, list) or not value or not isinstance(value[0], str):
        raise ValueError("not a cursor")
    return frozen(value)


def server_health() -> dict:
    try:
        with urllib.request.urlopen(f"{SERVER}/health", timeout=HEALTH_TIMEOUT) as response:
            return json.loads(response.read())
    except Exception as error:
        return {"status": "unreachable", "error": f"{type(error).__name__}"}


def _read_object(path: Path) -> tuple[dict | None, float]:
    """A JSON object file and its modification time; ``None`` when it is not one."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        mtime = path.stat().st_mtime
    except (OSError, ValueError):
        return None, 0.0
    return (value, mtime) if isinstance(value, dict) else (None, 0.0)


def _epoch(value, fallback: float) -> float:
    try:
        return float(value) if value else fallback
    except (TypeError, ValueError):
        return fallback


def capture_backlog() -> dict | None:
    """The plugin's capture backlog: entries still waiting to be sent, and the
    age of the oldest. ``None`` when it cannot be read.

    Counted as the plugin's ``warmup_backlog`` counts it: the ``pending_entries``
    of every session in the bridge files, and one per spool file. Read-only. A
    file that is not a JSON object is skipped, and so is a ``pending_entries``
    that is not a list. An entry without a usable time takes its file's
    modification time.
    """
    try:
        bridges = sorted(BRIDGE_DIR.glob("*.json")) if BRIDGE_DIR.is_dir() else []
        spooled = sorted(SPOOL_DIR.glob("*.json")) if SPOOL_DIR.is_dir() else []
    except OSError:
        return None
    now, pending, stamps = time.time(), 0, []
    for path in bridges:
        cache, mtime = _read_object(path)
        for state in (cache or {}).values():
            entries = state.get("pending_entries") if isinstance(state, dict) else None
            if not isinstance(entries, list):
                continue
            for entry in entries:
                pending += 1
                stamp = entry.get(BUFFERED_AT_KEY) if isinstance(entry, dict) else None
                stamps.append(_epoch(stamp, mtime))
    for path in spooled:
        item, mtime = _read_object(path)
        if item is None:
            continue
        pending += 1
        stamps.append(_epoch(item.get("created_at"), mtime))
    oldest = max((max(0.0, now - stamp) for stamp in stamps), default=None)
    return {"pending": pending, "oldest_age_seconds": oldest}


def poll_server() -> None:
    """Ask the server for its health and its newest runs, and keep the answers.

    The requests are sent without the index lock: the lock is held only to keep
    what they brought.
    """
    health = server_health()
    fetched = server_runs(0, RUNS_NEWEST)
    with _INDEX.lock:
        _INDEX.store_newest(fetched, health)


class _Poller:
    """Runs ``poll_server()`` in a thread of its own while pages ask for data.

    A page answers from what the last round brought, so a server that accepts
    connections and does not answer (busy with a long cognify or enola run)
    does not hold up the rows that come from local logs. Each page request
    wakes the thread; it asks the server at most once every ``POLL_GAP``
    seconds, and not at all while no page is open. What a round brings shows
    on the next refresh.

    Without the thread (a test, or a script that imports this module) a page
    request asks the server itself before it answers.
    """

    def __init__(self):
        self.thread: threading.Thread | None = None
        self.wanted = threading.Event()
        self.stopped = threading.Event()

    def start(self) -> None:
        self.stopped.clear()
        self.thread = threading.Thread(target=self._loop, name="inspector-poller", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        self.wanted.set()
        if self.thread is not None:
            self.thread.join(timeout=RUNS_TIMEOUT + HEALTH_TIMEOUT)
        self.thread = None

    def ask(self) -> None:
        """A page wants the server's data: wake the thread, or ask now without one."""
        if self.thread is None:
            poll_server()
        else:
            self.wanted.set()

    def _loop(self) -> None:
        while not self.stopped.is_set():
            self.wanted.wait()
            if self.stopped.is_set():
                return
            self.wanted.clear()
            try:
                poll_server()
            except Exception:
                # A failure of the server's requests is kept as runs_error; this
                # is one of the inspector's own. The next round tries again.
                traceback.print_exc()
            self.stopped.wait(POLL_GAP)


_POLLER = _Poller()


def _header() -> dict:
    """The page header: the server, its health, the error that kept its runs
    away (if any) and the capture backlog. ``runs_generation`` counts the times
    the runs were dropped for another key or server (it carries nothing of the
    key): when it changes, the page goes back to the newest rows. ``start_id``
    is new on each start of the inspector (it carries nothing of the key that
    makes session values): when it changes, the page drops its chosen session."""
    header = _mask(
        {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
            "server": SERVER,
            "health": _INDEX.health,
            "runs_error": _INDEX.runs_error,
            "backlog": capture_backlog(),
        }
    )
    header["runs_generation"] = _INDEX.runs_generation
    header["start_id"] = _START_ID
    return header


def status() -> dict:
    """The page header, for a page that keeps its rows (off the live page)."""
    _POLLER.ask()
    return _header()


def events(before=None, query: dict | None = None) -> dict:
    """One page of rows, newest first, with the header and the cursor of the next.

    No cursor: the newest rows (the live page). ``before``: the rows just older
    than a row's order (the ``older`` cursor of the page above).
    """
    f = filters(query or {})
    _POLLER.ask()
    with _INDEX.lock:
        _INDEX.refresh()
        rows, cursors = _INDEX.page(before, f)
        sessions = _INDEX.session_choices()
        hooks = sorted(_INDEX.hooks)
    payload = _header()
    payload.update(
        {
            "events": rows,
            "page": cursors,
            # Masked already, with their opaque values added after masking.
            "sessions": sessions,
            "hooks": _mask(hooks),
        }
    )
    return payload


def snapshot() -> dict:
    """The live page, unfiltered."""
    return events()


def hook_events() -> list[dict]:
    """The plugin's events as the page shows them, oldest first, without the
    runner's ``hook_run`` records (those are the hook rows)."""
    with _INDEX.lock:
        _INDEX.refresh()
        return [_INDEX.shown(row) for row in _INDEX.plugin_rows]


def server_log() -> list[dict]:
    """The server log's rows as the page shows them, oldest first."""
    with _INDEX.lock:
        _INDEX.refresh()
        return [_INDEX.shown(row) for row in _INDEX.server_rows]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _send(self, body: bytes, kind: str, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _local_request(self) -> bool:
        """Whether the request was addressed to this machine, by a page of its own.

        A web page that points its own hostname at 127.0.0.1 (DNS rebinding)
        would otherwise read the timeline as a same-origin request: the browser
        still sends that hostname as ``Host``. A request whose ``Origin`` names
        another site is refused too.
        """
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        if str(self.headers.get("Host") or "").strip().lower() not in allowed:
            return False
        origin = self.headers.get("Origin")
        return origin is None or urllib.parse.urlsplit(origin).netloc.lower() in allowed

    def do_GET(self) -> None:
        if not self._local_request():
            self.send_error(403, "Only http://127.0.0.1 and http://localhost may read this")
            return
        try:
            answer = self._answer()
        except Exception as error:
            # An answer the page can show (the status and what failed, masked),
            # not a dropped connection, which it could only call unreachable.
            traceback.print_exc()
            answer = (json.dumps({"error": _error_text(error)}).encode(), "application/json", 500)
        if answer is None:
            self.send_error(404)
        else:
            self._send(*answer)

    def _answer(self) -> tuple[bytes, str, int] | None:
        """The body, type and status for a request; None when nothing is there."""
        url = urllib.parse.urlsplit(self.path)
        # Blank values are kept: ``src=`` (every source chip cleared) selects no
        # source, while a missing ``src`` selects them all.
        query = urllib.parse.parse_qs(url.query, keep_blank_values=True)
        if url.path == "/api/events":
            try:
                cursor = (query.get("before") or [""])[0]
                before = _cursor(cursor) if cursor else None
            except (ValueError, TypeError) as error:
                return (
                    json.dumps({"error": f"bad cursor: {error}"}).encode(),
                    "application/json",
                    400,
                )
            return json.dumps(events(before, query)).encode(), "application/json", 200
        if url.path == "/api/status":
            return json.dumps(status()).encode(), "application/json", 200
        if url.path in ("/", "/index.html"):
            return PAGE.read_bytes(), "text/html; charset=utf-8", 200
        return None


if __name__ == "__main__":
    check_redact_patterns()
    _POLLER.start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Cognee inspector: http://127.0.0.1:{PORT}  (server {SERVER})", file=sys.stderr)
    server.serve_forever()
