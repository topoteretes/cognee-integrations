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
``COGNEE_CAPTURE_REDACT`` switch does not turn it off here. The page header
also shows the plugin's capture backlog (``_plugin_common.warmup_backlog``),
read without changing it.

Hook runs ("which hook fired, for how long, how it ended") come from the hook
runner's trace, which is off by default. Turn it on and off with:

    touch ~/.cognee-plugin/claude-code/hook-trace.on
    rm ~/.cognee-plugin/claude-code/hook-trace.on
"""

from __future__ import annotations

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
HOOK_TRACE_LOG = HOOK_LOG.with_name("hook-trace.log")
HOOK_TRACE_SWITCH = HOOK_LOG.with_name("hook-trace.on")
PAGE = Path(__file__).with_name("index.html")
# The plugin's scripts: the sanitizer and the backlog count come from there, so
# the page masks and counts exactly as the plugin does.
PLUGIN_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
# First on the path: the other hosts' plugins have modules of the same names.
if str(PLUGIN_SCRIPTS) in sys.path:
    sys.path.remove(str(PLUGIN_SCRIPTS))
sys.path.insert(0, str(PLUGIN_SCRIPTS))

from _capture_policy import sanitize  # noqa: E402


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
# The one enola timeout the server reports (cognee/tasks/code_graph/enola.py).
ENOLA_LATE = re.compile(r"enola timed out after [\d.]+ seconds", re.IGNORECASE)
# What the server raises when an enola run fails: a timeout or a non-zero exit.
ENOLA_ERROR_CLASS = "EnolaSnapshotError"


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

    The plugin's log has whole seconds; the runner's trace, the server's log
    and its runs may carry a fraction, which orders rows inside one second.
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


def _json_lines(path: Path) -> list[dict]:
    events = []
    for line in _tail(path):
        start = line.find("{")
        if start < 0:
            continue
        try:
            event = json.loads(line[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def hook_runs() -> tuple[list[dict], dict]:
    """The hook runner's trace: one row per finished run, one per run still going.

    A run is shown at the time it started, so the events it logged come after
    it. Also returns ``{pid: [(started second, hook, fraction), ...]}`` so the
    events a hook process logged can be shown under the hook that ran it.
    """
    rows, started, hook_by_pid = [], {}, {}
    for position, event in enumerate(_json_lines(HOOK_TRACE_LOG)):
        detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
        pid = event.get("pid")
        ts, fraction = _stamp(event.get("ts"))
        hook = str(detail.get("hook") or "") or "(no event name)"
        if event.get("event") == "hook_started":
            started[pid] = (ts, fraction, position, detail)
            hook_by_pid.setdefault(pid, []).append((ts, hook, fraction))
            continue
        if event.get("event") != "hook_finished":
            continue
        # Without its start line (rotated away), a run is placed where it ended.
        ts, fraction, position, _ = started.pop(pid, (ts, fraction, position, None))
        outcome = str(detail.get("outcome") or "")
        state = f"{detail.get('ms')} ms, {outcome}"
        rows.append(_hook_row((ts, fraction, 0, position), pid, hook, detail, state, outcome))
    for pid, (ts, fraction, position, detail) in started.items():
        hook = str(detail.get("hook") or "") or "(no event name)"
        row = _hook_row((ts, fraction, 0, position), pid, hook, detail, "started, not finished", "")
        rows.append(row)
    return rows, hook_by_pid


def _hook_row(order, pid, hook, detail, state, outcome) -> dict:
    tool = f" [{detail['tool']}]" if detail.get("tool") else ""
    return {
        "ts": order[0],
        "order": order,
        "source": "hook",
        "level": "error" if outcome.startswith("crashed") else "info",
        "title": f"{hook}{tool}: {detail.get('script')} ({state})",
        "pid": pid,
        "hook": hook,
        "session": str(detail.get("session") or "").replace("claude_", ""),
        "detail": detail,
    }


def _run_of(hook_by_pid: dict, pid, ts: str) -> tuple[str, str, str]:
    """The run (same pid, latest start not after ``ts``) that logged an event,
    as (started second, hook, fraction); empty strings when there is none."""
    run = ("", "", "")
    for started in hook_by_pid.get(pid, []):
        if started[0] <= ts:
            run = started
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


def hook_events(hook_by_pid: dict | None = None, run_sessions: dict | None = None) -> list[dict]:
    """The plugin's events. ``run_sessions`` is ``{pid: {session, ...}}`` from the
    runner's trace: a traced run names its session too."""
    rows, sessions_by_pid = [], {}
    for pid, named in (run_sessions or {}).items():
        sessions_by_pid.setdefault(pid, set()).update(named)
    for position, line in enumerate(_tail(HOOK_LOG)):
        start = line.find("{")
        if start < 0:
            continue
        try:
            event = json.loads(line[start:])
        except json.JSONDecodeError:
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
        rows.append(
            {
                "ts": ts,
                # The log has whole seconds: inside the second its run started in,
                # an event is placed after that run's start.
                "order": (ts, fraction if started == ts else "", 1, position),
                "source": "plugin",
                "level": level,
                "title": name,
                "pid": pid,
                "hook": hook,
                "session": session,
                "detail": detail,
                "lessons": _lessons_of(detail),
            }
        )
    # A hook process logs several lines and names its session in one of them.
    for row in rows:
        row["session"] = row["session"] or _one_session(sessions_by_pid.get(row["pid"]))
    return rows


