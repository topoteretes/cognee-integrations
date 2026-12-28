#!/usr/bin/env python3
"""Usage telemetry of the plugin, as the cognee SDK sends it.

Same contract as ``cognee.shared.utils.send_telemetry``: on unless
``TELEMETRY_DISABLED`` is set (in the environment or ``~/.cognee/.env``), off
when ``ENV`` is ``test`` or ``dev``, events posted as a JSON list to the same
proxy in the same shape, and best-effort throughout: nothing here raises into a
hook, and an event that cannot be delivered is dropped.

The plugin has an id of its own (``plugin_id``, a random UUID in
``~/.cognee-plugin/.plugin_id``, one for all the plugins of a user). An event
also carries the SDK's machine id (``machine_id``, ``~/.cognee/.persistent_id``)
when the SDK has created one, so the plugin's events and the SDK's events of a
machine count as one install and can be joined; the plugin reads that file and
never creates it. The events of one session share a ``session_token``: a
fingerprint of the session key under a random secret that stays on this machine
(``~/.cognee-plugin/.session_secret``, never sent), so nothing an event carries
lets the token be recomputed or matched to a session id. No event is queued before
the user has been told what is sent (``first_run_notice``), and none for the
session that shows the notice: telemetry starts with the next session.

What is sent: an event name, when it happened, the plugin version, the plugin
(``HOST``), the platform running it (``platform_name``), the operating system,
the runtime mode (local or cloud), which features are on, and counts. Never a
prompt, an answer, a file path, a dataset or session name, or any memory text:
``record`` accepts only numbers, booleans and short strings from
``ALLOWED_TEXT``. The counts of ``Plugin Session Ended`` are the session's
totals so far, and a session can send that event more than once (a resumed
session, or the session-end hook and the exit watcher). Whoever reads the events
has to take the latest end event of a ``session_token``, and count sessions by
distinct tokens: the plugin cannot enforce either.

The Claude Code, Codex, Cursor and Antigravity plugins ship this same module; ``HOST`` is the
one line that differs between the copies. What a host lacks (session counters,
the coding memory switch) is left out of its events.

A hook must not wait on the network, so it only appends the event to a local
queue (``record``); ``spawn_flush`` starts a detached process that posts the
queue (``flush``). ``flush`` holds the queue's lock only while it moves events
between files, never while it waits for the proxy, so a hook can always queue.
Events that could not be posted stay queued for the next flush, until the queue
passes ``QUEUE_BYTES`` (oldest dropped first) or an event is older than
``MAX_AGE_SECONDS``.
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
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from _file_lock import file_lock
from _plugin_common import _https_context, get_session_key, hook_log, service_url_is_local

PROXY_URL = "https://test.prometh.ai"
REQUEST_TIMEOUT = 5
BATCH_SIZE = 100
QUEUE_BYTES = 256 * 1024
MAX_AGE_SECONDS = 7 * 24 * 3600
HOST = "antigravity"
ORIGIN = "plugin"
#: String values an event property may carry; anything else is left out.
ALLOWED_TEXT = frozenset({"local", "cloud", "startup", "resume", "clear", "compact"})
_FLUSH_ARG = "--flush"
#: Statuses that mean "not now" rather than "never": the batch stays queued.
_RETRY_STATUSES = frozenset({408, 429})
#: Claude Code names its caller in ``CLAUDE_CODE_ENTRYPOINT`` (``cli``,
#: ``claude-desktop``, ``claude-vscode``, ``sdk-py``, ...). Only a short
#: lowercase name is sent; anything else is left out.
_ENTRYPOINT_SHAPE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
#: Entrypoints that mean the Claude desktop app is running Claude Code.
_DESKTOP_ENTRYPOINTS = frozenset({"claude-desktop"})
#: Shown once, at session start, before the first event is queued.
NOTICE = (
    "Cognee · this plugin now sends usage telemetry to Cognee, at " + PROXY_URL + ". "
    "Sent: an event when a session starts, resumes, is cleared or compacted, and when "
    "it ends, with the plugin version, the app running it, the operating system and "
    "Python version, local or cloud mode, which features are on, usage counts where the "
    "app keeps them, a random id of your Cognee plugins, an id of the session, and the "
    "id of this machine's Cognee install when the cognee SDK has created one, which "
    "links these events to the SDK's own telemetry. "
    "Never sent: prompts, answers, tool calls, file paths, repository, dataset or "
    "session names, memory text, keys. "
    "Turn it off with TELEMETRY_DISABLED=1 in ~/.cognee/.env or your shell. "
    "Nothing is sent for this session; telemetry starts with the next one. "
    "This notice is shown once."
)
#: Shown at session start while telemetry is off here and the running local
#: server, started with telemetry on, still sends the SDK's events.
SERVER_NOTE = (
    "Cognee · telemetry is off for this plugin, but the local Cognee server (pid {pid}) "
    "was started with telemetry on and keeps sending the cognee SDK's usage events "
    "until it restarts. It stops on its own once every session using it has closed; "
    "the next session then starts it with telemetry off."
)
#: Set by ``first_run_notice`` in the process that shows the notice: that
#: process queues nothing, so the user reads the notice before anything is sent.
_notice_shown_in_this_run = False


def enabled() -> bool:
    """The SDK's switches: ``TELEMETRY_DISABLED`` (any value), and ``ENV`` test/dev."""
    if os.getenv("TELEMETRY_DISABLED"):
        return False
    return os.getenv("ENV") not in ("test", "dev")


