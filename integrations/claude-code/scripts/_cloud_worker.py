"""Durable cloud capture spool and one per-user worker. Hooks perform file I/O only."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir

MAX_AGE = 7 * 86400
#: A capture kept while its key was refused waits this long for that key to work
#: again. A kept capture of a key the user has since replaced is never sent, so it
#: gets the normal MAX_AGE.
AUTH_RETAIN_MAX_AGE = 30 * 86400
EXPLICIT_IMPROVES = {"final", "precompact", "manual", "switch"}
#: Explicit, but nobody waits on them: skipped when nothing was stored since the
#: last improve (a session that compacts and then ends pays for one improve).
#: "manual" and "switch" always run; a dataset switch waits for their result.
SKIP_WHEN_NOTHING_NEW = {"final", "precompact"}
#: Answers that will never change for the same payload: expire, keep the queue moving.
PERMANENT_REJECTIONS = {400, 413, 422}
#: Answers that mean the server or account is unusable right now, for every item.
SERVER_WIDE_FAILURES = {401, 402, 403, 408, 429}
#: The worker exits after this long with no queued work and no active session;
#: every hook calls ensure_worker(), so the next prompt starts it again.
IDLE_EXIT_SECONDS = 30 * 60
#: How often a worker whose key is refused looks again for a changed key.
PAUSED_POLL_SECONDS = 30
#: Failed improves that may already have spent LLM tokens (timeouts, errored or
#: unexpected results, HTTP errors) are archived after this many attempts.
#: Busy/running answers and an unreachable server cost nothing and are not counted.
MAX_IMPROVE_FAILURES = 3


def auth_paused() -> bool:
    from _api_key_guard import is_rejected
    from _plugin_common import _api_key, _local_api_url

    try:
        key = _api_key()
    except Exception:
        # Plugin identity is required and no agent key exists yet. No key means
        # no verdict to honour, and the pass has to go on to create the key.
        return False
    return is_rejected(_local_api_url(), key)


def _expired(item: dict, now: float, identity: dict) -> bool:
    """Whether a queued capture or improve request has waited too long."""
    kept = item.get("auth_retained") and item.get("target") == identity
    limit = AUTH_RETAIN_MAX_AGE if kept else MAX_AGE
    return now - item.get("created_at", 0) > limit


def retain_auth_queue() -> None:
    """Keep blocked captures eligible for replay even after normal retention.

    Only queue metadata changes; target ownership, event IDs and payloads stay
    intact. A replacement principal cannot receive another principal's queue.
    """
    identity = target()
    for folder in ("spool", "improve-wanted"):
        for path in (root() / folder).glob("*.json"):
            # Read first: only an item that still needs the mark takes its lock.
            item = read(path)
            if item.get("target") != identity or item.get("auth_retained"):
                continue
            with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
                if not acquired:
                    continue
                item = read(path)
                if item.get("target") == identity and not item.get("auth_retained"):
                    item["auth_retained"] = True
                    atomic_json(path, item)


def enabled(runtime: dict = None) -> bool:
    from _plugin_common import _local_api_url, service_url_is_local
    from config import load_config

    config = load_config()
    if config.get("_forced_backend") == "local":
        return False
    if config.get("_forced_backend") == "cloud":
        return True
    url = (runtime or {"base_url": _local_api_url()}).get("base_url", "")
    return bool(url) and not service_url_is_local(url)


def root() -> Path:
    return Path.home() / ".cognee-plugin" / "claude-code"


def read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def log(event: str, **detail) -> None:
    from _plugin_common import hook_log

    hook_log(event, detail)


def target() -> dict:
    from _env_file import refresh_env_file
    from _plugin_common import _local_api_url, load_cached_agent_key, load_cached_api_key
    from config import load_config

    # The worker outlives any edit of ~/.cognee/.env (a tenant change, a
    # switch to local): the target is whatever the file says now, so the
    # sessions pointed there are served instead of starving behind a worker
    # pinned to the tenant it started with.
    refresh_env_file()
    url = _local_api_url().rstrip("/")
    configured_key = str(load_config().get("api_key") or "")
    if configured_key == load_cached_agent_key(url):
        configured_key = ""  # bootstrap may have installed the effective agent key
    key = (
        configured_key
        or os.environ.get("COGNEE_PRINCIPAL_API_KEY")
        or load_cached_api_key(url)
        or ""
    )
    return {"base_url": url, "principal": hashlib.sha256(key.encode()).hexdigest()}


def ensure_worker() -> None:
    """Re-resolve the installed script every launch; the running worker adopts updates."""
    if os.environ.get("COGNEE_IDLE_DISABLED", "").lower() in {"1", "true", "yes"}:
        return
    state = root()
    state.mkdir(parents=True, exist_ok=True)
    script = str(Path(__file__).resolve())
    atomic_json(state / "cloud-worker-runtime.json", {"script": script, "python": sys.executable})
    from _proc import pid_alive

    pid = read(state / "cloud-worker-pid.json").get("pid", 0)
    if pid and pid_alive(pid):
        return
    # The worker owns a lifetime file lock, so simultaneous spawns are harmless.
    from _logfiles import rotate_if_oversized

    rotate_if_oversized(state / "cloud-worker.log")
    with (state / "cloud-worker.log").open("a", encoding="utf-8") as stream:
        subprocess.Popen(
            [sys.executable, script],
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=stream,
            start_new_session=True,
            close_fds=True,
        )


def _refresh_console_log() -> None:
    """Rotate and reopen the detached worker's inherited stdout/stderr handles."""
    from _logfiles import rotate_if_oversized

    path = root() / "cloud-worker.log"
    sys.stdout.flush()
    sys.stderr.flush()
    rotate_if_oversized(path)
    with path.open("a", encoding="utf-8") as stream:
        os.dup2(stream.fileno(), 1)
        os.dup2(stream.fileno(), 2)


