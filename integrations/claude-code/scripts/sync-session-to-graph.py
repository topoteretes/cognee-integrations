#!/usr/bin/env python3
"""Bridge session cache entries into the permanent knowledge graph on session end.

Runs the integration's explicit session bridge:
  1. Persist session Q&A/trace cache into the permanent graph
  2. Sync graph knowledge back into the session cache for recall

Configuration:
    Resolves session identity from Cognee endpoints via API auth.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

# Add scripts dir to path for config/_plugin_common imports
sys.path.insert(0, os.path.dirname(__file__))
from _plugin_common import (
    drain_stop_reason,
    get_session_key,
    hook_log,
    http_api_ready,
    is_observer_child,
    load_resolved,
    phase_begin,
    phase_end,
    resolve_session_key_from_payload,
    resolved_http_endpoint_auth,
    run_session_improve_detailed,
    set_session_key,
    unregister_agent_via_http,
)
from config import get_dataset, get_session_id, load_config

_STATE_DIR = Path.home() / ".cognee-plugin" / "claude-code"
_WATCHER_PID = _STATE_DIR / "watcher.pid"
_WATCHER_STOP = _STATE_DIR / "watcher.stop"
_DETACHED_ARG = "--detached-final"
_SESSION_END_ARG = "--session-end"
#: SessionStart's background worker: deliver the queues ended sessions left.
_STRANDED_ARG = "--deliver-stranded"
#: Set on the final sync that worker runs for one ended session.
_STRANDED_ENV = "COGNEE_SYNC_STRANDED"
_STRANDED_PIDFILE = _STATE_DIR / "stranded-delivery.pid"
_FINAL_SYNC_ONCE_DIR = _STATE_DIR / "final-sync-once"
_FINAL_SYNC_ONCE_TTL_SECONDS = 3600
_DETACHED_RETRIES_DEFAULT = 3
_DETACHED_RETRY_DELAY_DEFAULT = 10.0
_SESSION_END_START_DELAY_DEFAULT = 2.0


def _stop_idle_watcher() -> None:
    """Signal the idle watcher to exit and drop its pidfile.

    Uses both a sentinel file (safe, polled by the watcher) and a
    SIGTERM (fast). Either path is sufficient; both together handle
    the SIGTERM-blocked-during-improve edge case.
    """
    try:
        _WATCHER_STOP.parent.mkdir(parents=True, exist_ok=True)
        _WATCHER_STOP.write_text("stop", encoding="utf-8")
    except Exception as exc:
        hook_log("watcher_stop_write_failed", {"error": str(exc)[:200]})
    if _WATCHER_PID.exists():
        try:
            pid = int(_WATCHER_PID.read_text(encoding="utf-8").strip())
            os.kill(pid, signal.SIGTERM)
        except Exception as exc:
            hook_log("watcher_sigterm_failed", {"error": str(exc)[:200]})


def _spawn_detached_sync() -> bool:
    """Run the expensive sync outside a short hook window."""
    try:
        env = os.environ.copy()
        env.setdefault("COGNEE_SYNC_START_DELAY", str(_SESSION_END_START_DELAY_DEFAULT))
        env["COGNEE_UNREGISTER_ON_FINISH"] = "1"
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), _DETACHED_ARG],
            cwd=os.getcwd(),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except Exception as exc:
        hook_log("sync_detach_failed", {"error": str(exc)[:300]})
        return False


def _final_sync_identity() -> tuple[str, str]:
    """Return the dedupe token for this session end: the session plus how much it stored.

    One exit can start two final-sync workers (the SessionEnd hook and the exit
    watcher); both see the same token, so only one submits. The stored-item
    count makes a later exit after new turns a new token, so resuming a chat
    and leaving it again syncs the new turns instead of being skipped until
    the marker expires (SDK-1071). An exit with nothing new keeps the token and
    is skipped.
    """
    from _plugin_common import get_session_key, read_stored_seq

    session_key = str(os.environ.get("COGNEE_SESSION_KEY", "") or "").strip()
    session_id = str(os.environ.get("COGNEE_SYNC_SESSION_ID", "") or "").strip()
    if session_key:
        token, source = session_key, "COGNEE_SESSION_KEY"
    elif session_id:
        token, source = session_id, "COGNEE_SYNC_SESSION_ID"
    else:
        return "", "missing"
    # The store hooks count under the sanitized session key (see bump_save_counter).
    return f"{token}:{read_stored_seq(get_session_key() or session_id)}", source


#: The marker this worker claimed, released again if every attempt fails.
_CLAIMED_MARKER: Path | None = None
#: Why the last attempt left entries queued (logged once, when the worker gives up).
_LEFT_REASON = ""


def _queued(path: Path) -> tuple[int, float]:
    """Entries queued in one session's replay buffer and when the oldest was queued."""
    from _plugin_common import _BUFFERED_AT_KEY, _load_json_file

    count, oldest = 0, time.time()
    for state in _load_json_file(path).values():
        for entry in (state.get("pending_entries") or []) if isinstance(state, dict) else []:
            count += 1
            try:
                oldest = min(oldest, float(entry[_BUFFERED_AT_KEY]))
            except (KeyError, TypeError, ValueError):
                oldest = min(oldest, path.stat().st_mtime)
    return count, oldest