def _directory() -> Path:
    return Path.home() / ".cognee-plugin" / HOST / "telemetry"


def _queue() -> Path:
    return _directory() / "queue.jsonl"


def _sending() -> Path:
    """The events a flush has taken out of the queue and is posting."""
    return _directory() / "sending.jsonl"


def _notice_marker() -> Path:
    return _directory() / "notice-shown"


def notice_shown() -> bool:
    try:
        return _notice_marker().is_file()
    except OSError:
        return False


def _notice_session() -> str:
    """The key of the session that showed the notice (the marker's content)."""
    try:
        return _notice_marker().read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return ""


def first_run_notice() -> str:
    """``NOTICE`` the first time it is asked for with telemetry on, else "".

    SessionStart shows it to the user; ``record`` queues nothing before that,
    and nothing for the session that shows it (the marker holds that session's
    key, for the session-end hook and the exit watcher, which are other
    processes). An install that updates is therefore told what is sent, and can
    turn it off, before anything is sent.
    """
    global _notice_shown_in_this_run
    if not enabled() or notice_shown():
        return ""
    try:
        marker = _notice_marker()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(get_session_key() or "-", encoding="utf-8")
    except OSError:
        return ""  # it could not be recorded as shown, so nothing is sent either
    _notice_shown_in_this_run = True
    # Now, while nothing else can queue: two processes of a later session that
    # created it at once could otherwise give that session two tokens.
    _session_secret()
    return NOTICE


def server_note() -> str:
    """``SERVER_NOTE`` when telemetry is off here and the running local server
    was started with it on, else "".

    The switch reaches a local server only when it starts: the server keeps the
    environment it was started with, and the plugin never restarts a server
    that other sessions share. Its start record (``write_server_pidfile``) says
    whether that was with telemetry; a server whose record does not say (another
    integration or an older plugin started it) gets no note.
    """
    if enabled():
        return ""
    try:
        import config
        from _plugin_common import _local_api_url, _server_pidfile
        from _proc import pid_alive

        if _mode(config) != "local":
            return ""
        url = str(config.load_config().get("base_url") or "").strip() or _local_api_url()
        port = urllib.parse.urlparse(url if "://" in url else f"http://{url}").port or 80
        record = json.loads(_server_pidfile(port).read_text(encoding="utf-8"))
        pid = int(record.get("pid") or 0)
        if record.get("telemetry") is True and pid and pid_alive(pid):
            return SERVER_NOTE.format(pid=pid)
    except Exception:
        # No record is the usual case (no local server, or not one of ours).
        return ""
    return ""


def _read_id(path: Path | None) -> str:
    """The id stored in ``path``; "" when there is none or it cannot be read
    (a file damaged into bytes that are not UTF-8 included)."""
    try:
        return path.read_text(encoding="utf-8").strip() if path and path.is_file() else ""
    except (OSError, ValueError):
        return ""


def _stored_id(path: Path, seed: Path | None = None, private: bool = False) -> str:
    """The id in ``path``, created on first use (from ``seed``'s id when it has
    one). A file that cannot be read is replaced, so a damaged id file costs the
    id, not every later event. ``private`` makes a new file readable by its
    owner only."""
    value = _read_id(path) or _read_id(seed) or str(uuid.uuid4())
    try:
        if _read_id(path) != value:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
            if private:
                os.chmod(path, 0o600)
        return value
    except OSError:
        return "unknown-anonymous-id"


def plugin_id() -> str:
    """The id of a user's Cognee plugins: ``TRACKING_ID`` when set (the SDK
    takes its id from the same variable), else a random UUID in
    ``~/.cognee-plugin/.plugin_id`` (an install that already has ``.anon_id``
    keeps that id)."""
    root = Path.home() / ".cognee-plugin"
    return os.getenv("TRACKING_ID") or _stored_id(root / ".plugin_id", seed=root / ".anon_id")


def machine_id() -> str:
    """The cognee SDK's machine id (``~/.cognee/.persistent_id``), which the
    SDK sends with its own events; "" when the SDK has not created one. Only
    read: the file is the SDK's, and the plugin never creates it."""
    try:
        return (Path.home() / ".cognee" / ".persistent_id").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return ""