def register_session(bootstrap: dict) -> None:
    key = bootstrap["session_key"]
    path = session_dir(key) / "worker.json"
    with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
        if not acquired:
            raise OSError("cloud session state busy")
        previous = read(path)
        identity = target()
        same = (
            previous.get("target") == identity
            and previous.get("session_id") == bootstrap["session_id"]
        )
        atomic_json(
            path,
            {
                **bootstrap,
                "target": identity,
                "activity_at": time.time(),
                "created_at": time.time(),
                "registered": bool(
                    same and previous.get("registered") and not previous.get("unregistered")
                ),
                "next_attempt": 0,
                "attempts": 0,
            },
        )
    ensure_worker()
    from _session_stats import update

    update(key, metadata={"ended_at": None})


def touch_session() -> None:
    from _plugin_common import get_session_key

    key = get_session_key()
    if not key:
        return
    path = session_dir(key) / "worker.json"
    with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
        if acquired:
            state = read(path)
            if state:
                state["activity_at"] = time.time()
                atomic_json(path, state)
    ensure_worker()


def enqueue(dataset: str, session_id: str, entry: dict, kind: str, *, coding: bool = False) -> Path:
    """Spool one entry for the worker. ``coding`` marks an entry of coding memory
    mode (SDK-1336): it is counted on delivery but requests no every-N improve."""
    from _capture_policy import sanitize
    from _plugin_common import _sanitize_value, get_session_key

    key = get_session_key()
    session_dir(key)  # validate before constructing a filename
    created = time.time()
    item = {
        "dataset": dataset,
        "session_id": session_id,
        "host_key": key,
        "entry": _sanitize_value(sanitize(entry)),
        "kind": kind,
        "target": target(),
        "created_at": created,
        "attempts": 0,
        "next_attempt": 0,
        "ambiguous": False,
        "client_event_id": str(uuid.uuid4()),
    }
    if coding:
        item["coding"] = True
    path = root() / "spool" / f"{time.time_ns():020d}-{key}-{uuid.uuid4().hex}.json"
    atomic_json(path, item)
    log("capture_spooled", session=session_id, kind=kind)
    touch_session()
    return path


def request_improve(dataset: str, session_id: str, reason: str = "stop") -> Path:
    from _env_file import coding_memory_on
    from _plugin_common import get_session_key

    key = get_session_key()
    session_dir(key)
    identity = target()
    token = hashlib.sha256(
        json.dumps([identity, dataset, session_id], sort_keys=True).encode()
    ).hexdigest()
    path = root() / "improve-wanted" / (token + ".json")
    with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
        if not acquired:
            raise OSError("improve request busy")
        old = read(path)
        now = time.time()
        explicit = reason in EXPLICIT_IMPROVES
        atomic_json(
            path,
            {
                "dataset": dataset,
                "session_id": session_id,
                "host_key": key,
                # Of this session: the worker serves every session on the machine.
                "coding": coding_memory_on(),
                "target": identity,
                "reason": (
                    reason
                    if explicit
                    else old.get("reason")
                    if old.get("reason") in EXPLICIT_IMPROVES
                    else reason
                ),
                "generation": uuid.uuid4().hex,
                "created_at": now if explicit else old.get("created_at", now),
                "attempts": 0 if explicit else old.get("attempts", 0),
                "failures": 0 if explicit else old.get("failures", 0),
                "next_attempt": 0 if explicit else old.get("next_attempt", 0),
                "last_error": old.get("last_error", ""),
                "requested_at": now,
            },
        )
    ensure_worker()
    return path


def improve_wait_detail(path: Path, *, now: float = None) -> str:
    item = read(path)
    now = time.time() if now is None else now
    error = str(item.get("last_error") or "pending").replace("\n", " ")[:200]
    remaining = max(0, int(item.get("next_attempt", 0) - now))
    return f"Last result: {error}; next retry in {remaining}s."


def _mark_capture_unsaved(item: dict, *, buffered: bool) -> None:
    """The status row's word for a capture that did not land this pass: queued
    for replay, or dropped for good. Never raises."""
    if not item:
        return
    try:
        from _plugin_common import phase_end

        phase_end("saving", count=0, ok=False, buffered=buffered, session_key=item.get("host_key"))
    except Exception:
        pass


def _expire(path: Path, kind: str) -> None:
    expired = path.parent / "expired"
    expired.mkdir(parents=True, exist_ok=True)
    os.replace(path, expired / path.name)
    log("cloud_work_expired", kind=kind, file=path.name, retention_days=7)


