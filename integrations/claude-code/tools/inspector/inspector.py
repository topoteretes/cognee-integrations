#!/usr/bin/env python3
"""Cognee inspector: one live timeline of what the plugin and the server did.

A development tool, not part of the plugin's hooks. Read-only: it tails the
Claude Code plugin's hook event log and the Cognee server's log, and asks the
server for its pipeline/operation runs (improve stages included). It changes
nothing, sends requests only to the Cognee server the plugin already uses, and
binds to 127.0.0.1.

    python3 inspector.py            # http://127.0.0.1:8030

Settings (environment):
    INSPECTOR_PORT         port to listen on (default 8030)
    INSPECTOR_SERVER_URL   Cognee server (default: the plugin's cached base URL,
                           else http://localhost:8011)
    INSPECTOR_SERVER_LOG   server log to tail (default: the console log of the
                           server the plugin starts)
    INSPECTOR_HOOK_LOG     hook event log (default: the plugin's hook.log)

An event that names lessons by id (the lists a session start and a prompt are
given) is shown with their text, read from the plugin's lesson cache.

Everything the page receives goes through the plugin's own sanitizer
(``_capture_policy.sanitize``): ``<private>`` spans are removed and secrets
(API keys, tokens, auth headers, connection URLs, ...) are masked, in free
text as well as under secret-named keys. The page always masks: the plugin's
``COGNEE_CAPTURE_REDACT`` switch does not turn it off here. An invalid
``COGNEE_CAPTURE_REDACT_PATTERNS`` stops the inspector at start.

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
import json
import os
import re
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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
# exactly as the plugin does. ``_capture_policy`` has no import-time effects.
PLUGIN_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
# First on the path: the other hosts' plugins have modules of the same names.
if str(PLUGIN_SCRIPTS) in sys.path:
    sys.path.remove(str(PLUGIN_SCRIPTS))
sys.path.insert(0, str(PLUGIN_SCRIPTS))

from _capture_policy import _list_env, sanitize  # noqa: E402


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

TAIL_BYTES = 600_000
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


def _tail(path: Path) -> list[str]:
    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            handle.seek(max(0, size - TAIL_BYTES))
            data = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    lines = data.splitlines()
    return lines[1:] if size > TAIL_BYTES else lines


def _mask(value):
    """The plugin's sanitizer, always on: ``<private>`` spans removed, secrets masked.

    The plugin lets ``COGNEE_CAPTURE_REDACT`` turn its secret patterns off. The
    page never shows a secret, so the switch is dropped from this process (the
    plugin's own processes are not touched).
    """
    os.environ.pop("COGNEE_CAPTURE_REDACT", None)
    return sanitize(value)


def check_redact_patterns() -> None:
    """Exit with a message when ``COGNEE_CAPTURE_REDACT_PATTERNS`` cannot be used.

    The sanitizer compiles the patterns on every call, so a bad one would fail
    every request and the page would only say the inspector is not reachable.
    The inspector never falls back to unmasked output.
    """
    name = "COGNEE_CAPTURE_REDACT_PATTERNS"
    try:
        patterns = _list_env(name, separator="\n")
    except ValueError as error:
        raise SystemExit(f"{name} cannot be read: {error}") from None
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as error:
            raise SystemExit(f"{name} has an invalid pattern {pattern!r}: {error}") from None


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

    The plugin's log has whole seconds; the server's log and its runs may
    carry a fraction, which orders rows inside one second.
    """
    text = str(value or "")
    match = re.match(r"\.(\d+)", text[19:])
    return text[:19], match.group(1) if match else ""


def _one_session(named) -> str:
    """The session a process's unnamed events belong to: the only one it named.

    A hook process runs for one session. A process that serves several (the
    cloud worker) logs for all of them, so its unnamed events get none.
    """
    return next(iter(named)) if named and len(named) == 1 else ""


# The record the hook runner writes for each run (hook_runner._log_run), under
# its legacy and its canonical event name.
HOOK_RUN_EVENTS = ("hook_run", "runner.hook_run")


def _is_hook_run(event: dict) -> bool:
    return event.get("event") in HOOK_RUN_EVENTS or event.get("legacy_event") in HOOK_RUN_EVENTS


def _json_lines(path: Path) -> list[tuple[int, dict]]:
    """The JSON objects in a log's tail, each with its line's position."""
    events = []
    for position, line in enumerate(_tail(path)):
        start = line.find("{")
        if start < 0:
            continue
        try:
            event = json.loads(line[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append((position, event))
    return events


def _run_start(ended: str, duration_ms) -> tuple[str, str]:
    """When a run started, as (second, fraction): its record's time less its duration.

    The record is written when the run ends, in whole seconds, so the start can
    be up to a second early; it is never later than the run's first event.
    """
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


def hook_runs() -> tuple[list[dict], dict]:
    """The hook runner's ``hook_run`` records: one row per finished run.

    A run is shown at the time it started, so the events it logged come after
    it. Also returns ``{pid: [(started second, hook, fraction, ended second), ...]}``
    so the events a hook process logged can be shown under the hook that ran it.
    """
    rows, hook_by_pid = [], {}
    for position, event in _json_lines(HOOK_LOG):
        if not _is_hook_run(event):
            continue
        detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
        pid = event.get("pid")
        ended = _stamp(event.get("ts"))[0]
        ts, fraction = _run_start(ended, detail.get("duration_ms"))
        hook = str(detail.get("hook") or "") or "(no event name)"
        hook_by_pid.setdefault(pid, []).append((ts, hook, fraction, ended))
        rows.append(_hook_row((ts, fraction, 0, position), pid, hook, detail))
    return rows, hook_by_pid


# The capture counts in the line a prompt's hook shows (the plugin's
# ``saves_segment`` and ``buffered_saves_segments``). The last two parts are
# left out by the plugin when nothing was held back and nothing awaits replay.
CAPTURES_SAVED = re.compile(r"saved last turn (\d+) prompt / (\d+) trace / (\d+) answer")
CAPTURES_HELD = re.compile(r"buffered last turn (\d+) trace / (\d+) answer")
CAPTURES_BACKLOG = re.compile(r"(\d+) awaiting replay")


def _captures(detail: dict) -> dict | None:
    """The turn's capture counts, read from the line the hook showed: how many
    captures were saved, how many were held back, and the backlog. ``None`` when
    the line does not carry them (another hook, or a reworded line)."""
    text = detail.get("shown") or detail.get("added_for_claude")
    saved = CAPTURES_SAVED.search(text) if isinstance(text, str) else None
    if not saved:
        return None
    held = CAPTURES_HELD.search(text)
    backlog = CAPTURES_BACKLOG.search(text)
    return {
        "saved": sum(map(int, saved.groups())),
        "held_back": sum(map(int, held.groups())) if held else 0,
        "backlog": int(backlog.group(1)) if backlog else 0,
    }


def _hook_row(order, pid, hook, detail) -> dict:
    tool = f" [{detail['tool']}]" if detail.get("tool") else ""
    args = detail.get("args") if isinstance(detail.get("args"), list) else []
    script = " ".join([str(detail.get("script") or ""), *map(str, args)])
    state = ", ".join(filter(None, [f"{detail.get('duration_ms')} ms", _run_outcome(detail)]))
    return {
        "ts": order[0],
        "order": order,
        "source": "hook",
        "level": "error" if detail.get("outcome") == "crash" else "info",
        "title": f"{hook}{tool}: {script} ({state})",
        "pid": pid,
        "hook": hook,
        "session": str(detail.get("session") or "").replace("claude_", ""),
        "detail": detail,
        "captures": _captures(detail),
    }


def _run_of(hook_by_pid: dict, pid, ts: str) -> tuple[str, str, str]:
    """The run (same pid, started not after ``ts`` and ended not before it) that
    logged an event, as (started second, hook, fraction); empty strings when
    there is none."""
    run = ("", "", "")
    for started, hook, fraction, ended in hook_by_pid.get(pid, []):
        if started <= ts <= ended:
            run = (started, hook, fraction)
    return run


def _lesson(data_id: str) -> dict:
    """One lesson an event names by id, read from the plugin's lesson cache.

    A cached lesson is the stored document: ``Lesson-Type:`` / ``State-Key:``
    header lines, a ``# Session learning`` title, then the statement.
    """
    safe = re.sub(r"[^A-Za-z0-9-]", "", str(data_id))
    try:
        raw = (LESSON_CACHE / f"{safe}.txt").read_text(encoding="utf-8")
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


def _event_names(event: dict) -> tuple[str, ...]:
    """An event's names: the one it was logged under, and its legacy one if any."""
    return tuple(str(event.get(key) or "") for key in ("event", "legacy_event"))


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
    elif "file_context_error" in names and detail.get("stage") == "code":
        took = detail.get("elapsed_ms")
    return took if isinstance(took, (int, float)) and not isinstance(took, bool) else None


def hook_events(hook_by_pid: dict | None = None, run_sessions: dict | None = None) -> list[dict]:
    """The plugin's events, without the runner's ``hook_run`` records (those are
    the hook rows). ``run_sessions`` is ``{pid: {session, ...}}`` from those
    records: a run names its session too."""
    rows, sessions_by_pid = [], {}
    for pid, named in (run_sessions or {}).items():
        sessions_by_pid.setdefault(pid, set()).update(named)
    for position, event in _json_lines(HOOK_LOG):
        if _is_hook_run(event):
            continue
        detail = event.get("detail")
        pid = event.get("pid")
        session = _session_of(detail)
        if session:
            sessions_by_pid.setdefault(pid, set()).add(session)
        name = str(event.get("event") or "")
        ts = _stamp(event.get("ts"))[0]
        started, hook, fraction = _run_of(hook_by_pid or {}, pid, ts)
        # State lookups that miss are frequent and harmless: not errors on the page.
        noisy = name.startswith("runtime_state_")
        level = "error" if not noisy and re.search(r"fail|error|blocked|denied", name) else "info"
        question_ms = _enola_question(event, detail)
        row = {
            "ts": ts,
            # The log has whole seconds: inside the second its run started in,
            # an event is placed after that run's start.
            "order": (ts, fraction if started == ts else "", 1, position),
            "source": "plugin" if question_ms is None else "enola",
            "level": level,
            "title": name,
            "names": _event_names(event),
            "pid": pid,
            "hook": hook,
            "session": session,
            "detail": detail,
            "lessons": _lessons_of(detail),
        }
        if question_ms is not None:
            row["took_ms"] = question_ms
        rows.append(row)
    # A hook process logs several lines and names its session in one of them.
    for row in rows:
        row["session"] = row["session"] or _one_session(sessions_by_pid.get(row["pid"]))
    return rows


def server_log() -> list[dict]:
    """The server log lines worth a row.

    Each line is masked before its title is cut, so a ``<private>`` span or a
    key that crosses the cut is still recognised.
    """
    rows = []
    for position, raw in enumerate(_tail(SERVER_LOG)):
        match = LOG_LINE.match(ANSI.sub("", raw))
        if not match:
            continue
        raw_text = match.group(3).strip()
        if not SERVER_KEEP.search(raw_text):
            continue
        ts, fraction = _stamp(match.group(1))
        level = match.group(2).lower()
        text = _mask(raw_text)
        rows.append(
            {
                "ts": ts,
                "order": (ts, fraction, 2, position),
                "source": "enola"
                if "Running enola" in text or text.startswith("enola")
                else "server",
                "level": "error" if level in ("error", "critical") else level,
                "title": text[:160],
                "session": (re.search(r"claude_([0-9a-f-]{36})", raw_text) or [None, ""])[1],
                "detail": {"line": text},
            }
        )
    return rows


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


def server_runs() -> tuple[list[dict], str]:
    try:
        cache = json.loads(KEY_FILE.read_text())
        key = cache["api_key"]
    except Exception as error:
        return [], _error_text(error)
    # The plugin caches the key with the server it is for: it is sent nowhere else.
    cached_url = str(cache.get("base_url") or "").strip().rstrip("/")
    if cached_url and cached_url != SERVER:
        return [], f"the cached API key is for {cached_url}, not for this server"
    try:
        request = urllib.request.Request(
            f"{SERVER}/api/v1/activity/pipeline-runs?limit=60", headers={"X-Api-Key": key}
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.loads(response.read())
    except Exception as error:  # the page says the server could not be asked
        return [], _error_text(error)
    rows = []
    for position, run in enumerate(data if isinstance(data, list) else []):
        if not isinstance(run, dict):
            continue
        ts, fraction = _stamp(run.get("started_at") or run.get("created_at"))
        name = run.get("operation_name") or run.get("pipeline_name") or run.get("kind") or "run"
        status = str(run.get("outcome") or run.get("status") or "")
        sessions = run.get("session_ids") or []
        stages = run.get("stages")
        enola_failed = run.get("error_class") == ENOLA_ERROR_CLASS
        # The server's error_message is scrubbed and capped at 512 characters;
        # a server older than that field sends none, and the row keeps the class.
        message = str(run.get("error_message") or "")
        rows.append(
            {
                "ts": ts,
                "order": (ts, fraction, 3, position),
                "source": "run",
                "operation": str(name),
                "level": "error" if re.search(r"error|fail", status, re.IGNORECASE) else "info",
                "title": f"{name}: {status}"
                + (f" ({run.get('dataset_name')})" if run.get("dataset_name") else ""),
                "session": str(sessions[0]).replace("claude_", "") if sessions else "",
                "detail": {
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
                },
                "stages": stages if isinstance(stages, list) else None,
                "enola_failed": enola_failed,
                # Which enola failure it was, from the message; the run's
                # duration comes from its started_at and ended_at.
                "enola_reason": _enola_reason(message) if enola_failed else "",
            }
        )
    return rows, ""


def link_improves(runs: list[dict], events: list[dict]) -> None:
    """Say on each improve run what started it: the plugin's ``improve_fired`` event.

    The server's run and the plugin's event share no id, so they are matched by
    session and time. The plugin logs the event once the server has answered, so
    an event belongs to the latest improve run of its session that started at or
    before it; a run keeps the first event matched to it. An automatic improve
    also logs why it ran (``auto_improve_fired``, same process and session).
    Two improves of one session close together can be matched wrongly.
    """
    improves = [row for row in runs if row.get("operation") == "improve"]
    if not improves:
        return

    def session_of(row) -> str:
        detail = row["detail"] if isinstance(row["detail"], dict) else {}
        return str(detail.get("session") or "").replace("claude_", "")

    reasons = {
        (row["pid"], session_of(row)): str(row["detail"].get("reason") or "")
        for row in events
        if "auto_improve_fired" in row.get("names", ()) and isinstance(row["detail"], dict)
    }
    for event in sorted(events, key=lambda row: row["order"]):
        session = session_of(event)
        if "improve_fired" not in event.get("names", ()) or not session:
            continue
        started = [
            run
            for run in improves
            if run["ts"] <= event["ts"]
            and session
            in {str(name).replace("claude_", "") for name in run["detail"].get("session_ids", [])}
        ]
        if not started:
            continue
        trigger = str(event["detail"].get("trigger") or "")
        reason = reasons.get((event["pid"], session), "")
        label = f"{trigger} ({reason})" if trigger == "auto" and reason else trigger
        if label:
            max(started, key=lambda run: run["order"])["detail"].setdefault("started_by", label)


def server_health() -> dict:
    try:
        with urllib.request.urlopen(f"{SERVER}/health", timeout=3) as response:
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


def _seconds(value, fallback: float) -> float:
    try:
        return float(value) if value else fallback
    except (TypeError, ValueError):
        return fallback


def capture_backlog() -> dict | None:
    """The plugin's capture backlog: entries still waiting to be sent, and the
    age of the oldest. ``None`` when it cannot be read.

    Counted as the plugin's ``warmup_backlog`` counts it: the ``pending_entries``
    of every session in the bridge files, and one per spool file. Read-only. A
    file that is not a JSON object is skipped, and an entry without a usable
    time takes its file's modification time.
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
            if not isinstance(state, dict):
                continue
            for entry in state.get("pending_entries") or []:
                pending += 1
                stamp = entry.get(BUFFERED_AT_KEY) if isinstance(entry, dict) else None
                stamps.append(_seconds(stamp, mtime))
    for path in spooled:
        item, mtime = _read_object(path)
        if item is None:
            continue
        pending += 1
        stamps.append(_seconds(item.get("created_at"), mtime))
    oldest = max((max(0.0, now - stamp) for stamp in stamps), default=None)
    return {"pending": pending, "oldest_age_seconds": oldest}


def snapshot() -> dict:
    runs, runs_error = server_runs()
    runs_of_hooks, hook_by_pid = hook_runs()
    # A run names its session; that process's other events may take it too.
    run_sessions: dict = {}
    for row in runs_of_hooks:
        if row["session"]:
            run_sessions.setdefault(row["pid"], set()).add(row["session"])
    plugin_events = hook_events(hook_by_pid, run_sessions)
    link_improves(runs, plugin_events)
    events = runs_of_hooks + plugin_events + server_log() + runs
    # Oldest first by time, then by where the row stands in its own file, then
    # turned over: rows that share a second stay newest first like the rest.
    events.sort(key=lambda row: row.pop("order"))
    events.reverse()
    for row in events:  # used above to match rows, not for the page
        row.pop("names", None)
        row.pop("operation", None)
    # Masked last, all at once: titles, details, lessons, stages and errors.
    return _mask(
        {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
            "server": SERVER,
            "health": server_health(),
            "runs_error": runs_error,
            "backlog": capture_backlog(),
            "events": events[:1500],
        }
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _send(self, body: bytes, kind: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.startswith("/api/events"):
            self._send(json.dumps(snapshot()).encode(), "application/json")
        elif self.path in ("/", "/index.html"):
            self._send(PAGE.read_bytes(), "text/html; charset=utf-8")
        else:
            self.send_error(404)


if __name__ == "__main__":
    check_redact_patterns()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Cognee inspector: http://127.0.0.1:{PORT}  (server {SERVER})", file=sys.stderr)
    server.serve_forever()