def server_log() -> list[dict]:
    """The server log lines worth a row.

    An enola run that missed its time limit is marked ``late``. Its message can
    sit in a traceback, on a line with no timestamp: such a line takes the time
    of the last stamped line above it.
    """
    rows, last = [], ("", "", "info")
    for position, raw in enumerate(_tail(SERVER_LOG)):
        plain = ANSI.sub("", raw)
        match = LOG_LINE.match(plain)
        if match:
            ts, fraction = _stamp(match.group(1))
            last = (ts, fraction, match.group(2).lower())
            text = match.group(3).strip()
            if not SERVER_KEEP.search(text):
                continue
        elif last[0] and ENOLA_LATE.search(plain):
            ts, fraction = last[0], last[1]
            text = plain.strip()
        else:
            continue
        level = last[2]
        late = bool(ENOLA_LATE.search(text))
        row = {
            "ts": ts,
            "order": (ts, fraction, 2, position),
            "source": "enola"
            if late or "Running enola" in text or text.startswith("enola")
            else "server",
            "level": "error" if late or level in ("error", "critical") else level,
            "title": text[:160],
            "session": (re.search(r"claude_([0-9a-f-]{36})", text) or [None, ""])[1],
            "detail": {"line": text},
        }
        if late:
            row["late"] = True
        rows.append(row)
    return rows


def server_runs() -> tuple[list[dict], str]:
    try:
        cache = json.loads(KEY_FILE.read_text())
        key = cache["api_key"]
    except Exception as error:
        return [], f"{type(error).__name__}: {str(error)[:120]}"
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
        return [], f"{type(error).__name__}: {str(error)[:120]}"
    rows = []
    for position, run in enumerate(data if isinstance(data, list) else []):
        if not isinstance(run, dict):
            continue
        ts, fraction = _stamp(run.get("started_at") or run.get("created_at"))
        name = run.get("operation_name") or run.get("pipeline_name") or run.get("kind") or "run"
        status = str(run.get("outcome") or run.get("status") or "")
        sessions = run.get("session_ids") or []
        stages = run.get("stages")
        rows.append(
            {
                "ts": ts,
                "order": (ts, fraction, 3, position),
                "source": "run",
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
                        "session_ids",
                    )
                    if run.get(key) not in (None, "", [])
                },
                "stages": stages if isinstance(stages, list) else None,
                # The class covers a timeout and a crash alike, so the run is
                # not called late: only the log line says which it was.
                "enola_failed": run.get("error_class") == ENOLA_ERROR_CLASS,
            }
        )
    return rows, ""


def server_health() -> dict:
    try:
        with urllib.request.urlopen(f"{SERVER}/health", timeout=3) as response:
            return json.loads(response.read())
    except Exception as error:
        return {"status": "unreachable", "error": f"{type(error).__name__}"}


def capture_backlog() -> dict | None:
    """The plugin's capture backlog: entries still waiting to be sent, and the
    age of the oldest. Read-only; ``None`` when it cannot be read."""
    try:
        from _plugin_common import warmup_backlog

        return warmup_backlog()
    except Exception:
        return None


def snapshot() -> dict:
    runs, runs_error = server_runs()
    runs_of_hooks, hook_by_pid = hook_runs()
    # A traced run names its session; that process's other events may take it too.
    run_sessions: dict = {}
    for row in runs_of_hooks:
        if row["session"]:
            run_sessions.setdefault(row["pid"], set()).add(row["session"])
    events = runs_of_hooks + hook_events(hook_by_pid, run_sessions) + server_log() + runs
    # Oldest first by time, then by where the row stands in its own file, then
    # turned over: rows that share a second stay newest first like the rest.
    events.sort(key=lambda row: row.pop("order"))
    events.reverse()
    # Masked last, all at once: titles, details, lessons, stages and errors.
    return _mask(
        {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
            "server": SERVER,
            "health": server_health(),
            "runs_error": runs_error,
            "hook_tracing": HOOK_TRACE_SWITCH.exists(),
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
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Cognee inspector: http://127.0.0.1:{PORT}  (server {SERVER})", file=sys.stderr)
    server.serve_forever()