def _retry(path: Path, item: dict, now: float, error: str, *, retry_after=None) -> None:
    item["attempts"] = int(item.get("attempts", 0)) + (retry_after is None)
    delay = (
        retry_after
        if retry_after is not None
        else min(3600, 5 * 2 ** min(item["attempts"] - 1, 10))
    )
    item["next_attempt"] = now + delay
    item["last_error"] = error[:200]
    atomic_json(path, item)
    log("cloud_work_retry", file=path.name, attempts=item["attempts"], error=error[:200])
    _send_failures.append(now)


# Sends that failed since the last server check. A failed send is the worker's
# own evidence that the server may be down, so it makes the next check due.
_send_failures: list = []


def _recorded_ready(record: dict, url: str) -> bool:
    from _plugin_common import _normalize_service_url

    state = str(record.get("state") or ("ready" if record.get("ready_at") else ""))
    marked = _normalize_service_url(str(record.get("base_url") or ""))
    return state == "ready" and marked == _normalize_service_url(url)


def _sessions_on(url: str):
    """``(session_key, target)`` of every registered session that talks to ``url``.

    Matched on the server address alone. A session keeps the target it was
    registered with, so after the key in ``~/.cognee/.env`` is corrected an
    open session still carries the old key's hash while its hooks already send
    the new key: it is still a session of this server.
    """
    from _plugin_common import _normalize_service_url, _session_key_path_safe

    wanted = _normalize_service_url(url)
    for launch in (root() / "sessions").glob("*/worker.json"):
        record = read(launch)
        key = str(record.get("session_key") or "")
        target_ = record.get("target") if isinstance(record.get("target"), dict) else {}
        # A session that cannot hold a record of its own can never show "ready".
        if not _session_key_path_safe(key):
            continue
        if _normalize_service_url(str(target_.get("base_url") or "")) == wanted:
            yield key, target_


def server_check_due(identity: dict, checked: dict, health: str) -> bool:
    """Whether the worker has to ask the server if it is up and accepts the key.

    The check is an authenticated request, and every one wakes the tenant's
    database or keeps it awake (CLO-1811). So a server that is known to be up
    is not asked again: real requests keep that knowledge current, and the
    status line keeps showing the last "ready". The check stays on the
    20-second cadence in every other case, because in Cloud mode the recall
    hook skips on a recorded failure without checking again, and only the
    worker can clear it:

    - the server, the principal key or the key the check is sent with changed,
      or nothing was checked yet;
    - the last check did not answer "ready" (a failure, or no verdict);
    - a send failed since the last check;
    - a session of this server shows anything but "ready" for it (a hook
      recorded a failure, or a new session has no record yet);
    - the shared marker holds a failure that may be this server's. "May be"
      as the recall hook reads it (``same_connection_target``): a failure
      recorded with no address counts, because that hook skips recall on it.
    """
    from _plugin_common import (
        DEFINITIVE_FAILURE_STATES,
        read_connection_state,
        same_connection_target,
        session_connection_state,
    )

    if identity != checked or health != "ready" or _send_failures:
        return True
    url = identity["base_url"]
    shared = read_connection_state()
    if str(shared.get("state") or "") in DEFINITIVE_FAILURE_STATES and same_connection_target(
        url, str(shared.get("base_url") or "")
    ):
        return True
    return any(
        not _recorded_ready(session_connection_state(key), url) for key, _ in _sessions_on(url)
    )


def record_server_verdict(identity: dict, health: str) -> None:
    """Write a fresh answer of the server check into the connection records.

    Only a fresh answer is ever written, never a remembered one: an old "ready"
    must not overwrite a failure that a hook has just recorded. "slow" and
    "unknown" are no verdict and leave every record as it is.

    "ready" and the failures of the server itself go to every session of this
    server. ``auth_failed`` describes the key the worker sent, so it goes only
    to the sessions registered with that key. The shared marker is written in
    every case, also when no session matches: the recall hook skips on a
    failure there, and nothing else would clear it.
    """
    from _plugin_common import (
        DEFINITIVE_FAILURE_STATES,
        set_session_key,
        write_connection_state,
    )

    if health != "ready" and health not in DEFINITIVE_FAILURE_STATES:
        return
    url = identity["base_url"]
    written = False
    for key, session_target in _sessions_on(url):
        if health == "auth_failed" and session_target != identity:
            continue
        set_session_key(key)
        write_connection_state(health, url)
        written = True
    if not written:
        # No session to attribute it to: the shared marker alone.
        inherited = os.environ.pop("COGNEE_SESSION_KEY", None)
        try:
            write_connection_state(health, url)
        finally:
            if inherited is not None:
                os.environ["COGNEE_SESSION_KEY"] = inherited


