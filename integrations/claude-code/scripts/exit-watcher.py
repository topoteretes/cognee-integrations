#!/usr/bin/env python3
"""Run Cognee graph sync after the owning Codex process exits.

Codex CLI currently may not invoke plugin SessionEnd on normal shutdown.
SessionStart launches this watcher with the hook parent PID. The watcher
does nothing while Codex is alive; once that PID disappears, it starts the
normal detached graph sync worker and exits.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import _options
from _logfiles import append_line as _append_log_line
from _proc import child_env
from _proc import pid_alive as _pid_alive
from event_names import event_fields

_PLUGIN_DIR = Path.home() / ".cognee-plugin" / "claude-code"
_EXIT_WATCHERS_DIR = _PLUGIN_DIR / "exit-watchers"
_PIDFILE = _PLUGIN_DIR / "exit-watcher.pid"
_LOGFILE = _PLUGIN_DIR / "exit-watcher.log"
_SYNC_SCRIPT = Path(__file__).with_name("sync-session-to-graph.py")
_DETACHED_SYNC_ARG = "--detached-final"
_POLL_SECONDS = 2.0
_SYNC_START_DELAY = 2.0


def _log(event: str, **detail) -> None:
    try:
        line = {
            "ts": time.time(),
            "pid": os.getpid(),
            "event": event,
            **event_fields(event, "exit-watcher"),
        }
        if detail:
            line["detail"] = detail
        _append_log_line(_LOGFILE, json.dumps(line, default=str))
    except Exception:
        pass


def _owns_pidfile(pidfile: Path) -> bool:
    try:
        return int(pidfile.read_text(encoding="utf-8").strip()) == os.getpid()
    except Exception as exc:
        _log("pidfile_read_failed", pidfile=str(pidfile), error=str(exc)[:200])
        return False


def _spawn_sync(
    session_id: str,
    dataset: str,
    *,
    session_key: str = "",
    agent_session_name: str = "",
    service_url: str = "",
) -> None:
    """Start the final sync. Claude Code has exited by now and its options
    holder with it, so the sync gets this watcher's options on a pipe
    (``_options.handing_over``) instead of looking for a holder."""
    try:
        env = child_env()
        if not os.environ.get("COGNEE_SYNC_START_DELAY", ""):
            env["COGNEE_SYNC_START_DELAY"] = str(_SYNC_START_DELAY)
        env["COGNEE_UNREGISTER_ON_FINISH"] = "1"
        if session_id:
            env["COGNEE_SYNC_SESSION_ID"] = session_id
        if dataset:
            env["COGNEE_SYNC_DATASET"] = dataset
        if session_key:
            env["COGNEE_SESSION_REF"] = session_key
        if agent_session_name:
            env["COGNEE_AGENT_SESSION_NAME"] = agent_session_name
        if service_url:
            env["COGNEE_BASE_URL"] = service_url
        with _options.handing_over() as (handed_fd, handed):
            subprocess.Popen(
                [sys.executable, str(_SYNC_SCRIPT), _DETACHED_SYNC_ARG],
                cwd=os.getcwd(),
                env={**env, **handed_fd},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                **handed,
            )
        _log("exit_sync_deferred", session=session_id, dataset=dataset)
    except Exception as exc:
        _log("exit_sync_detach_failed", error=str(exc)[:300])


# Connection self-heal. Recovery of a red status-line verdict is
# otherwise prompt-driven: once the shared marker says unreachable /
# server_error / not_responding / auth_failed, nothing re-checks it until a
# hook runs, so a server that recovers while the user is idle leaves a stale
# ✕ on the bar for up to the renderer's 30-minute fade. This process lives as
# long as the host session, so it is the right place for a slow background
# re-probe. Credits are deliberately NOT polled here: the balance only moves
# when this session does something, so the hook-time refreshes (prompt start,
# turn end, remember, improve) are the whole cadence and an idle terminal
# makes no billing calls; the renderer shows the reading's age instead.
_CONN_REPROBE_STATES = ("unreachable", "server_error", "not_responding", "auth_failed")
_last_conn_reprobe_at = 0.0


def _conn_reprobe_interval() -> float:
    try:
        return float(os.environ.get("COGNEE_CONN_REPROBE_INTERVAL", "") or 60.0)
    except ValueError:
        return 60.0


def _reprobe_connection(service_url: str, api_key: str = "") -> None:
    """Re-probe a recorded failure state and mark ready if the server is back.

    Contract, in order:
      * Only acts while the shared marker holds a failure state — a healthy or
        absent marker costs one file read and nothing else.
      * Same-base_url guard: the marker is machine-wide (Claude and Codex, local
        and cloud, share it), so a verdict about a different server than this
        session's is not ours to overwrite.
      * Throttled to one probe per interval (default 60s) per watcher process.
      * ONLY a positive "ready" is ever written. Timeouts / unknown are no
        verdict and leave the marker untouched — the re-probe can heal a wrong
        red but can never paint one.
      * auth_failed heals only on an AUTHENTICATED success: /health answering
        200 says nothing about the key. Other failure states heal on either
        probe, with the authed one preferred because it is the stronger signal.
    """
    global _last_conn_reprobe_at
    try:
        from _plugin_common import (
            _local_api_url,
            _normalize_service_url,
            authed_liveness,
            mark_server_ready,
            probe_health,
            read_connection_state,
        )

        marker = read_connection_state()
        state = str(marker.get("state") or "")
        if state not in _CONN_REPROBE_STATES:
            return
        base_url = _normalize_service_url(str(service_url or "") or _local_api_url())
        if not base_url:
            return
        marker_url = _normalize_service_url(str(marker.get("base_url") or ""))
        if marker_url and marker_url != base_url:
            return  # someone else's server
        now = time.time()
        last_seen = max(_last_conn_reprobe_at, float(marker.get("checked_at", 0) or 0))
        if now - last_seen < _conn_reprobe_interval():
            return
        _last_conn_reprobe_at = now

        verdict = authed_liveness(base_url, api_key, timeout=2.0)
        authed = verdict != "unknown"
        if not authed:
            verdict = probe_health(base_url, timeout=2.0)
        if verdict != "ready":
            _log("connection_reprobe_no_heal", state=state, verdict=verdict, base_url=base_url)
            return
        if state == "auth_failed" and not authed:
            # /health is unauthenticated: a 200 cannot clear an auth verdict.
            _log("connection_reprobe_no_heal", state=state, verdict="ready_unauthed")
            return
        mark_server_ready(base_url)
        _log("connection_self_healed", prior=state, base_url=base_url, authed=authed)
    except Exception as exc:
        _log("connection_reprobe_error", error=str(exc)[:200])


def _current_session_key(pidfile: Path) -> str:
    """The key of the session that was open when the host exited, or "".

    SessionStart leaves it next to the pid file on every start, because one
    watcher serves all the sessions of a host process and its own
    ``session_key`` is the first one's."""
    try:
        return pidfile.with_suffix(".session").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return ""