def _stranded_queues() -> tuple[list[tuple[float, str, int]], dict]:
    """Replay buffers of ended sessions of this server, oldest first, and the rest by reason.

    A session is ended when its launch record's host process is gone. The
    record also names the server the session wrote to: a queue is only ever
    delivered there, so one without a record, or recorded for another server,
    stays queued (and counted in the prompt header's "awaiting replay").
    """
    from _plugin_common import (
        _BRIDGE_DIR,
        _live_launch_records,
        _local_api_url,
        _read_map_record,
        _url_identity,
    )

    live = {str(rec.get("host_key") or "") for rec in _live_launch_records()}
    live.add(get_session_key())
    server = _url_identity(_local_api_url())
    queues: list[tuple[float, str, int]] = []
    skipped: dict = {}
    for path in _BRIDGE_DIR.glob("*.json"):
        count, oldest = _queued(path)
        if not count:
            continue
        key = path.stem
        if key in live:
            why = "session_live"
        elif not (rec := _read_map_record(key)):
            why = "no_launch_record"
        elif not rec.get("base_url") or _url_identity(str(rec["base_url"])) != server:
            why = "other_server"
        else:
            queues.append((oldest, key, count))
            continue
        skipped[why] = skipped.get(why, 0) + count
    return sorted(queues), skipped


def _claim_stranded_delivery() -> bool:
    """One stranded-delivery worker per machine: two would write side by side."""
    from _proc import pid_alive

    try:
        if pid_alive(int(_STRANDED_PIDFILE.read_text(encoding="utf-8").strip())):
            return False
    except (OSError, ValueError):
        pass
    _STRANDED_PIDFILE.parent.mkdir(parents=True, exist_ok=True)
    _STRANDED_PIDFILE.write_text(str(os.getpid()), encoding="utf-8")
    return True


def _deliver_stranded() -> None:
    """Deliver the queues ended sessions left behind, then the improve each is owed.

    One session at a time, oldest first: each runs the same final sync its own
    exit ran (drain, then one improve), as a child that is waited for, so there
    is never more than one writer. The session's once-marker makes a session
    whose own final sync is still running a skip, not a second worker.
    """
    from _capture_policy import capture_enabled
    from _cloud_worker import enabled as cloud_enabled
    from _plugin_common import _backend_reachable, _local_api_url

    if cloud_enabled() or not capture_enabled() or not _claim_stranded_delivery():
        return
    try:
        queues, skipped = _stranded_queues()
        if not queues and not skipped:
            return
        hook_log(
            "stranded_queues",
            {
                "sessions": len(queues),
                "entries": sum(count for _, _, count in queues),
                "skipped": skipped,
            },
        )
        for index, (_, key, _count) in enumerate(queues):
            if not _backend_reachable(_local_api_url()):
                hook_log(
                    "stranded_delivery_stopped",
                    {
                        "sessions": len(queues) - index,
                        "left": sum(count for _, _, count in queues[index:]),
                        "reason": "unreachable",
                    },
                )
                return
            env = os.environ.copy()
            for name in (
                "COGNEE_SYNC_SESSION_ID",
                "COGNEE_SYNC_DATASET",
                "COGNEE_AGENT_SESSION_NAME",
                "COGNEE_UNREGISTER_ON_FINISH",
            ):
                env.pop(name, None)
            env.update({"COGNEE_SESSION_KEY": key, "COGNEE_SYNC_START_DELAY": "0"})
            env[_STRANDED_ENV] = "1"
            subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), _DETACHED_ARG],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    finally:
        try:
            _STRANDED_PIDFILE.unlink()
        except OSError:
            pass