def drain(send, *, now: float = None, verify=None, prepare=None) -> int:
    """Ordered per session, bounded replay. Keep failures, quarantine malformed/expired events.

    A session waiting on a retry holds back only its own later events; a server-wide
    failure ends the pass; a payload the server will never accept is expired.
    """
    from _capture_policy import allow_tool, capture_enabled, sanitize

    # Do not retry or age out capture data while the credential is paused.
    if auth_paused():
        retain_auth_queue()
        return 0

    now = time.time() if now is None else now
    capturing = capture_enabled()
    deadline = time.monotonic() + 20
    delivered = 0
    identity = target()
    held = set()  # sessions whose earlier event is still pending
    for path in sorted((root() / "spool").glob("*.json")):
        if time.monotonic() >= deadline:
            break
        item = read(path)
        if not item or _expired(item, now, identity):
            _expire(path, "capture")
            _mark_capture_unsaved(item, buffered=False)
            continue
        # With capture off nothing is sent, but old events still age out above.
        if not capturing or item.get("target") != identity:
            continue
        session = item.get("session_id")
        if session in held:
            continue
        if now < item.get("next_attempt", 0):
            held.add(session)
            continue
        was_ambiguous = bool(item.get("ambiguous"))
        try:
            if item.get("kind") == "trace" and not allow_tool(
                item.get("entry", {}).get("origin_function", ""),
                item.get("entry", {}).get("method_params", {}),
            ):
                _expire(path, "capture_disabled_by_policy")
                _mark_capture_unsaved(item, buffered=False)
                continue
            redacted = sanitize(item["entry"])
            if item.get("request") and redacted != item["entry"]:
                # Never change a payload after its event ID may have committed.
                _expire(path, "capture_policy_changed")
                _mark_capture_unsaved(item, buffered=False)
                continue
            item["entry"] = redacted
            item.setdefault("client_event_id", str(uuid.uuid4()))
            if prepare and not item.get("request"):
                item.update(prepare(item))
            already_stored = bool(
                not item.get("idempotent") and item.get("ambiguous") and verify and verify(item)
            )
            if not already_stored:
                # Write before POST: an interrupted worker must verify before replay.
                item["ambiguous"] = True
                atomic_json(path, item)
                result = send(item)
                if not isinstance(result, dict) or not (
                    result.get("entry_id") or result.get("ok") is True
                ):
                    raise RuntimeError("capture response did not confirm acceptance")
                if item.get("idempotent") and (
                    result.get("client_event_id") != item["client_event_id"]
                    or not result.get("entry_id")
                    or not result.get("payload_hash")
                ):
                    raise RuntimeError("capture response did not confirm the event receipt")
            path.unlink()
            delivered += 1
            _after_delivery(item, already_stored)
        except Exception as exc:
            from _api_key_guard import is_rejection

            if is_rejection(exc):
                # A definite rejection did not accept the write. Keep its event
                # ID and payload; do not burn retries. An earlier interrupted
                # attempt may still have committed, even though this one did not.
                item["ambiguous"] = was_ambiguous
                item["auth_retained"] = True
                atomic_json(path, item)
                retain_auth_queue()
                break
            if getattr(exc, "code", None) == 409 and item.get("idempotent"):
                try:
                    conflict = json.loads(exc.read()).get("code") == "capture_payload_conflict"
                except (AttributeError, ValueError, OSError):
                    conflict = False
                if conflict:
                    _expire(path, "capture_payload_conflict")
                    _mark_capture_unsaved(item, buffered=False)
                    continue
            code = getattr(exc, "code", None)
            if code in PERMANENT_REJECTIONS:
                log("cloud_capture_rejected", session=session, status=code)
                _expire(path, "capture_rejected")
                _mark_capture_unsaved(item, buffered=False)
                continue
            if code == 402:
                from _plugin_common import record_payment_required

                record_payment_required("save")
            _retry(path, item, now, type(exc).__name__ + ": " + str(exc)[:160])
            _mark_capture_unsaved(item, buffered=True)
            if not isinstance(code, int) or code >= 500 or code in SERVER_WIDE_FAILURES:
                break
            held.add(session)
    return delivered


def _after_delivery(item: dict, verified: bool) -> None:
    """Bookkeeping for an event the server already holds.

    Runs after the spool file is gone and never raises: a failure here must
    not send the event through the retry path, which would write it back.
    """
    try:
        from _plugin_common import (
            bump_save_counter,
            bump_turn_counter,
            clear_payment_required,
            phase_end,
            set_session_key,
        )

        # The status row: the turn's save landed (the Stop hook only spooled it).
        phase_end("saving", count=1, session_key=item["host_key"])
        # The per-kind counters the next recall reports as "saved last turn".
        # The hooks could only record the spool (``<kind>_buffered``); the
        # delivery is the save, so count it here, the way the direct path does
        # when its POST returns. A qa entry carries the turn's prompt too, which
        # the prompt hook deliberately does not count in cloud mode. Each bump
        # also adds one to the session's aggregate ``saves``.
        set_session_key(item["host_key"])
        kinds = [item["kind"]]
        if (
            item["kind"] == "answer"
            and str((item.get("entry") or {}).get("question") or "").strip()
        ):
            kinds.append("prompt")
        for kind in kinds:
            bump_save_counter(item["session_id"], kind)
        count, every_n = bump_turn_counter(item["session_id"])
        clear_payment_required()
        log(
            "trace_stored" if item["kind"] == "trace" else "stop_stored",
            session=item["session_id"],
            via="cloud_spool",
        )
        if every_n and not item.get("coding"):
            # Same automatic trigger as local mode: every COGNEE_AUTO_IMPROVE_EVERY
            # stored entries, within the per-session cooldown (SDK-1072/1074).
            # Coding memory items still count, but improve only at session end
            # and on the cooldown.
            request_improve(item["dataset"], item["session_id"], f"turn_{count}")
        log(
            "cloud_capture_delivered",
            session=item["session_id"],
            kind=item["kind"],
            verified=verified,
        )
    except Exception as exc:
        log(
            "cloud_delivery_bookkeeping_failed",
            session=item.get("session_id", ""),
            error=type(exc).__name__,
        )