def main() -> None:
    if len(sys.argv) < 2:
        _log("fatal_missing_args")
        return
    try:
        bootstrap = json.loads(sys.argv[1])
    except Exception as exc:
        _log("fatal_bad_args", error=str(exc)[:200])
        return

    parent_pid = int(bootstrap.get("parent_pid") or 0)
    session_id = str(bootstrap.get("session_id") or "")
    dataset = str(bootstrap.get("dataset") or "agent_sessions")
    session_key = str(bootstrap.get("session_key") or "")
    agent_session_name = str(bootstrap.get("agent_session_name") or "")
    service_url = str(bootstrap.get("base_url") or "")
    try:
        from _plugin_common import _api_key_with_source

        api_key = _api_key_with_source(service_url)[0]
    except Exception:
        api_key = ""
    pidfile_raw = str(bootstrap.get("pidfile") or "").strip()
    pidfile = Path(pidfile_raw) if pidfile_raw else _PIDFILE
    if not parent_pid:
        _log("fatal_no_parent_pid", session=session_id, dataset=dataset)
        return

    try:
        _PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
        _EXIT_WATCHERS_DIR.mkdir(parents=True, exist_ok=True)

        if pidfile.exists():
            try:
                existing = int(pidfile.read_text(encoding="utf-8").strip())
                if _pid_alive(existing):
                    _log(
                        "already_running_for_parent",
                        parent_pid=parent_pid,
                        session=session_id,
                        dataset=dataset,
                        pidfile=str(pidfile),
                        existing_pid=existing,
                    )
                    return
            except Exception:
                pass

        pidfile.write_text(str(os.getpid()), encoding="utf-8")
    except Exception as exc:
        _log("pidfile_write_failed", pidfile=str(pidfile), error=str(exc)[:200])
        return

    _log(
        "started",
        parent_pid=parent_pid,
        session=session_id,
        dataset=dataset,
        pidfile=str(pidfile),
    )
    while _owns_pidfile(pidfile) and _pid_alive(parent_pid):
        # Self-heal a stale red connection verdict (throttled internally).
        _reprobe_connection(service_url, api_key)
        time.sleep(_POLL_SECONDS)

    if not _owns_pidfile(pidfile):
        _log("pidfile_replaced", parent_pid=parent_pid, pidfile=str(pidfile))
        return

    # A dataset switch mid-session replaced the session, dataset and connection
    # handle this watcher was spawned with. Re-read the launch record so the
    # final sync targets the live triple (the sync worker itself also covers the
    # retired sessions in the record's ``touched`` list).
    if session_key:
        try:
            from _plugin_common import _read_map_record

            rec = _read_map_record(session_key)
            if rec.get("switched_at"):
                session_id = str(rec.get("session_id") or session_id)
                dataset = str(rec.get("dataset") or dataset)
                agent_session_name = str(rec.get("conn_uuid") or agent_session_name)
                _log("exit_target_switched", session=session_id, dataset=dataset)
        except Exception as exc:
            _log("exit_target_resolve_failed", error=str(exc)[:200])

    _log("parent_exited", parent_pid=parent_pid, session=session_id, dataset=dataset)
    # The host may not have run SessionEnd, the other place the end event is
    # sent from. Both carry the same session token and the totals so far, so a
    # second event does no harm to a reader that takes the latest of a token.
    # It is sent for the session that was open last, not the one that started
    # this watcher.
    try:
        import _telemetry

        _telemetry.session_ended(_current_session_key(pidfile) or session_key)
    except Exception as exc:
        _log("telemetry_send_failed", error=str(exc)[:200])
    _spawn_sync(
        session_id,
        dataset,
        session_key=session_key,
        agent_session_name=agent_session_name,
        service_url=service_url,
    )

    try:
        if _owns_pidfile(pidfile):
            pidfile.unlink()
            pidfile.with_suffix(".session").unlink(missing_ok=True)
    except Exception as exc:
        _log("pidfile_unlink_failed", pidfile=str(pidfile), error=str(exc)[:200])
    _log("exiting", parent_pid=parent_pid, pidfile=str(pidfile))


if __name__ == "__main__":
    main()
