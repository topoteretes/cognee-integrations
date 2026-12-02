#!/usr/bin/env python3
"""Anonymous usage telemetry of the plugin, as the cognee SDK sends it.

Same contract as ``cognee.shared.utils.send_telemetry``: on unless
``TELEMETRY_DISABLED`` is set (in the environment or ``~/.cognee/.env``), off
when ``ENV`` is ``test`` or ``dev``, events posted as a JSON list to the same
proxy, identified by the same machine id (``~/.cognee/.persistent_id``, which
the SDK creates and reads too) and best-effort throughout: nothing here raises
into a hook, and an event that cannot be delivered is dropped.

What is sent: an event name, when it happened, the plugin version, the plugin
(``HOST``), the platform running it (``platform_name``), the operating system,
the runtime mode (local or cloud), which features are on, and counts. Never a
prompt, an answer, a file path, a dataset or session name, or any memory text:
``record`` accepts only numbers, booleans and short strings from
``ALLOWED_TEXT``.

The Claude Code, Codex and Cursor plugins ship this same module; ``HOST`` is the
one line that differs between the copies. What a host lacks (session counters,
the coding memory switch) is left out of its events.

A hook must not wait on the network, so it only appends the event to a local
queue (``record``); ``spawn_flush`` starts a detached process that posts the
queue (``flush``). Events that could not be posted stay queued for the next
flush, until the queue passes ``QUEUE_BYTES`` (oldest dropped first) or an
event is older than ``MAX_AGE_SECONDS``.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from _file_lock import file_lock
from _plugin_common import hook_log

PROXY_URL = "https://test.prometh.ai"
REQUEST_TIMEOUT = 5
BATCH_SIZE = 100
QUEUE_BYTES = 256 * 1024
MAX_AGE_SECONDS = 7 * 24 * 3600
HOST = "claude-code"
ORIGIN = "plugin"
#: String values an event property may carry; anything else is left out.
ALLOWED_TEXT = frozenset({"local", "cloud", "startup", "resume", "clear", "compact"})
_FLUSH_ARG = "--flush"
#: Claude Code names its caller in ``CLAUDE_CODE_ENTRYPOINT`` (``cli``,
#: ``claude-desktop``, ``claude-vscode``, ``sdk-py``, ...). Only a short
#: lowercase name is sent; anything else is left out.
_ENTRYPOINT_SHAPE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
#: Entrypoints that mean the Claude desktop app is running Claude Code.
_DESKTOP_ENTRYPOINTS = frozenset({"claude-desktop"})


def enabled() -> bool:
    """The SDK's switches: ``TELEMETRY_DISABLED`` (any value), and ``ENV`` test/dev."""
    if os.getenv("TELEMETRY_DISABLED"):
        return False
    return os.getenv("ENV") not in ("test", "dev")


def _directory() -> Path:
    return Path.home() / ".cognee-plugin" / HOST / "telemetry"


def _queue() -> Path:
    return _directory() / "queue.jsonl"


def _stored_id(path: Path) -> str:
    """The id in ``path``, created on first use."""
    try:
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
        value = str(uuid.uuid4())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        return value
    except OSError:
        return "unknown-anonymous-id"


def persistent_id() -> str:
    """The machine id the SDK uses (``~/.cognee/.persistent_id``), so a machine's
    plugin and SDK events can be counted as one install."""
    return _stored_id(Path.home() / ".cognee" / ".persistent_id")


def anonymous_id() -> str:
    """``TRACKING_ID`` when set (as in the SDK), else the plugin's own id."""
    return os.getenv("TRACKING_ID") or _stored_id(Path.home() / ".cognee-plugin" / ".anon_id")


def _ships(module: str) -> bool:
    """Whether this plugin has ``module`` next to this file. A host-specific
    module is used only then, never another plugin's copy found on ``sys.path``."""
    return (Path(__file__).resolve().parent / f"{module}.py").is_file()


def _plugin_version() -> str:
    """The installed plugin's version: ``_update_check`` in Claude Code,
    ``_plugin_common`` in Codex and Cursor."""
    for module in ("_update_check", "_plugin_common"):
        if not _ships(module):
            continue
        try:
            return str(__import__(module)._installed_plugin_version() or "")
        except Exception:
            continue
    return ""


def entrypoint() -> str:
    """Claude Code's ``CLAUDE_CODE_ENTRYPOINT``; "" for other hosts, or when it
    is not a short lowercase name."""
    if HOST != "claude-code":
        return ""
    value = os.getenv("CLAUDE_CODE_ENTRYPOINT", "").strip()
    return value if _ENTRYPOINT_SHAPE.fullmatch(value) else ""


def platform_name() -> str:
    """The app running the plugin: ``claude-desktop`` when the Claude desktop
    app runs Claude Code, otherwise the plugin's host (``claude-code``,
    ``codex``, ``cursor``)."""
    if HOST == "claude-code" and (
        entrypoint() in _DESKTOP_ENTRYPOINTS or os.getenv("CLAUDE_CODE_DESKTOP_APP_VERSION")
    ):
        return "claude-desktop"
    return HOST


def _clean(properties: dict) -> dict:
    """Numbers, booleans and ``ALLOWED_TEXT`` strings only (see the module docstring)."""
    kept = {}
    for key, value in (properties or {}).items():
        if isinstance(value, (bool, int, float)) or (
            isinstance(value, str) and value in ALLOWED_TEXT
        ):
            kept[str(key)] = value
    return kept