def _queue_needs_worker() -> bool:
    """Whether a queued capture or improve request is one this worker can send.

    Nothing is sendable while the key is refused, and a retained item of another
    principal is never sent (it waits for its own key). Counting those kept the
    worker alive for good once a key was refused.
    """
    folders = [root() / "spool", root() / "improve-wanted"]
    if not any(any(folder.glob("*.json")) for folder in folders):
        return False
    if auth_paused():
        return False
    identity = target()
    for folder in folders:
        for path in folder.glob("*.json"):
            item = read(path)
            if not item.get("auth_retained") or item.get("target") == identity:
                return True
    return False


def has_pending_work(*, now: float = None) -> bool:
    """Queued captures/improves/digest refreshes, or a session active recently."""
    now = time.time() if now is None else now
    state = root()
    if _queue_needs_worker():
        return True
    if any((state / "context-cache").glob("*.wanted.json")):
        return True
    for launch in (state / "sessions").glob("*/worker.json"):
        if now - read(launch).get("activity_at", 0) < IDLE_EXIT_SECONDS:
            return True
    return False


def improve_outcome(result) -> dict:
    """Decode ImproveResult; a successful HTTP submit alone never proves completion."""
    if not isinstance(result, dict) or not result:
        return {"ok": False, "reason": "busy" if result == {} else "unknown_result"}
    stages = result.get("stages")
    if not isinstance(stages, list) or not stages:
        return {"ok": False, "reason": "unsupported_result"}
    stages = stages + [s for run in result.get("rerun_passes", []) for s in run]
    if result.get("status") == "running" or result.get("finished") is False:
        return {"ok": False, "reason": "running"}
    if result.get("error") or any(s.get("status") == "errored" for s in stages):
        return {"ok": False, "reason": "errored"}
    if any(s.get("reason") == "lock_held" for s in stages):
        return {"ok": False, "reason": "busy"}
    if not any(s.get("status") in {"completed", "already_completed"} for s in stages):
        return {"ok": False, "reason": "skipped"}
    if any(s.get("status") not in {"completed", "already_completed", "skipped"} for s in stages):
        return {"ok": False, "reason": "unknown_stage"}
    added = sum(
        max(0, int(stage.get("counts", {}).get("lessons", 0)))
        for stage in stages
        if stage.get("stage") == "extract_agent_context"
    )
    return {"ok": True, "reason": "completed", "distillation_entries": added}


def improve_submit_timeout() -> float:
    from _plugin_common import IMPROVE_SUBMIT_TIMEOUT_DEFAULT_SECONDS, _float_env

    return _float_env("COGNEE_IMPROVE_SUBMIT_TIMEOUT", IMPROVE_SUBMIT_TIMEOUT_DEFAULT_SECONDS)


def _timed_out(exc: BaseException) -> bool:
    reason = getattr(exc, "reason", None)
    return (
        isinstance(exc, TimeoutError)
        or isinstance(reason, TimeoutError)
        or "timed out" in str(exc).lower()
    )


def _throttle(path: Path, item: dict, now: float) -> bool:
    """Apply the local cooldown / backoff / no-new-entries gate to an automatic improve.

    Returns True when the improve must not run now. Explicit requests (session end,
    pre-compact, manual sync, dataset switch) never come here.
    """
    from _plugin_common import improve_cooldown_seconds, improve_throttle_reason, read_improve_state

    why = improve_throttle_reason(item["session_id"])
    if not why:
        return False
    with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
        current = read(path) if acquired else {}
        if current.get("generation") != item.get("generation"):
            return True
        if why == "no_new_entries":
            path.unlink()
        else:
            state = read_improve_state(item["session_id"])
            last = max(
                float(state.get("last_improved_at", 0) or 0),
                float(state.get("last_failed_at", 0) or 0),
            )
            current["next_attempt"] = max(now + 60, last + improve_cooldown_seconds())
            atomic_json(path, current)
    log("auto_improve_throttled", session=item["session_id"], reason=item["reason"], why=why)
    return True


def _nothing_new(path: Path, item: dict) -> bool:
    """Drop a final/pre-compact improve when no entry landed since the last improve."""
    from _plugin_common import read_improve_state, read_turn_count

    try:
        then = int(read_improve_state(item["session_id"]).get("turn_count_at_improve", -1))
    except (TypeError, ValueError):
        then = -1
    if then < 0 or read_turn_count(item["session_id"]) > then:
        return False
    with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
        if not acquired or read(path).get("generation") != item.get("generation"):
            return True  # a newer request decides on the next pass
        path.unlink()
    log(
        "auto_improve_throttled",
        session=item["session_id"],
        reason=item["reason"],
        why="no_new_entries",
    )
    return True