def _claim_final_sync_once() -> bool:
    """Allow exactly one detached final sync worker per session."""
    _prune_final_sync_markers()

    token, source = _final_sync_identity()
    if not token:
        # No stable identity available; do not risk skipping final sync.
        hook_log("final_sync_once_no_token", {"source": source})
        return True

    digest = hashlib.sha1(token.encode("utf-8")).hexdigest()
    marker = _FINAL_SYNC_ONCE_DIR / f"{digest}.done"
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token)
        hook_log("final_sync_once_claimed", {"source": source, "marker": str(marker)})
        global _CLAIMED_MARKER
        _CLAIMED_MARKER = marker
        return True
    except FileExistsError:
        hook_log("final_sync_once_already_claimed", {"source": source, "marker": str(marker)})
        return False
    except Exception as exc:
        # On marker failure, prefer proceeding to avoid data loss.
        hook_log("final_sync_once_claim_failed", {"source": source, "error": str(exc)[:200]})
        return True


def _prune_final_sync_markers() -> None:
    """Delete stale detached-sync dedupe markers older than configured TTL."""
    try:
        if not _FINAL_SYNC_ONCE_DIR.exists():
            return
        now = time.time()
        removed = 0
        for path in _FINAL_SYNC_ONCE_DIR.glob("*.done"):
            try:
                age = now - path.stat().st_mtime
                if age > _FINAL_SYNC_ONCE_TTL_SECONDS:
                    path.unlink()
                    removed += 1
            except FileNotFoundError:
                continue
            except Exception:
                continue
        if removed:
            hook_log(
                "final_sync_once_pruned",
                {"removed": removed, "ttl_seconds": _FINAL_SYNC_ONCE_TTL_SECONDS},
            )
    except Exception as exc:
        hook_log("final_sync_once_prune_failed", {"error": str(exc)[:200]})


def _is_session_end_payload(payload_raw: str) -> bool:
    """Return True only for an actual SessionEnd hook payload."""
    if not payload_raw.strip():
        return False
    try:
        payload = json.loads(payload_raw)
    except json.JSONDecodeError:
        return False

    def _contains_session_end(value) -> bool:
        if isinstance(value, dict):
            return any(_contains_session_end(item) for item in value.values())
        if isinstance(value, list):
            return any(_contains_session_end(item) for item in value)
        if isinstance(value, str):
            return value == "SessionEnd" or value.endswith(".SessionEnd")
        return False

    event = (
        payload.get("hook_event_name")
        or payload.get("hookEventName")
        or payload.get("event")
        or payload.get("hook")
    )
    return event == "SessionEnd" or _contains_session_end(payload)


def _load_resolved() -> tuple:
    """
    Load session ID, dataset, user ID,
    agent session name, registration marker, and API key marker.
    """
    session_key = set_session_key(get_session_key())
    env_session_id = str(os.environ.get("COGNEE_SYNC_SESSION_ID", "") or "").strip()
    env_dataset = str(os.environ.get("COGNEE_SYNC_DATASET", "") or "").strip()
    env_agent_session_name = str(os.environ.get("COGNEE_AGENT_SESSION_NAME", "") or "").strip()
    env_api_key = str(os.environ.get("COGNEE_API_KEY", "") or "").strip()
    env_service_url = str(os.environ.get("COGNEE_BASE_URL", "") or "").strip()
    resolved_service_url, resolved_api_key = resolved_http_endpoint_auth()
    env_api_key = env_api_key or resolved_api_key
    env_service_url = env_service_url or resolved_service_url

    if not session_key:
        hook_log("sync_missing_session_key")
    data = load_resolved(session_key=session_key)
    if data:
        service_url = env_service_url or str(data.get("base_url", "") or "").strip()
        if service_url:
            os.environ["COGNEE_BASE_URL"] = service_url
        if data.get("user_id"):
            os.environ["COGNEE_USER_ID"] = str(data.get("user_id"))
        return (
            env_session_id or data.get("session_id", ""),
            # load_resolved() carries no dataset key, so without the env
            # override (only the exit watcher sets it) this must fall back to
            # config, or the SessionEnd worker syncs with an empty dataset.
            env_dataset or data.get("dataset", "") or get_dataset(load_config()),
            data.get("user_id", ""),
            env_agent_session_name or data.get("agent_session_name", ""),
            bool(data.get("registered", False)),
            bool(env_api_key or data.get("api_key", "")),
            session_key,
        )

    config = load_config()
    fallback_session_id = get_session_id(config)
    fallback_agent_session_name = session_key or ""
    if env_service_url:
        os.environ["COGNEE_BASE_URL"] = env_service_url
    return (
        env_session_id or fallback_session_id,
        env_dataset or get_dataset(config),
        "",
        env_agent_session_name or fallback_agent_session_name,
        False,
        bool(env_api_key),
        session_key,
    )