def _session_secret() -> uuid.UUID | None:
    """The namespace of session tokens: a random id in
    ``~/.cognee-plugin/.session_secret``, shared by the plugins of a user and
    never sent. None when it cannot be stored."""
    value = _stored_id(Path.home() / ".cognee-plugin" / ".session_secret", private=True)
    if value == "unknown-anonymous-id":
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_OID, value)


def session_token(session_key: str) -> str:
    """What the events of one session share: the SDK's fingerprint (a uuid5 of
    the value) under ``_session_secret``, so it is stable across a resume and
    the processes of a session. The namespace is not the plugin id: that is
    sent with every event, and anyone holding the events and a session id (the
    Cognee server holds them in cloud mode) could recompute the token. ""
    without a session key, or when the secret cannot be stored."""
    if not session_key:
        return ""
    namespace = _session_secret()
    if namespace is None:
        return ""
    return str(uuid.uuid5(namespace, session_key))


def _ships(module: str) -> bool:
    """Whether this plugin has ``module`` next to this file. A host-specific
    module is used only then, never another plugin's copy found on ``sys.path``."""
    return (Path(__file__).resolve().parent / f"{module}.py").is_file()


def _plugin_version() -> str:
    """The installed plugin's version: ``_update_check`` in Claude Code,
    ``_plugin_common`` in the other plugins."""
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
    ``codex``, ``cursor``, ``antigravity``)."""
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


def payload(event_name: str, properties: dict, session_key: str = "") -> dict:
    """One event in the shape the SDK posts. ``persistent_id`` is the SDK's
    machine id when the SDK has created one, else the plugin id (the SDK too
    sends its anonymous id where it has no machine id)."""
    now = datetime.now(timezone.utc)
    identity = plugin_id()
    persistent = machine_id() or identity
    return {
        "anonymous_id": identity,
        "event_name": event_name,
        "event_time": now.isoformat(),
        "user_properties": {"persistent_id": persistent},
        "properties": {
            "time": now.strftime("%m/%d/%Y"),
            "anonymous_id": identity,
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
            "session_token": session_token(session_key),
        },
    }


def record(event_name: str, properties: dict | None = None, session_key: str = "") -> bool:
    """Queue one event for the next flush. False when telemetry is off, the
    user has not been shown the notice yet, the event belongs to the session
    that shows it, or it failed."""
    if not enabled() or not notice_shown() or _notice_shown_in_this_run:
        return False
    if session_key and session_key == _notice_session():
        return False
    try:
        line = json.dumps(
            {
                "queued_at": time.time(),
                "event": payload(event_name, properties or {}, session_key),
            }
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


#: Why the last ``_post`` got no answer (the exception's class), for the log.
_post_error = ""


def _post(events: list) -> int | None:
    """The proxy's status for one batch; None when it could not be reached
    (``_post_error`` then names the failure)."""
    global _post_error
    _post_error = ""
    request = urllib.request.Request(
        PROXY_URL,
        data=json.dumps(events).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        # The shared TLS context: a macOS Python often has no root certificates
        # in the default one, and every post would fail the certificate check.
        with urllib.request.urlopen(
            request, timeout=REQUEST_TIMEOUT, context=_https_context()
        ) as response:
            if response.geturl() != PROXY_URL:
                # urllib followed a redirect, as a captive portal sends: the
                # answer is not the proxy's, so the batch was not delivered.
                _post_error = "Redirected"
                return None
            return int(response.status)
    except urllib.error.HTTPError as error:
        return int(error.code)
    except Exception as exc:
        # A URLError wraps the real failure (a certificate error, a timeout).
        cause = getattr(exc, "reason", exc)
        _post_error = type(cause if isinstance(cause, BaseException) else exc).__name__
        return None


def _read(now: float) -> tuple:
    """``(events to send, how many were dropped)`` from what an earlier flush
    left in ``_sending`` and then the queue: unreadable and expired lines go,
    then the oldest until the rest fits ``QUEUE_BYTES``."""
    lines = []
    for path in (_sending(), _queue()):
        try:
            lines += path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
    kept = []
    for line in lines:
        # A damaged line is dropped, never raised: one would otherwise stop
        # every later flush while the queue keeps growing.
        try:
            item = json.loads(line)
            fresh = (
                isinstance(item, dict)
                and isinstance(item.get("event"), dict)
                and now - float(item.get("queued_at") or 0) <= MAX_AGE_SECONDS
            )
        except (TypeError, ValueError):
            continue
        if fresh:
            kept.append((len(line) + 1, item))
    while kept and sum(size for size, _ in kept) > QUEUE_BYTES:
        kept.pop(0)
    return [item for _, item in kept], len(lines) - len(kept)


def _write(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` in one step; no file when there is no text."""
    if not text:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_suffix(".jsonl.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _lines(items: list) -> str:
    return "".join(json.dumps(item) + "\n" for item in items)


def flush() -> dict:
    """Post the queue in batches; ``{"sent", "kept", "dropped"}``.

    A batch the proxy answered (2xx, or a 4xx it will never accept) leaves the
    queue. On a network error, a redirect, a 5xx, a 408 or a 429 the rest stays
    for the next flush. With telemetry off the queue is emptied without sending.

    One flush runs at a time (``send.lock``). It holds ``queue.lock``, the lock
    a hook needs to queue an event, only to move the queue into ``_sending``
    and to put back what was not sent: not while it waits for the proxy. A
    flush that died leaves ``_sending`` behind, and the next one starts from it.
    """
    result = {"sent": 0, "kept": 0, "dropped": 0}
    unreachable = ""
    directory = _directory()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with file_lock(directory / "send.lock", timeout=2.0) as sending:
            if not sending:
                return result
            with file_lock(directory / "queue.lock", timeout=2.0) as acquired:
                if not acquired:
                    return result
                items, result["dropped"] = _read(time.time())
                if not enabled():
                    result["dropped"] += len(items)
                    items = []
                _write(_sending(), _lines(items))
                _write(_queue(), "")
            while items:
                batch = items[:BATCH_SIZE]
                status = _post([item["event"] for item in batch])
                if (
                    status is None
                    or status >= 500
                    or 300 <= status < 400
                    or status in _RETRY_STATUSES
                ):
                    unreachable = _post_error if status is None else f"HTTP {status}"
                    break
                if status < 300:
                    result["sent"] += len(batch)
                else:
                    result["dropped"] += len(batch)
                items = items[len(batch) :]
            result["kept"] = len(items)
            # First into ``_sending``: if the queue cannot be locked now, the
            # events that are left wait there for the next flush.
            _write(_sending(), _lines(items))
            with file_lock(directory / "queue.lock", timeout=2.0) as acquired:
                if acquired:
                    try:
                        newer = _queue().read_text(encoding="utf-8")
                    except OSError:
                        newer = ""
                    _write(_queue(), _lines(items) + newer)
                    _write(_sending(), "")
    except Exception as exc:
        hook_log("telemetry_flush_failed", {"error": str(exc)[:200]})
        return result
    if result["sent"] or result["dropped"] or result["kept"]:
        # Once for each flush: why the proxy did not take what was kept.
        hook_log("telemetry_flushed", {**result, "error": unreachable} if unreachable else result)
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


def _mode(config) -> str:
    """``cloud`` or ``local``, by the test the plugin's cloud work uses: a
    forced backend, else a server URL that is not this machine. SessionStart
    leaves the local server's URL in ``COGNEE_BASE_URL``, so a URL being set
    does not mean cloud."""
    settings = config.load_config()
    forced = settings.get("_forced_backend")
    if forced in ("local", "cloud"):
        return forced
    url = str(settings.get("base_url") or "").strip()
    return "cloud" if url and not service_url_is_local(url) else "local"


def session_started(source: str, session_key: str = "") -> None:
    """``Plugin Session Started``: how the session began and which features are on.

    Sent on every SessionStart (startup, resume, clear, compact); the session
    token says which of them belong to one session. ``session_key`` is for a
    caller that has not put the key in the environment.
    """
    try:
        import config

        properties = {"source": source, "mode": _mode(config)}
        # Cursor and Antigravity have no coding memory switch.
        if hasattr(config, "coding_memory_enabled"):
            properties["coding_memory"] = config.coding_memory_enabled()
        send("Plugin Session Started", properties, session_key or get_session_key())
    except Exception as exc:
        hook_log("telemetry_send_failed", {"error": str(exc)[:200]})


def session_ended(session_key: str) -> None:
    """``Plugin Session Ended`` with the session's counters so far
    (``_session_stats.COUNTERS``, Claude Code only; the others send none).

    Called by the session-end hook and by the exit watcher, because a host may
    not run the hook; both events carry the same session token.
    """
    try:
        if _ships("_session_stats"):
            from _session_stats import COUNTERS, read
        else:
            COUNTERS, read = (), None
        stats = read(session_key) if read and session_key else {}
        send(
            "Plugin Session Ended",
            {name: int(stats.get(name) or 0) for name in COUNTERS},
            session_key,
        )
    except Exception as exc:
        hook_log("telemetry_send_failed", {"error": str(exc)[:200]})


def send(event_name: str, properties: dict | None = None, session_key: str = "") -> None:
    """Queue an event and start a background flush. Never raises."""
    try:
        if record(event_name, properties, session_key):
            spawn_flush()
    except Exception as exc:
        hook_log("telemetry_send_failed", {"error": str(exc)[:200]})


if __name__ == "__main__":
    if _FLUSH_ARG in sys.argv:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        flush()