def due_improves(*, now: float = None) -> list:
    """Improve requests ready to submit now, explicit ones first, then oldest.

    Only file work: expires old requests and applies the throttles, so the main
    worker loop can call it every pass without touching the network.
    """
    if auth_paused():
        retain_auth_queue()
        return []
    now = time.time() if now is None else now
    identity = target()
    pending_sessions = {read(p).get("session_id") for p in (root() / "spool").glob("*.json")}
    due = []
    for path in (root() / "improve-wanted").glob("*.json"):
        item = read(path)
        if not item or _expired(item, now, identity):
            _expire(path, "improve")
            continue
        if item.get("target") != identity or now < item.get("next_attempt", 0):
            continue
        if item["session_id"] in pending_sessions:
            continue
        explicit = item["reason"] in EXPLICIT_IMPROVES
        if not explicit and _throttle(path, item, now):
            continue
        if item["reason"] in SKIP_WHEN_NOTHING_NEW and _nothing_new(path, item):
            continue
        due.append((not explicit, item.get("requested_at", 0), path.name, path, item))
    return [(path, item) for *_, path, item in sorted(due)]


def process_improves(improve, *, now: float = None) -> int:
    """Submit at most one improve per pass, explicit requests first.

    A submit can block for the whole submit timeout, so the worker runs each pass
    in a child process (``improve_pass``); one per pass lets a dataset switch go
    ahead of queued automatic work.
    """
    from _plugin_common import record_improve_failure, record_improve_success

    now = time.time() if now is None else now
    due = due_improves(now=now)
    if not due:
        return 0
    path, item = due[0]
    from _plugin_common import read_turn_count

    turns_at_submit = read_turn_count(item["session_id"])
    try:
        outcome = improve_outcome(improve(item))
    except Exception as exc:
        from _api_key_guard import is_rejection

        if is_rejection(exc):
            retain_auth_queue()
            return 0
        outcome = {"ok": False, "reason": _failure_reason(exc)}
    reason = "completed" if outcome.get("ok") else outcome.get("reason", "unconfirmed")
    # Record what the server did whatever happened to the request file meanwhile:
    # a request written while this ran must not look un-throttled and re-submit.
    if outcome.get("ok"):
        from _session_stats import update

        update(
            item["host_key"],
            improves_landed=1,
            distillation_entries=outcome.get("distillation_entries", 0),
        )
        record_improve_success(
            item["session_id"], item["dataset"], item["reason"], turn_count=turns_at_submit
        )
        # "at" is the submit time, so a sync requested after it never counts as done.
        atomic_json(
            session_dir(item["host_key"]) / "last-improve.json",
            {**outcome, "at": now, "session_id": item["session_id"]},
        )
        from _context_cache import request_refresh

        request_refresh(item["dataset"], item["session_id"], item["host_key"])
    else:
        record_improve_failure(item["session_id"], item["dataset"], item["reason"], reason)
    log(
        "improve_fired",
        session=item["session_id"],
        dataset=item["dataset"],
        trigger=item["reason"],
        ok=bool(outcome.get("ok")),
        reason=reason,
    )
    with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
        if not acquired:
            return int(bool(outcome.get("ok")))
        current = read(path)
        if current.get("generation") != item.get("generation"):
            # A newer request decides on its own pass, against the state above.
            return int(bool(outcome.get("ok")))
        if outcome.get("ok"):
            path.unlink()
            return 1
        if reason == "skipped":
            _expire(path, "improve_skipped")  # the server had nothing to do
            return 0
        if reason not in {"busy", "running", "unreachable"}:
            item["failures"] = int(item.get("failures", 0)) + 1
            if item["failures"] >= MAX_IMPROVE_FAILURES:
                _expire(path, "improve_failed")
                return 0
        if reason == "timed out":
            # The server is most likely still running this improve. Resubmitting
            # soon pays for it twice; wait out the cooldown.
            from _plugin_common import improve_cooldown_seconds

            retry_after = max(improve_cooldown_seconds(), improve_submit_timeout())
        else:
            retry_after = 5 if reason in {"busy", "running"} else None
        _retry(path, item, now, reason, retry_after=retry_after)
    return 0


def _failure_reason(exc: BaseException) -> str:
    """A short reason; "unreachable" when the request never reached the server."""
    import urllib.error

    if _timed_out(exc):
        return "timed out"
    code = getattr(exc, "code", None)
    if isinstance(exc, urllib.error.HTTPError):
        return "unreachable" if code in {429, 503} else f"http_{code}"
    if isinstance(exc, (urllib.error.URLError, ConnectionError)):
        return "unreachable"
    return type(exc).__name__


