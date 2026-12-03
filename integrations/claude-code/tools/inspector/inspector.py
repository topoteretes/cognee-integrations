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
SECRET = re.compile(r"(api[_-]?key|token|secret|password|authorization)", re.IGNORECASE)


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


def _redact(value):
    if isinstance(value, dict):
        return {
            key: (
                "<redacted>" if SECRET.search(str(key)) and isinstance(item, str) else _redact(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _session_of(detail) -> str:
    """The session a hook event names, without the host prefix."""
    if not isinstance(detail, dict):
        return ""
    for key in ("session", "session_id", "value"):
        value = detail.get(key)
        if isinstance(value, str) and re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", value):
            return value.replace("claude_", "")
    return ""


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

    Also returns ``{pid: [(started ts, hook), ...]}`` so the events a hook
    process logged can be shown under the hook that ran it.
    """
    rows, started, hook_by_pid = [], {}, {}
    for event in _json_lines(HOOK_TRACE_LOG):
        detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
        pid, ts = event.get("pid"), str(event.get("ts") or "")[:19]
        hook = str(detail.get("hook") or "") or "(no event name)"
        if event.get("event") == "hook_started":
            started[pid] = (ts, detail)
            hook_by_pid.setdefault(pid, []).append((ts, hook))
            continue
        if event.get("event") != "hook_finished":
            continue
        started.pop(pid, None)
        outcome = str(detail.get("outcome") or "")
        rows.append(_hook_row(ts, pid, hook, detail, f"{detail.get('ms')} ms, {outcome}", outcome))
    for pid, (ts, detail) in started.items():
        hook = str(detail.get("hook") or "") or "(no event name)"
        rows.append(_hook_row(ts, pid, hook, detail, "started, not finished", ""))
    return rows, hook_by_pid


def _hook_row(ts, pid, hook, detail, state, outcome) -> dict:
    tool = f" [{detail['tool']}]" if detail.get("tool") else ""
    return {
        "ts": ts,
        "source": "hook",
        "level": "error" if outcome.startswith("crashed") else "info",
        "title": f"{hook}{tool}: {detail.get('script')} ({state})",
        "pid": pid,
        "hook": hook,
        "session": str(detail.get("session") or "").replace("claude_", ""),
        "detail": _redact(detail),
    }


def _hook_of(hook_by_pid: dict, pid, ts: str) -> str:
    """The hook whose run (same pid, latest start not after ``ts``) logged an event."""
    name = ""
    for started, hook in hook_by_pid.get(pid, []):
        if started <= ts:
            name = hook
    return name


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
    """The lessons an event names: a ``lessons`` list of ids. Other events use the
    same key for a count (``coding_lessons_warmed``), which names none."""
    ids = detail.get("lessons") if isinstance(detail, dict) else None
    if not isinstance(ids, list):
        return []
    return [_lesson(data_id) for data_id in ids if isinstance(data_id, str)]


def hook_events(hook_by_pid: dict | None = None) -> list[dict]:
    rows, session_by_pid = [], {}
    for line in _tail(HOOK_LOG):
        start = line.find("{")
        if start < 0:
            continue
        try:
            event = json.loads(line[start:])
        except json.JSONDecodeError:
            continue
        detail = _redact(event.get("detail"))
        pid = event.get("pid")
        session = _session_of(detail)
        if session:
            session_by_pid[pid] = session
        name = str(event.get("event") or "")
        # State lookups that miss are frequent and harmless: not errors on the page.
        noisy = name.startswith("runtime_state_")
        level = "error" if not noisy and re.search(r"fail|error|blocked|denied", name) else "info"
        rows.append(
            {
                "ts": str(event.get("ts") or "")[:19],
                "source": "plugin",
                "level": level,
                "title": name,
                "pid": pid,
                "hook": _hook_of(hook_by_pid or {}, pid, str(event.get("ts") or "")[:19]),
                "session": session,
                "detail": detail,
                "lessons": _lessons_of(detail),
            }
        )
    # A hook process logs several lines and names its session in one of them.
    for row in rows:
        row["session"] = row["session"] or session_by_pid.get(row["pid"], "")
    return rows


def server_log() -> list[dict]:
    rows = []
    for raw in _tail(SERVER_LOG):
        match = LOG_LINE.match(ANSI.sub("", raw))
        if not match or not SERVER_KEEP.search(match.group(3)):
            continue
        level = match.group(2).lower()
        text = match.group(3).strip()
        rows.append(
            {
                "ts": match.group(1)[:19],
                "source": "enola"
                if "Running enola" in text or text.startswith("enola")
                else "server",
                "level": "error" if level in ("error", "critical") else level,
                "title": text[:160],
                "session": (re.search(r"claude_([0-9a-f-]{36})", text) or [None, ""])[1],
                "detail": {"line": text},
            }
        )
    return rows


def server_runs() -> tuple[list[dict], str]:
    try:
        key = json.loads(KEY_FILE.read_text())["api_key"]
        request = urllib.request.Request(
            f"{SERVER}/api/v1/activity/pipeline-runs?limit=60", headers={"X-Api-Key": key}
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.loads(response.read())
    except Exception as error:  # the page says the server could not be asked
        return [], f"{type(error).__name__}: {str(error)[:120]}"
    rows = []
    for run in data if isinstance(data, list) else []:
        name = run.get("operation_name") or run.get("pipeline_name") or run.get("kind") or "run"
        status = str(run.get("outcome") or run.get("status") or "")
        sessions = run.get("session_ids") or []
        stages = run.get("stages")
        rows.append(
            {
                "ts": str(run.get("started_at") or run.get("created_at") or "")[:19],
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
            }
        )
    return rows, ""


def server_health() -> dict:
    try:
        with urllib.request.urlopen(f"{SERVER}/health", timeout=3) as response:
            return json.loads(response.read())
    except Exception as error:
        return {"status": "unreachable", "error": f"{type(error).__name__}"}


def snapshot() -> dict:
    runs, runs_error = server_runs()
    runs_of_hooks, hook_by_pid = hook_runs()
    plugin_events = hook_events(hook_by_pid)
    # A traced run names its session; give it to that process's other events too.
    session_by_pid = {row["pid"]: row["session"] for row in runs_of_hooks if row["session"]}
    for row in plugin_events:
        row["session"] = row["session"] or session_by_pid.get(row["pid"], "")
    events = runs_of_hooks + plugin_events + server_log() + runs
    events.sort(key=lambda row: row["ts"], reverse=True)
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
        "server": SERVER,
        "health": server_health(),
        "runs_error": runs_error,
        "hook_tracing": HOOK_TRACE_SWITCH.exists(),
        "events": events[:1500],
    }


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