def _sync_targets(
    session_id: str, dataset: str, session_key: str, include_touched: bool
) -> list[tuple[str, str]]:
    """(session_id, dataset) pairs to bridge, current pair last.

    A launch that switched datasets has retired sessions in its record's
    ``touched`` list. The final sync covers them too — a write that raced the
    switch (landing in the old session after its switch-time sync) is otherwise
    lost. Re-bridging an already-synced pair is cheap: the bridge state is keyed
    by (dataset, session) and the server's improve is idempotent per session.
    """
    pairs: list[tuple[str, str]] = []
    if include_touched and session_key:
        try:
            from _plugin_common import touched_pairs

            for entry in touched_pairs(session_key):
                pair = (str(entry.get("session_id") or ""), str(entry.get("dataset") or ""))
                if pair[0] and pair[1] and pair not in pairs:
                    pairs.append(pair)
        except Exception as exc:
            hook_log("sync_touched_pairs_failed", {"error": str(exc)[:200]})
    current = (session_id, dataset)
    if session_id:
        pairs = [p for p in pairs if p != current] + [current]
    return pairs


def _unregister_handles(session_key: str, agent_session_name: str) -> list[str]:
    """Connection handles to release at the end: the live one plus any retired
    by a switch (the switch unregisters those itself; this is the safety net)."""
    handles: list[str] = []
    if session_key:
        try:
            from _plugin_common import touched_pairs

            for entry in touched_pairs(session_key):
                cu = str(entry.get("conn_uuid") or "").strip()
                if cu and cu not in handles:
                    handles.append(cu)
        except Exception as exc:
            hook_log("sync_touched_handles_failed", {"error": str(exc)[:200]})
    live = str(agent_session_name or "").strip()
    if live:
        handles = [h for h in handles if h != live] + [live]
    return handles