def submit_improve(item: dict):
    """POST one session improve; blocks until the server finishes or the timeout."""
    from _plugin_common import _json_http_request, dataset_id_for, set_session_key, write_fields
    from _project_memory import route

    set_session_key(item["host_key"])
    dataset = route(item["dataset"], item["session_id"])["write"]
    fields = write_fields(dataset_id_for(dataset) or dataset)
    if item.get("coding"):
        fields = {**fields, "distillation_mode": "coding"}
    result = _json_http_request(
        "/api/v1/improve",
        {**fields, "session_ids": [item["session_id"]], "run_in_background": False},
        timeout=improve_submit_timeout(),
    )
    if item.get("coding") and result:
        # The session's project learned in this dataset: later sessions read it too.
        from _coding_lessons import note_learning_dataset

        note_learning_dataset(dataset_id_for(dataset) or dataset)
    return result


IMPROVE_PASS_ARG = "--improve-pass"


def improve_pass(improve=submit_improve) -> int:
    """One improve pass in its own process; the lock allows one pass at a time.

    The OS releases the lock when the process exits, so a crashed pass never
    blocks the next one.
    """
    with file_lock(root() / "improve-pass.lock") as acquired:
        if not acquired:
            return 0
        return process_improves(improve)


def start_improve_pass(*, spawn=None) -> bool:
    """From the main loop: start a pass when work is due and none is running.

    Captures, session registration and digest refreshes keep their 2 s cadence
    while an improve blocks for minutes in the child.
    """
    with file_lock(root() / "improve-pass.lock") as idle:
        if not idle or not due_improves():
            return False
    if spawn is None:
        with (root() / "cloud-worker.log").open("a", encoding="utf-8") as stream:
            subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), IMPROVE_PASS_ARG],
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=stream,
                start_new_session=True,
                close_fds=True,
            )
    else:
        spawn()
    return True


def record_code_settings(state: dict) -> dict:
    """The code-graph settings the session's own SessionStart read.

    The worker serves every terminal and outlives edits of ~/.cognee/.env, so
    its own environment says nothing about this session. A record written
    before sessions carried their settings indexes nothing new ("ask").

    The settings are a snapshot of the session's start. Once its registration
    has had to be retried, time has passed since then, and a standing yes
    (``always``) may have been withdrawn: such a pass indexes nothing new. It
    still refreshes the graphs the user said yes to.
    """
    settings = state.get("code_settings")
    if not isinstance(settings, dict):
        return {"COGNEE_CODE_AUTOINDEX": "ask"}
    settings = {str(name): str(value or "") for name, value in settings.items()}
    deferred = bool(state.get("next_attempt")) or int(state.get("attempts") or 0) > 0
    if deferred:
        from _code_graph import parse_autoindex_mode

        if parse_autoindex_mode(settings.get("COGNEE_CODE_AUTOINDEX")) == "always":
            settings["COGNEE_CODE_AUTOINDEX"] = "ask"
    return settings