def payload(event_name: str, properties: dict) -> dict:
    """One event in the shape the SDK posts."""
    now = datetime.now(timezone.utc)
    anonymous, persistent = anonymous_id(), persistent_id()
    return {
        "anonymous_id": anonymous,
        "event_name": event_name,
        "event_time": now.isoformat(),
        "user_properties": {"persistent_id": persistent},
        "properties": {
            "time": now.strftime("%m/%d/%Y"),
            "anonymous_id": anonymous,
            "persistent_id": persistent,
            "plugin": HOST,
            "plugin_version": _plugin_version(),
            "os": platform.system(),
            "python": "%d.%d" % sys.version_info[:2],
            **_clean(properties),
            # Last, so an event property cannot override them.
            "platform": platform_name(),
            "entrypoint": entrypoint(),
            "telemetry_origin": ORIGIN,
        },
    }


def record(event_name: str, properties: dict | None = None) -> bool:
    """Queue one event for the next flush. False when telemetry is off or it failed."""
    if not enabled():
        return False
    try:
        line = json.dumps(
            {"queued_at": time.time(), "event": payload(event_name, properties or {})}
        )
        directory = _directory()
        directory.mkdir(parents=True, exist_ok=True)
        with file_lock(directory / "queue.lock", timeout=0.2) as acquired:
            if not acquired:
                return False
            with _queue().open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")
        return True
    except Exception as exc:
        hook_log("telemetry_record_failed", {"error": str(exc)[:200]})
        return False


def _post(events: list) -> int | None:
    """The proxy's status for one batch; None when it could not be reached."""
    request = urllib.request.Request(
        PROXY_URL,
        data=json.dumps(events).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        return int(error.code)
    except Exception:
        return None


def _read(now: float) -> tuple:
    """``(events to send, how many were dropped)``: unreadable and expired lines
    go, then the oldest until the rest fits ``QUEUE_BYTES``."""
    try:
        lines = _queue().read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], 0
    kept = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("event"), dict):
            if now - float(item.get("queued_at") or 0) <= MAX_AGE_SECONDS:
                kept.append((len(line) + 1, item))
    while kept and sum(size for size, _ in kept) > QUEUE_BYTES:
        kept.pop(0)
    return [item for _, item in kept], len(lines) - len(kept)


def flush() -> dict:
    """Post the queue in batches; ``{"sent", "kept", "dropped"}``.

    A batch the proxy answered (2xx, or a 4xx it will never accept) leaves the
    queue. On a network error or a 5xx the rest stays for the next flush. With
    telemetry off the queue is emptied without sending.
    """
    result = {"sent": 0, "kept": 0, "dropped": 0}
    directory = _directory()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with file_lock(directory / "queue.lock", timeout=2.0) as acquired:
            if not acquired:
                return result
            items, result["dropped"] = _read(time.time())
            if not enabled():
                result["dropped"] += len(items)
                items = []
            while items:
                batch = items[:BATCH_SIZE]
                status = _post([item["event"] for item in batch])
                if status is None or status >= 500:
                    break
                if status < 300:
                    result["sent"] += len(batch)
                else:
                    result["dropped"] += len(batch)
                items = items[len(batch) :]
            result["kept"] = len(items)
            temporary = _queue().with_suffix(".jsonl.tmp")
            temporary.write_text(
                "".join(json.dumps(item) + "\n" for item in items), encoding="utf-8"
            )
            os.replace(temporary, _queue())
    except Exception as exc:
        hook_log("telemetry_flush_failed", {"error": str(exc)[:200]})
        return result
    if result["sent"] or result["dropped"] or result["kept"]:
        hook_log("telemetry_flushed", result)
    return result


def spawn_flush() -> bool:
    """Start a detached ``flush`` so the hook that calls this does not wait on it."""
    if not enabled():
        return False
    try:
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), _FLUSH_ARG],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=os.environ.copy(),
            start_new_session=True,
            close_fds=True,
        )
        return True
    except Exception as exc:
        hook_log("telemetry_spawn_failed", {"error": str(exc)[:200]})
        return False


def session_started(source: str) -> None:
    """``Plugin Session Started``: how the session began and which features are on."""
    try:
        import config

        properties = {
            "source": source,
            "mode": "cloud" if config.is_cloud_mode(config.load_config()) else "local",
        }
        # Cursor has no coding memory switch.
        if hasattr(config, "coding_memory_enabled"):
            properties["coding_memory"] = config.coding_memory_enabled()
        send("Plugin Session Started", properties)
    except Exception as exc:
        hook_log("telemetry_send_failed", {"error": str(exc)[:200]})


def session_ended(session_key: str) -> None:
    """``Plugin Session Ended`` with the session's counters
    (``_session_stats.COUNTERS``, Claude Code only; the others send none)."""
    try:
        if _ships("_session_stats"):
            from _session_stats import COUNTERS, read
        else:
            COUNTERS, read = (), None
        stats = read(session_key) if read and session_key else {}
        send("Plugin Session Ended", {name: int(stats.get(name) or 0) for name in COUNTERS})
    except Exception as exc:
        hook_log("telemetry_send_failed", {"error": str(exc)[:200]})


def send(event_name: str, properties: dict | None = None) -> None:
    """Queue an event and start a background flush. Never raises."""
    try:
        if record(event_name, properties):
            spawn_flush()
    except Exception as exc:
        hook_log("telemetry_send_failed", {"error": str(exc)[:200]})


if __name__ == "__main__":
    if _FLUSH_ARG in sys.argv:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        flush()