async def _sync(
    stop_watcher: bool,
    unregister_on_finish: bool = False,
    strict: bool = False,
    include_touched: bool = False,
    trigger: str = "",
):
    global _LEFT_REASON
    session_id, dataset, user_id, agent_session_name, was_registered, has_api_key, session_key = (
        _load_resolved()
    )
    targets = _sync_targets(session_id, dataset, session_key, include_touched)
    phase_begin("syncing", session_key=session_key)
    hook_log(
        "sync_start",
        {
            "session": session_id,
            "targets": [f"{ds}:{sid}" for sid, ds in targets],
            "dataset": dataset,
            "user_id": user_id,
            "stop_watcher": stop_watcher,
        },
    )

    ok = False
    try:
        if stop_watcher:
            _stop_idle_watcher()
            hook_log("sync_stopped_watcher", {"session": session_id, "dataset": dataset})

        if not targets:
            hook_log("sync_no_target_sessions", {"dataset": dataset})
            ok = True  # nothing to sync is not a failed sync
            return

        if not http_api_ready():
            # No server auth resolved: there is nothing to submit the improve to.
            # Surface it loudly on the strict (final) path so the detached worker
            # retries instead of silently reporting success.
            hook_log("sync_skipped_no_auth", {"session": session_id, "dataset": dataset})
            print("cognee-sync: skipped, no server credentials resolved", file=sys.stderr)
            if strict:
                raise RuntimeError("no server credentials resolved")
            return

        incomplete: list[str] = []
        # The final (strict) sync must always run; a manual /cognee-sync too.
        # Only the auto trigger honours the improve cooldown/backoff.
        trigger = trigger or ("final" if strict else "manual")
        for sid, ds in targets:
            outcome = run_session_improve_detailed(ds, sid, trigger=trigger)
            wrote = bool(outcome.get("ok"))
            why = str(outcome.get("reason") or "")
            if not wrote:
                _LEFT_REASON = drain_stop_reason() or why
            if why == "busy":
                # Another improve of this session is in flight server-side (an
                # auto improve, or a second final worker). It persists
                # everything above the session watermark, and re-submitting
                # would only be recorded as one more improve operation — so a
                # busy answer is deferred, never retried.
                hook_log("sync_bridge_deferred_busy", {"session": sid, "dataset": ds})
            elif not wrote:
                incomplete.append(f"{ds}:{sid}")
            hook_log(
                "sync_bridge_done",
                {
                    "session": sid,
                    "dataset": ds,
                    "via": "http_improve",
                    "wrote": wrote,
                    "reason": why,
                    "error": str(outcome.get("error") or "")[:120],
                },
            )
            print(
                f"cognee-sync: dataset={ds} session={sid} via=http_improve wrote={wrote}"
                + (f" reason={why}" if why else ""),
                file=sys.stderr,
            )
        if strict and incomplete:
            # The detached final worker retries on exceptions only. This is the
            # session's LAST sync — an incomplete one (transport failure, timed
            # out submit, undelivered warmup entries) must re-drive the whole
            # drain+improve, not silently report success. A busy answer is not
            # in this list on purpose.
            raise RuntimeError(f"final session sync incomplete for: {', '.join(incomplete)}")
        ok = not incomplete
    finally:
        # ``ok`` is still False after a raise above: the row then says the
        # sync failed instead of ticking it.
        phase_end("syncing", session_key=session_key, ok=ok)
        if unregister_on_finish:
            if not (was_registered or has_api_key):
                hook_log(
                    "agent_unregister_skipped_no_auth",
                    {"session": session_id, "dataset": dataset},
                )
            else:
                handles = _unregister_handles(
                    session_key, str(agent_session_name or session_key or "").strip()
                )
                if not handles:
                    hook_log(
                        "agent_unregister_skipped_no_session_name",
                        {"session": session_id, "dataset": dataset},
                    )
                for unregister_name in handles:
                    ok, active = unregister_agent_via_http(agent_session_name=unregister_name)
                    hook_log(
                        "agent_unregister_result",
                        {
                            "session": session_id,
                            "dataset": dataset,
                            "agent_session_name": unregister_name,
                            "ok": ok,
                            "active_agents": active,
                            "cached_registered": was_registered,
                        },
                    )


def _payload_keys(payload_raw: str) -> list:
    try:
        payload = json.loads(payload_raw) if payload_raw.strip() else {}
    except json.JSONDecodeError:
        return []
    return sorted(str(key) for key in payload)[:20] if isinstance(payload, dict) else []


def _coding_flush(payload_raw: str) -> None:
    """Coding memory (SDK-1336): queue what the last Stop did not send.

    Only queues (file I/O): the final sync below drains the queue before its
    improve, so the session's last request is in the improve that ends it.
    """
    try:
        import _coding_memory

        if not _coding_memory.enabled():
            return
        payload = json.loads(payload_raw)
        if isinstance(payload, dict):
            _coding_memory.capture(payload, final=True)
    except Exception as exc:
        hook_log("coding_session_end_flush_failed", {"error": str(exc)[:200]})