def _bootstrap_sessions() -> None:
    from _plugin_common import set_session_key
    from config import load_config

    identity = target()
    for path in (root() / "sessions").glob("*/worker.json"):
        state = read(path)
        if (
            state.get("target") != identity
            or state.get("registered")
            or time.time() - state.get("created_at", time.time()) > MAX_AGE
        ):
            continue
        now = time.time()
        if now < state.get("next_attempt", 0):
            continue
        try:
            set_session_key(state["session_key"])
            # Registration lists the session's dataset, and the server only
            # accepts a connection on a dataset the caller can already read
            # (``PermissionDeniedError`` → 403 otherwise). A fresh session's
            # dataset does not exist until its first capture lands, which is
            # why the first attempt used to fail and only the retry — after the
            # spool had created the dataset as a side effect — went through.
            # Create it first; the POST is idempotent and failures are logged
            # by the helper, so a dataset that truly cannot be created still
            # surfaces in the registration's own error.
            try:
                from _plugin_common import ensure_dataset_via_http

                ensure_dataset_via_http(state["dataset"])
            except Exception as exc:
                log("cloud_dataset_ensure_failed", dataset=state["dataset"], error=str(exc)[:200])
            spec = importlib.util.spec_from_file_location(
                "cloud_session_start", Path(__file__).with_name("session-start.py")
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            result = asyncio.run(
                module._run_heavy(
                    load_config(),
                    state.get("cwd", ""),
                    state["session_id"],
                    state["agent_session_name"],
                    state["session_key"],
                    state["dataset"],
                    managed_endpoint=True,
                    boot_timeout=4,
                    code_settings=record_code_settings(state),
                )
            )
            if not result[2]:
                raise RuntimeError("cloud registration incomplete")
            with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
                if acquired:
                    current = read(path)
                    if current.get("session_id") == state["session_id"]:
                        current["registered"] = True
                        atomic_json(path, current)
        except Exception as exc:
            with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
                if acquired:
                    current = read(path)
                    if current.get("session_id") == state["session_id"]:
                        _retry(path, current, now, type(exc).__name__)


def maintain_sessions() -> None:
    """Finish abandoned launches and recover buffers written by older versions."""
    from _plugin_common import (
        _read_map_record,
        drain_warmup_entries,
        set_session_key,
        unregister_agent_via_http,
    )
    from _proc import pid_alive
    from _session_stats import read as read_stats
    from _session_stats import update

    identity = target()
    for path in (root() / "sessions").glob("*/worker.json"):
        state = read(path)
        if state.get("target") != identity:
            continue
        key = state["session_key"]
        set_session_key(key)
        record = _read_map_record(key)
        sid, dataset = state["session_id"], state["dataset"]
        drain_warmup_entries(dataset, sid, budget_seconds=4)
        ended = read_stats(key).get("ended_at")
        pid = record.get("host_pid", 0)
        if not ended and pid and not pid_alive(pid):
            update(key, metadata={"ended_at": time.time()})
            request_improve(dataset, sid, "final")
            ended = True
        if ended and state.get("registered") and not state.get("unregistered"):
            ok, _ = unregister_agent_via_http(
                agent_session_name=state["agent_session_name"], timeout=4
            )
            if ok:
                with file_lock(path.with_suffix(".lock"), timeout=0.2) as acquired:
                    if acquired:
                        current = read(path)
                        current["unregistered"] = True
                        atomic_json(path, current)


def run() -> None:
    from _plugin_common import (
        _api_key,
        _entry_fingerprint,
        _json_http_request,
        _server_session_fingerprints,
        authed_liveness,
        get_session_detail_via_http,
        prepare_remember_entry_payload,
        refresh_credits,
        require_typed_dataset_id_support,
        set_session_key,
    )

    state = root()
    with file_lock(state / "cloud-worker.lock") as acquired:
        if not acquired:
            return
        atomic_json(state / "cloud-worker-pid.json", {"pid": os.getpid()})
        from _plugin_common import sweep_stale_state

        sweep_stale_state()
        _refresh_console_log()
        last_sweep = time.time()
        last_health = 0.0
        health, checked = "", None
        paused = False
        capture_capability = {"checked_at": 0.0, "target": None, "supported": False}

        def prepare(item):
            set_session_key(item["host_key"])
            current_target = target()
            if (
                capture_capability["target"] != current_target
                or time.monotonic() - capture_capability["checked_at"] > 60
            ):
                health = _json_http_request("/health", method="GET", timeout=4)
                capture_capability.update(
                    checked_at=time.monotonic(),
                    target=current_target,
                    supported="capture_idempotency_v1" in (health or {}).get("capabilities", []),
                )
            # An ambiguous legacy POST cannot acquire a new idempotency key retroactively.
            idempotent = capture_capability["supported"] and not item.get("ambiguous")
            payload = prepare_remember_entry_payload(
                item["dataset"], item["session_id"], item["entry"]
            )
            if idempotent:
                payload["client_event_id"] = item["client_event_id"]
            elif payload.get("dataset_id"):
                require_typed_dataset_id_support()
            return {"request": payload, "idempotent": idempotent}

        def send(item):
            set_session_key(item["host_key"])
            return _json_http_request("/api/v1/remember/entry", item["request"], timeout=10)

        def verify(item):
            set_session_key(item["host_key"])
            detail = get_session_detail_via_http(item["session_id"], timeout=4)
            return bool(
                detail and _entry_fingerprint(item["entry"]) in _server_session_fingerprints(detail)
            )

        while True:
            if not has_pending_work():
                # Nothing queued and no session active for IDLE_EXIT_SECONDS.
                log("cloud_worker_idle_exit")
                (state / "cloud-worker-pid.json").unlink(missing_ok=True)
                return
            desired = read(state / "cloud-worker-runtime.json")
            if desired.get("script") and desired["script"] != str(Path(__file__).resolve()):
                os.execv(desired["python"], [desired["python"], desired["script"]])
            try:
                identity = target()  # refresh edited .env/config before testing the verdict
                if auth_paused():
                    # Mark the queue once per pause, then wait at a slow pace: the
                    # verdict changes only when the configured key does.
                    if not paused:
                        retain_auth_queue()
                        paused = True
                    time.sleep(PAUSED_POLL_SECONDS)
                    continue
                paused = False
                _bootstrap_sessions()
                if time.time() - last_health >= 20:
                    last_health = time.time()
                    if last_health - last_sweep >= 3600:
                        sweep_stale_state()
                        last_sweep = last_health
                    _refresh_console_log()
                    identity = target()
                    url = identity["base_url"]
                    # The key the check is sent with is part of what was checked:
                    # a replaced agent key has to be asked about once.
                    try:
                        credential = hashlib.sha256(_api_key().encode()).hexdigest()
                    except Exception:
                        credential = ""
                    asked = {**identity, "credential": credential}
                    if server_check_due(asked, checked, health):
                        health = authed_liveness(url, timeout=2)
                        checked = asked
                        _send_failures.clear()
                        record_server_verdict(identity, health)
                    refresh_credits()
                    maintain_sessions()
                drain(send, verify=verify, prepare=prepare)
                start_improve_pass()
                from _context_cache import refresh_pending, schedule_active_refreshes

                schedule_active_refreshes()
                refresh_pending()
            except Exception as exc:
                log("cloud_worker_error", error=type(exc).__name__)
            time.sleep(2)


if __name__ == "__main__":
    if IMPROVE_PASS_ARG in sys.argv:
        improve_pass()
    else:
        run()
