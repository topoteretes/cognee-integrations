#!/usr/bin/env python3
"""Store the user's prompt until Codex Stop provides the assistant answer.

Runs async on the UserPromptSubmit hook so it doesn't block the
parallel context-lookup hook. Unlike the Claude integration, Codex keeps
the prompt pending and writes a single paired QAEntry on Stop.

Configuration:
    Resolves session state via Cognee HTTP endpoints.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

# Add scripts dir to path for helper imports
sys.path.insert(0, os.path.dirname(__file__))
from _cloud_worker import enabled as cloud_enabled
from _logfiles import rotate_if_oversized as _rotate_log_if_oversized
from _plugin_common import (
    bump_save_counter,
    drain_warmup_entries,
    get_session_key,
    hook_log,
    is_observer_child,
    load_resolved,
    notify,
    quiet_hook_output,
    refresh_credits,
    remember_pending_prompt,
    resolve_runtime_mode,
    resolve_session_key_from_payload,
    server_usable,
    service_url_is_local,
    set_session_key,
    touch_activity,
)
from _proc import pid_alive
from config import coding_memory_enabled, get_dataset, get_session_id, load_config

MAX_TEXT = 4000
_STATE_DIR = Path.home() / ".cognee-plugin" / "claude-code"
_WATCHER_PID = _STATE_DIR / "watcher.pid"
_WATCHER_STOP = _STATE_DIR / "watcher.stop"
_WATCHER_SCRIPT = Path(__file__).with_name("idle-watcher.py")


def _load_session() -> tuple[str, str]:
    """The session id and the dataset, from local state: no request to the server."""
    resolved = load_resolved(identity=False)
    session_id = resolved.get("session_id", "")
    dataset = resolved.get("dataset", "")
    if not session_id or not dataset:
        config = load_config()
        session_id = session_id or get_session_id(config)
        dataset = dataset or get_dataset(config)
    return session_id, dataset


_identity_answer: dict = {}


def _identity() -> dict:
    """This connection's ``user_id`` and ``tenant_id``, asked of the server once.

    The lookup (``load_resolved``: connections/me, then users/me) waits up to 15 s
    and 10 s per request, and a busy local server took 6 to 25 s to answer it on
    every prompt. So only the step that uses an answer asks: a watcher being
    started (``user_id``), the credits of a remote server (``tenant_id``).
    """
    if not _identity_answer:
        resolved = load_resolved()
        _identity_answer["user_id"] = resolved.get("user_id", "")
        _identity_answer["tenant_id"] = resolved.get("tenant_id", "")
    return _identity_answer


def _watcher_alive() -> bool:
    if not _WATCHER_PID.exists():
        return False
    try:
        pid = int(_WATCHER_PID.read_text(encoding="utf-8").strip())
    except Exception as exc:
        hook_log("prompt_watcher_alive_check_failed", {"error": str(exc)[:200]})
        return False
    return pid_alive(pid)


def _ensure_idle_watcher(session_id: str, dataset: str, config: dict) -> None:
    """Start the idle watcher on a new prompt if none is running.

    In cloud mode the per-user cloud worker replaces it; the prompt only marks
    the session active for that worker.
    """
    if cloud_enabled():
        from _cloud_worker import touch_session

        touch_session()
        return
    if os.environ.get("COGNEE_IDLE_DISABLED", "").lower() in ("1", "true", "yes"):
        return
    if not session_id or _watcher_alive():
        return

    try:
        if _WATCHER_STOP.exists():
            _WATCHER_STOP.unlink()
    except Exception as exc:
        hook_log("prompt_watcher_stop_unlink_failed", {"error": str(exc)[:200]})

    bootstrap = {
        "session_id": session_id,
        "dataset": dataset,
        "user_id": _identity()["user_id"],
        "session_key": os.environ.get("COGNEE_SESSION_KEY", ""),
        "config": {
            "base_url": config.get("base_url", ""),
            "llm_model": config.get("llm_model", ""),
            "dataset": dataset,
        },
    }

    log_path = _STATE_DIR / "watcher.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _rotate_log_if_oversized(log_path)  # the child writes it; cap it at handover
        log_fh = log_path.open("a", encoding="utf-8")
    except Exception as exc:
        hook_log("prompt_watcher_log_open_failed", {"error": str(exc)[:200]})
        log_fh = subprocess.DEVNULL

    try:
        env = os.environ.copy()
        subprocess.Popen(
            [sys.executable, str(_WATCHER_SCRIPT), json.dumps(bootstrap)],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        hook_log("idle_watcher_restarted", {"session": session_id, "dataset": dataset})
    except Exception as exc:
        hook_log("idle_watcher_restart_failed", {"error": str(exc)[:200]})


def _prompt_context(payload: dict) -> str:
    context = {
        "cwd": payload.get("cwd"),
        "model": payload.get("model"),
        "turn_id": payload.get("turn_id"),
        "transcript_path": payload.get("transcript_path"),
    }
    return json.dumps({k: v for k, v in context.items() if v}, default=str)


async def _store(prompt: str, payload: dict):
    from _capture_policy import capture_enabled, sanitize

    if not capture_enabled():
        return
    prompt = sanitize(prompt)
    payload = sanitize(payload)
    session_id, dataset = _load_session()
    if not session_id:
        hook_log("no_session_id", {"event": "prompt"})
        return

    config = load_config()
    touch_activity()

    runtime = resolve_runtime_mode()
    hook_log(
        "mode_decision",
        {
            "hook": "store-user-prompt",
            "mode": runtime["mode"],
            "base_url": runtime.get("base_url", ""),
            "url_source": runtime.get("url_source", ""),
            "key_source": runtime.get("key_source", ""),
            "api_key_present": runtime.get("api_key_present", False),
        },
    )

    # Round-trip through utf-8 with errors="replace": prompts pasted from
    # transcripts can carry lone surrogates, and one stored surrogate 500s
    # the session-detail endpoint and wedges the improve pipeline server-side.
    safe_prompt = prompt[:MAX_TEXT].encode("utf-8", errors="replace").decode("utf-8")
    if not coding_memory_enabled():
        # Coding memory keeps the request in its own state (session-context-lookup
        # records it synchronously); nothing would pop a pending prompt.
        remember_pending_prompt(
            session_id,
            safe_prompt,
            turn_id=str(payload.get("turn_id") or ""),
            context=_prompt_context(payload),
        )
    hook_log("prompt_pending", {"chars": len(prompt), "turn_id": payload.get("turn_id")})
    notify(f"user prompt pending ({len(prompt)} chars)")
    # After the pending prompt: starting a watcher asks the server who the user is,
    # and nothing above may wait for that answer.
    _ensure_idle_watcher(session_id, dataset, config)
    if cloud_enabled(runtime):
        # A pending prompt is durable locally, but is not a server save yet.
        return
    bump_save_counter(session_id, "prompt")

    # Replay any warmup-buffered entries. This hook is the async sibling of
    # session-context-lookup on the same UserPromptSubmit event — identical
    # trigger point, but nothing waits on it, so the drain (N sequential
    # /remember/entry calls) can no longer stall the prompt (#298). It runs
    # LAST so a mid-drain kill cannot cost the fast bookkeeping above; the
    # drain itself is a cheap no-op on an empty buffer, preserves the
    # unreplayed tail on failure, and is single-flighted by its own lock
    # against the improve/SessionEnd paths that also drain.
    if server_usable(runtime.get("base_url", "")):
        try:
            drain_warmup_entries(dataset, session_id)
        except Exception as exc:
            hook_log("warmup_drain_failed", {"error": str(exc)[:200]})
        # Status-line credits: unlabeled refresh at turn START. This reading
        # is the baseline the Stop-time refresh (credits-refresh.py) diffs
        # against to attribute the finished turn's cost — labeling it here
        # would misattribute the PREVIOUS turn's tail as this turn's recall.
        # tenant_id (from this turn's connections/me lookup) binds the marker
        # entry to our tenant, so the tenantless Stop-hook refresh can find it
        # by base_url. Never raises; no-ops on a local server, which is therefore
        # not asked for the tenant.
        if not service_url_is_local():
            refresh_credits(tenant_id=_identity()["tenant_id"])


def main():
    if is_observer_child():
        return
    payload_raw = sys.stdin.read()
    if not payload_raw.strip():
        return

    try:
        payload = json.loads(payload_raw)
    except json.JSONDecodeError:
        hook_log("invalid_payload_json", {"event": "prompt"})
        return

    session_key_candidate, session_key_source = resolve_session_key_from_payload(payload)
    if session_key_candidate:
        set_session_key(session_key_candidate)
    hook_log("prompt_session_key", {"source": session_key_source, "value": session_key_candidate})
    if not get_session_key():
        hook_log("prompt_missing_session_key")
        return

    prompt = payload.get("prompt", "")
    if not prompt or len(prompt) < 5:
        return

    try:
        with quiet_hook_output("store-user-prompt"):
            asyncio.run(_store(prompt, payload))
    except Exception as exc:
        hook_log("prompt_run_exception", {"error": str(exc)[:200]})


if __name__ == "__main__":
    main()