def main():
    if is_observer_child():
        return
    if _STRANDED_ARG in sys.argv:
        _deliver_stranded()
        return
    detached_final = _DETACHED_ARG in sys.argv
    forced_session_end = _SESSION_END_ARG in sys.argv
    payload_raw = "" if detached_final else sys.stdin.read()
    if not detached_final and payload_raw.strip():
        try:
            payload = json.loads(payload_raw)
        except json.JSONDecodeError:
            payload = {}
        session_key_candidate, session_key_source = resolve_session_key_from_payload(payload)
        if session_key_candidate:
            set_session_key(session_key_candidate)
        hook_log("sync_session_key", {"source": session_key_source, "value": session_key_candidate})
    is_session_end = forced_session_end or _is_session_end_payload(payload_raw)
    hook_log(
        "sync_payload",
        {
            "is_session_end": is_session_end,
            "detached_final": detached_final,
            "forced_session_end": forced_session_end,
            # Names and size only: a payload may carry prompt text.
            "payload_keys": _payload_keys(payload_raw),
            "payload_bytes": len(payload_raw.encode("utf-8", "replace")),
        },
    )

    if is_session_end and not detached_final and payload_raw.strip():
        _coding_flush(payload_raw)
    if is_session_end and not detached_final:
        import _telemetry
        from _plugin_common import get_session_key as telemetry_session_key

        _telemetry.session_ended(telemetry_session_key())

    from _cloud_worker import enabled as cloud_enabled
    from _cloud_worker import request_improve

    if cloud_enabled():
        from _plugin_common import get_session_key, load_resolved, touched_pairs
        from _session_stats import update as update_stats

        resolved = load_resolved(identity=False)
        key = get_session_key()
        pairs = [
            (
                os.environ.get("COGNEE_SYNC_SESSION_ID") or resolved.get("session_id"),
                os.environ.get("COGNEE_SYNC_DATASET") or resolved.get("dataset"),
            )
        ]
        if is_session_end or detached_final:
            pairs.extend((p["session_id"], p["dataset"]) for p in touched_pairs(key))
            update_stats(key, metadata={"ended_at": time.time()})
        # Queued for the cloud worker, never waited on: a /cognee-sync or a
        # dataset switch returns at once, and the worker submits the improve
        # in its own time (retrying with backoff).
        for sid, dataset in pairs:
            if sid and dataset:
                request_improve(
                    dataset, sid, "final" if is_session_end or detached_final else "manual"
                )
        return

    if detached_final:
        delay_raw = os.environ.get("COGNEE_SYNC_START_DELAY", "")
        try:
            delay = float(delay_raw) if delay_raw else 0.0
        except ValueError:
            delay = 0.0
        if delay > 0:
            hook_log("sync_start_delayed", {"seconds": delay})
            time.sleep(delay)
        if not _claim_final_sync_once():
            hook_log("sync_detached_skipped_duplicate")
            return

    unregister_on_finish = detached_final and os.environ.get(
        "COGNEE_UNREGISTER_ON_FINISH", ""
    ).lower() in ("1", "true", "yes")

    # Only a true SessionEnd should stop the watcher. Manual syncs and
    # slash-command invocations happen mid-session, and killing the watcher
    # there prevents later idle persistence.
    if is_session_end:
        from _plugin_common import get_session_key
        from _session_stats import update as update_stats

        update_stats(get_session_key(), metadata={"ended_at": time.time()})
        _stop_idle_watcher()
        spawned = _spawn_detached_sync()
        hook_log("sync_deferred_to_shutdown_worker", {"spawned": spawned})
        return

    attempts = 1
    retry_delay = 0.0
    if detached_final:
        attempts = int(os.environ.get("COGNEE_SYNC_RETRIES", str(_DETACHED_RETRIES_DEFAULT)))
        retry_delay = float(
            os.environ.get("COGNEE_SYNC_RETRY_DELAY", str(_DETACHED_RETRY_DELAY_DEFAULT))
        )

    last_error: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            asyncio.run(
                _sync(
                    stop_watcher=False,
                    unregister_on_finish=unregister_on_finish,
                    # The detached-final run is the session's last sync: an
                    # incomplete result raises so this loop retries it.
                    strict=detached_final,
                    # ...and it covers every session this launch touched (a
                    # dataset switch retires sessions mid-launch).
                    include_touched=detached_final,
                    trigger="replay" if os.environ.get(_STRANDED_ENV) else "",
                )
            )
            return
        except Exception as exc:
            last_error = exc
            # Non-fatal: session sync failure should not crash Codex.
            hook_log(
                "sync_failed",
                {"attempt": attempt, "attempts": attempts, "error": str(exc)[:300]},
            )
            print(f"cognee-sync: failed ({exc})", file=sys.stderr)
            if attempt < attempts:
                hook_log("sync_retry_scheduled", {"attempt": attempt + 1, "delay": retry_delay})
                time.sleep(retry_delay)
    if detached_final and last_error is not None:
        from _plugin_common import _bridge_file, get_session_key

        left, _ = _queued(_bridge_file())
        if left:
            # The one line that says a session's entries are still queued and
            # why; the next session start picks the queue up again.
            hook_log(
                "delivery_gave_up",
                {
                    "session": get_session_key(),
                    "left": left,
                    "reason": _LEFT_REASON or str(last_error)[:120],
                },
            )
    if detached_final and last_error is not None and _CLAIMED_MARKER is not None:
        # Every attempt failed: drop the claim so the next exit of this session
        # tries again instead of being skipped as already synced.
        try:
            _CLAIMED_MARKER.unlink()
            hook_log("final_sync_once_released", {"marker": str(_CLAIMED_MARKER)})
        except OSError:
            pass


if __name__ == "__main__":
    main()
