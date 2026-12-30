#!/usr/bin/env python3
"""Move this launch to another Cognee dataset (``/cognee-memory:cognee-switch-datasets``).

A Cognee session never spans two datasets, so a switch is: hand the current
session to a background sync into its dataset, register a NEW session bound to
the new dataset, retire the old one, and repoint every hook at the new triple.
The switch never waits for that sync: in cloud mode it is an improve request the
cloud worker submits in its own time, locally a detached sync process. The
retired session stays in the launch record's ``touched`` list, so the final sync
at session end bridges it again if this one never lands.

Usage:
    switch-dataset.py --list [--json]          # datasets you can switch to
    switch-dataset.py <dataset-name> [--json]
    switch-dataset.py auto [--json]            # let routing pick the dataset for recall
    switch-dataset.py pin [--json]             # pin recall to the active dataset

Recall is "auto" by default: graph recall names no dataset and the server routes
it (a cognee 1.6.6 server picks the best-matching dataset(s); an older one
searches every readable dataset). COGNEE_PLUGIN_RECALL_MODE=pinned (exported or
in ~/.cognee/.env) starts every session pinned to its dataset instead. The
session's own choice wins over that setting: switching to a dataset, or ``pin``
(also what picking the active dataset by name does), pins recall to the active
dataset; ``auto`` unpins it. Neither ``pin`` nor ``auto`` starts a new session
or moves saves, which always go to the active dataset. "auto" is reserved: no
dataset can be named so.

A dataset that holds the code graph of an indexed repository is not a place for a
session: its saves and lessons would land beside the graph. ``--list`` leaves
such datasets out (``hidden_code`` counts them) and a switch to one is refused
(exit 6). The dataset the session is already on is always listed.

``--list --json`` reports ``recall`` ("auto" or "pinned") as in effect and, when
pinned, ``reason``: ``dataset_picked``, ``configured_pin`` or
``read_dataset_ids``. Every successful result, ``--list`` included, carries
``message``: one or two plain sentences for the user, the same text the
non-JSON output prints.

Runs under the host's shell tool (no hook payload), so it finds its own launch
record via ``resolve_host_key_outside_hook``; pass ``--session-key <host id>``
to pin one when several launches share a directory.

Exit codes:
    0  switched / listed            3  (retired: the switch no longer waits for its sync)
    1  unexpected error              4  registering the new session failed (nothing changed)
    2  launch record not found       5  dataset not writable / not found for this principal
    6  the dataset holds a code graph (nothing changed)
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _code_graph  # noqa: E402
from _logfiles import rotate_if_oversized as _rotate_log_if_oversized  # noqa: E402
from _plugin_common import (  # noqa: E402
    _new_conn_uuid,
    _read_map_record,
    hook_log,
    list_writable_datasets,
    load_resolved,
    mint_switch_session_id,
    recall_is_pinned,
    recall_mode,
    recall_pin_reason,
    register_agent_via_http,
    resolve_host_key_outside_hook,
    resolve_shared_dataset,
    resolved_http_endpoint_auth,
    set_recall_pinned,
    set_session_key,
    switch_launch_record,
    touch_activity,
    unregister_agent_via_http,
)
from _proc import pid_alive  # noqa: E402
from config import (  # noqa: E402
    ensure_dataset_ready_via_api,
    load_config,
    sanitize_dataset_name,
)

_STATE_DIR = Path.home() / ".cognee-plugin" / "claude-code"
_WATCHER_PID = _STATE_DIR / "watcher.pid"
_WATCHER_STOP = _STATE_DIR / "watcher.stop"
_HERE = Path(__file__).resolve().parent
_SYNC_SCRIPT = _HERE / "sync-session-to-graph.py"
_WATCHER_SCRIPT = _HERE / "idle-watcher.py"

EXIT_OK, EXIT_ERROR, EXIT_NO_RECORD, EXIT_SYNC_FAILED, EXIT_REGISTER_FAILED, EXIT_NOT_WRITABLE = (
    0,
    1,
    2,
    3,
    4,
    5,
)
EXIT_CODE_DATASET = 6


class SwitchError(Exception):
    def __init__(self, code: int, message: str, **detail):
        super().__init__(message)
        self.code = code
        self.detail = detail


# ── launch resolution ──────────────────────────────────────────────────────


def _resolve_launch(explicit_key: str) -> tuple[str, dict]:
    host_key = explicit_key.strip()
    source = "flag"
    if not host_key:
        host_key, source = resolve_host_key_outside_hook()
    rec = _read_map_record(host_key) if host_key else {}
    if not rec.get("session_id"):
        hint = (
            "several Cognee launches share this directory — rerun with "
            "--session-key <host session id>"
            if source == "ambiguous_cwd"
            else "start a Claude Code session with the Cognee plugin active first"
        )
        raise SwitchError(EXIT_NO_RECORD, f"no launch record found ({source}); {hint}")
    set_session_key(host_key)
    return host_key, rec


# ── code-graph datasets ────────────────────────────────────────────────────


def _recorded_code_datasets() -> frozenset:
    """The code-graph datasets this plugin indexed on the server in use."""
    return _code_graph.recorded_code_datasets(resolved_http_endpoint_auth()[0])


# ── listing ────────────────────────────────────────────────────────────────


def _list(host_key: str, rec: dict) -> dict:
    resolved = load_resolved(session_key=host_key)
    user_id = str(resolved.get("user_id") or "")
    try:
        listing = list_writable_datasets(user_id)
    except urllib.error.HTTPError as exc:
        # Name the request that failed: the listing makes more than one.
        path = urllib.parse.urlsplit(str(getattr(exc, "url", "") or "")).path or "/api/v1/datasets"
        raise SwitchError(EXIT_ERROR, f"GET {path} failed (HTTP {exc.code})")
    except Exception as exc:
        raise SwitchError(EXIT_ERROR, f"GET /api/v1/datasets failed ({exc})")
    current = str(rec.get("dataset") or resolved.get("dataset") or "")
    # Under shared memory the active dataset is the record's canonical id, and
    # same-named copies (another principal's, a legacy per-agent one) are other
    # datasets: only the canonical row is current. Name-addressed, the name.
    current_id = str(rec.get("dataset_id") or "").strip()
    listed_ids = {row["id"] for row in listing["datasets"]}
    if current_id and current_id in listed_ids:
        rows = [{**row, "current": row["id"] == current_id} for row in listing["datasets"]]
    else:
        rows = [
            {**row, "current": current in (row["name"], row["id"])} for row in listing["datasets"]
        ]
    # A code-graph dataset is no place for a session, so it is not offered. The
    # one the session is on stays: the listing always shows where the session is.
    recorded = _recorded_code_datasets()
    offered = [
        row
        for row in rows
        if row["current"]
        or not _code_graph.is_code_dataset(str(row["name"]), str(row["id"]), recorded)
    ]
    hidden_code = len(rows) - len(offered)
    rows = offered
    mode, reason = recall_mode(host_key)
    result = {
        "current": current,
        "recall": mode,
        **({"reason": reason} if reason else {}),
        "session_id": str(rec.get("session_id") or ""),
        "datasets": rows,
        "hidden_readonly": listing["hidden_readonly"],
        "hidden_code": hidden_code,
        "filtered": listing["filtered"],
    }
    return {**result, "message": _message("list", result)}


# ── the user-facing message ────────────────────────────────────────────────


def _message(kind: str, result: dict) -> str:
    """The one or two sentences a result means for the user.

    The only place the wording lives: ``--json`` carries it as ``message`` and
    the text output prints it, so the pickers, the skills and the terminal all
    say the same thing. ``kind`` is "list", "switch", "pin" or "auto".
    """
    dataset = str(result.get("current") or result.get("dataset") or "")
    reason = str(result.get("reason") or "")
    recall = result.get("recall")
    if kind == "list":
        if recall == "pinned" and reason == "read_dataset_ids":
            return (
                "Recall is restricted to the datasets in COGNEE_PLUGIN_READ_DATASET_IDS; "
                f"saves go to {dataset!r}."
            )
        if recall == "pinned" and reason == "configured_pin":
            return (
                f"Recall is pinned to {dataset!r}, where saves go, because "
                "COGNEE_PLUGIN_RECALL_MODE=pinned. Set recall to auto to lift it for this session."
            )
        if recall == "pinned":
            return (
                f"Recall is pinned to {dataset!r}, where saves go, as picked in this session. "
                "Set recall to auto to let the server pick the best-matching dataset."
            )
        return (
            "Recall is auto: the server picks the best-matching dataset for each recall. "
            f"Saves go to {dataset!r}."
        )
    if kind == "switch":
        prev = result.get("previous") or {}
        text = (
            f"Switched to dataset {dataset!r} (new session {result.get('session_id', '')}); "
            "saves go there and recall is pinned to it."
        )
        if prev.get("sync") == "queued":
            text += (
                f" The previous session on {prev.get('dataset', '')!r} is syncing "
                "in the background."
            )
        elif prev.get("sync") == "not_started":
            text += (
                f" The previous session on {prev.get('dataset', '')!r} could not be "
                f"queued for sync ({prev.get('sync_error', 'no detail')}); it is synced "
                "when this Claude Code session ends."
            )
        return text
    if kind == "pin":
        if reason == "already_active":
            return (
                f"Recall is already pinned to {dataset!r}, the active dataset; saves go there too."
            )
        return f"Recall is now pinned to {dataset!r}, the active dataset; saves go there too."
    # kind == "auto"
    if recall != "auto":
        return (
            "Recall is set to auto for this session, but COGNEE_PLUGIN_READ_DATASET_IDS "
            f"still restricts it to its datasets; saves go to {dataset!r}."
        )
    if reason == "already_auto":
        return f"Recall is already auto; saves go to {dataset!r}."
    if result.get("lifted") == "configured_pin":
        return (
            "Recall is auto for this session (COGNEE_PLUGIN_RECALL_MODE=pinned no longer "
            f"applies to it); saves stay in {dataset!r}."
        )
    return (
        "Recall is auto again: the server picks the best-matching dataset for each recall. "
        f"Saves stay in {dataset!r}."
    )


# ── the switch ─────────────────────────────────────────────────────────────


def _sync_current(host_key: str, session_id: str, dataset: str) -> str:
    """Start the sync of the session we are about to retire; never waits for it.

    Cloud: an improve request for the cloud worker, filed as ``switch``. Local:
    a detached ``sync-session-to-graph.py`` aimed at the retiring pair. Returns
    "" once the sync is queued or started, else why it could not be; the switch
    goes ahead either way, since the final sync retries every ``touched`` pair.
    """
    try:
        from _cloud_worker import enabled as cloud_enabled

        if cloud_enabled():
            from _cloud_worker import request_improve

            set_session_key(host_key)
            request_improve(dataset, session_id, "switch")
            hook_log(
                "switch_sync_queued",
                {"session": session_id, "dataset": dataset, "via": "cloud_worker"},
            )
            return ""
        env = os.environ.copy()
        env["COGNEE_SESSION_KEY"] = host_key
        env["COGNEE_SYNC_SESSION_ID"] = session_id
        env["COGNEE_SYNC_DATASET"] = dataset
        proc = subprocess.Popen(
            [sys.executable, str(_SYNC_SCRIPT)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        hook_log(
            "switch_sync_started",
            {"session": session_id, "dataset": dataset, "via": "detached", "pid": proc.pid},
        )
        return ""
    except Exception as exc:
        error = str(exc)[:200] or type(exc).__name__
        hook_log(
            "switch_sync_not_started",
            {"session": session_id, "dataset": dataset, "error": error},
        )
        return error


def _register_new(session_id: str, dataset: str, dataset_id: str = "") -> str:
    """Register the new session under a fresh connection handle; returns the handle.

    Fresh handle first, old one released after: the server's agent-mode count
    goes 1→2→1 and never touches 0, which would shut a local server down.
    """
    conn_uuid = _new_conn_uuid()
    ok, _ = register_agent_via_http(
        agent_session_name=conn_uuid,
        session_id=session_id,
        dataset_names=[dataset],
        dataset_ids=[dataset_id] if dataset_id else None,
    )
    if not ok:
        raise SwitchError(
            EXIT_REGISTER_FAILED,
            f"registering session {session_id} on dataset {dataset} failed; nothing was changed",
        )
    return conn_uuid


def _ensure_dataset(dataset: str) -> tuple[str, list[str]]:
    """Make ``dataset`` exist for this launch; returns its ``(write_id, read_ids)``.

    Under shared agent memory the target is resolved as the PARENT: the
    canonical parent-owned dataset (created as the parent when absent) that
    every agent writes to, granted to the shared role — creating it as the
    agent would fork an agent-owned copy nobody else can see. Otherwise the
    dataset is created for the effective identity by name, as before, and the
    ids stay empty (name-addressed).
    """
    shared = resolve_shared_dataset(dataset)
    if shared["mode"] == "shared" and shared["dataset_id"]:
        return shared["dataset_id"], shared["dataset_ids"]
    service_url, api_key = resolved_http_endpoint_auth()
    try:
        asyncio.run(ensure_dataset_ready_via_api(service_url, api_key, dataset))
    except Exception as exc:
        text = str(exc)
        code = EXIT_NOT_WRITABLE if any(s in text for s in ("401", "403", "404")) else EXIT_ERROR
        raise SwitchError(code, f"dataset {dataset!r} is not available to this principal ({text})")
    return "", []


def _restart_idle_watcher(host_key: str, session_id: str, dataset: str, user_id: str) -> None:
    """Replace the idle watcher so its bootstrap names the new triple.

    The watcher re-reads the record before each bridge anyway; this keeps its
    log/bootstrap honest and clears a pending bridge aimed at the old session.
    """
    if os.environ.get("COGNEE_IDLE_DISABLED", "").lower() in ("1", "true", "yes"):
        return
    try:
        if _WATCHER_PID.exists():
            pid = int(_WATCHER_PID.read_text(encoding="utf-8").strip() or 0)
            if pid and pid_alive(pid):
                _WATCHER_STOP.write_text("stop", encoding="utf-8")
                os.kill(pid, signal.SIGTERM)
                deadline = time.monotonic() + 5.0
                while pid_alive(pid) and time.monotonic() < deadline:
                    time.sleep(0.1)
        if _WATCHER_STOP.exists():
            _WATCHER_STOP.unlink()
    except Exception as exc:
        hook_log("switch_watcher_stop_failed", {"error": str(exc)[:200]})

    config = load_config()
    bootstrap = {
        "session_id": session_id,
        "dataset": dataset,
        "user_id": user_id,
        "session_key": host_key,
        "config": {
            "base_url": config.get("base_url", ""),
            "llm_model": config.get("llm_model", ""),
            "dataset": dataset,
        },
    }
    try:
        _rotate_log_if_oversized(_STATE_DIR / "watcher.log")  # the child writes it
        log_fh = (_STATE_DIR / "watcher.log").open("a", encoding="utf-8")
    except Exception:
        log_fh = subprocess.DEVNULL
    try:
        env = os.environ.copy()
        env["COGNEE_SESSION_KEY"] = host_key
        subprocess.Popen(
            [sys.executable, str(_WATCHER_SCRIPT), json.dumps(bootstrap)],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        hook_log("switch_watcher_restarted", {"session": session_id, "dataset": dataset})
    except Exception as exc:
        hook_log("switch_watcher_restart_failed", {"error": str(exc)[:200]})


def _switch(host_key: str, rec: dict, target: str) -> dict:
    target = target.strip()
    if not target:
        raise SwitchError(EXIT_ERROR, "dataset name is empty")
    # A name typed here is refused rather than rewritten, so a switch never
    # lands in a dataset the user did not name.
    suggestion = sanitize_dataset_name(target, fallback="")
    if suggestion != target:
        hint = f" (try {suggestion!r})" if suggestion else ""
        raise SwitchError(
            EXIT_ERROR,
            f"invalid dataset name {target!r}: cognee rejects spaces and dots{hint}",
        )
    old_session = str(rec.get("session_id") or "")
    old_dataset = str(
        rec.get("dataset") or load_resolved(session_key=host_key).get("dataset") or ""
    )
    old_conn = str(rec.get("conn_uuid") or "")
    if target == old_dataset:
        # Picking the active dataset pins recall to it; no new session.
        return _pin(host_key, rec)

    resolved = load_resolved(session_key=host_key)
    user_id = str(resolved.get("user_id") or "")

    # The target must be one this principal can write to. Owned datasets are
    # guaranteed writable; anything else is refused up front rather than failing
    # half-way through.
    listing = list_writable_datasets(user_id)
    # The lister resolves the principal itself when the launch record carries
    # none (a cloud tenant the session was not registered on): without it every
    # dataset, the user's own included, would count as someone else's and be
    # switched to by UUID.
    user_id = user_id or str(listing.get("user_id") or "")
    from _dataset_access import dataset_id

    matches = [row for row in listing["datasets"] if target in (row["id"], row["name"])]
    if len(matches) > 1:
        raise SwitchError(EXIT_NOT_WRITABLE, "Dataset name is ambiguous; select its UUID")
    if (not matches and target in listing["readonly"]) or (dataset_id(target) and not matches):
        raise SwitchError(EXIT_NOT_WRITABLE, "Selected dataset is not writable")
    if matches:
        row = matches[0]
        target = row["id"] if row["owner_id"] != user_id else row["name"]
        # Compared as resolved: the record holds another principal's dataset
        # by its id (and a shared-memory one by name plus ``dataset_id``), so
        # the active dataset picked by name or id only pins recall.
        if target == old_dataset or row["id"] == str(rec.get("dataset_id") or "").strip():
            return _pin(host_key, rec)
        if row["writable"] is not True:
            raise SwitchError(EXIT_NOT_WRITABLE, "Write permission could not be verified")

    # Refused before anything is synced, created or registered. Naming the
    # active dataset returned above, so a session already on one can still pin.
    named = matches[0] if matches else {"name": target, "id": ""}
    if _code_graph.is_code_dataset(str(named["name"]), str(named["id"]), _recorded_code_datasets()):
        raise SwitchError(
            EXIT_CODE_DATASET,
            f"{named['name']!r} holds the code graph of an indexed repository, so a session "
            "cannot switch to it: its saves would go in with the code graph. Nothing was "
            "changed. Ask about the code with the cognee-code skill, or search that dataset "
            "once with the cognee-search skill.",
        )

    if dataset_id(target):
        from _plugin_common import require_typed_dataset_id_support

        require_typed_dataset_id_support()

    # 1. Start syncing the session we are leaving, without waiting for it. If
    #    it cannot even be started, the switch still goes ahead: the retired
    #    triple stays in `touched`, so the final sync retries it.
    sync_error = _sync_current(host_key, old_session, old_dataset) or ""

    # 2. Make sure the dataset exists for this principal (idempotent); under
    #    shared memory this also resolves its canonical UUIDs.
    # A dataset addressed by id (another principal's, or one picked by its
    # UUID) is that dataset: remembered so the periodic refresh, which
    # re-resolves by name, keeps writing to it.
    picked_id = target if dataset_id(target) else ""
    write_id, read_ids = _ensure_dataset(target)
    picked_id = picked_id if picked_id and picked_id == write_id else ""
    if write_id and matches:
        # Shared memory addresses the dataset by name plus its canonical id:
        # the record keeps the name, so every later by-name resolution (the
        # idle watcher's refresh, the status row) finds this dataset and not
        # one whose name happens to be the id.
        target = matches[0]["name"]

    # 3. Register the new session first (fresh handle) ...
    new_session = mint_switch_session_id(host_key)
    new_conn = _register_new(new_session, target, write_id)

    # 4. ... repoint the launch record (atomic) ...
    try:
        switch_launch_record(
            host_key,
            session_id=new_session,
            dataset=target,
            conn_uuid=new_conn,
            dataset_id=write_id,
            dataset_ids=read_ids,
            picked_id=picked_id,
        )
    except Exception:
        try:
            released, _ = unregister_agent_via_http(agent_session_name=new_conn)
            hook_log("switch_aborted_handle_cleanup", {"conn_uuid": new_conn, "ok": released})
        except Exception as cleanup_error:
            hook_log("switch_aborted_handle_cleanup_failed", {"error": str(cleanup_error)[:200]})
        raise

    # 5. ... then release the old handle. Best-effort: a lingering active
    #    connection is harmless and the final unregister sweeps `touched`.
    old_released = False
    if old_conn:
        old_released, _ = unregister_agent_via_http(agent_session_name=old_conn)
        hook_log("switch_old_handle_released", {"conn_uuid": old_conn, "ok": old_released})

    # 6. Fresh watcher + reset the idle clock for the new session.
    _restart_idle_watcher(host_key, new_session, target, user_id)
    touch_activity()

    result = {
        "switched": True,
        "dataset": target,
        "recall": "pinned",
        "session_id": new_session,
        "conn_uuid": new_conn,
        "previous": {
            "dataset": old_dataset,
            "session_id": old_session,
            "sync": "not_started" if sync_error else "queued",
            **({"sync_error": sync_error} if sync_error else {}),
            "unregistered": old_released,
        },
    }
    return {**result, "message": _message("switch", result)}


def _active_dataset(host_key: str, rec: dict) -> str:
    return str(rec.get("dataset") or load_resolved(session_key=host_key).get("dataset") or "")


def _pin(host_key: str, rec: dict) -> dict:
    """Pin recall to the active dataset; no new session, saves stay where they are.

    Recorded explicitly even when COGNEE_PLUGIN_RECALL_MODE=pinned already pins
    it, so the choice outlives a later change to that configuration.
    """
    reason = "already_active" if recall_is_pinned(host_key) else "recall_restricted"
    if _read_map_record(host_key).get("recall_pinned") is not True:
        set_recall_pinned(host_key, True)
    result = {
        "switched": False,
        "reason": reason,
        "dataset": _active_dataset(host_key, rec),
        "session_id": str(rec.get("session_id") or ""),
        "recall": "pinned",
    }
    return {**result, "message": _message("pin", result)}


def _auto(host_key: str, rec: dict) -> dict:
    """Lift the recall restriction; the active dataset (where saves go) stays."""
    dataset = _active_dataset(host_key, rec)
    # "Already auto" is the mode in effect, not the record: a configured pin
    # (COGNEE_PLUGIN_RECALL_MODE=pinned) has nothing in the record to say so.
    lifted = recall_pin_reason(host_key)
    # Saved explicitly either way: an explicit False is what lifts a configured
    # pin for this launch.
    if _read_map_record(host_key).get("recall_pinned") is not False:
        set_recall_pinned(host_key, False)
    # "recall" says what is in effect (an explicit read set still scopes it).
    mode, why = recall_mode(host_key)
    result = {
        "switched": False,
        "reason": "recall_auto" if lifted else "already_auto",
        "dataset": dataset,
        "session_id": str(rec.get("session_id") or ""),
        "recall": mode,
        # Named for a configured pin: the lift lasts this session only.
        **({"lifted": lifted} if lifted == "configured_pin" else {}),
        **({"recall_reason": why} if why else {}),
    }
    return {**result, "message": _message("auto", result)}


# ── CLI ────────────────────────────────────────────────────────────────────


def _print_listing(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result))
        return
    print(f"Current dataset: {result['current']}  (session {result['session_id']})")
    print(result["message"])
    if not result["datasets"]:
        print("No other writable datasets found.")
    for row in result["datasets"]:
        mark = "*" if row["current"] else " "
        print(f" {mark} {row['name']}")
    if result["hidden_readonly"]:
        print(f"({result['hidden_readonly']} read-only dataset(s) not shown)")
    if result["hidden_code"]:
        print(
            f"({result['hidden_code']} code-graph dataset(s) not shown: "
            "a session cannot switch to one)"
        )
    if not result["filtered"]:
        print("(write access could not be verified — showing every readable dataset)")


def _print_switch(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result))
        return
    print(result["message"])


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    do_list = "--list" in args
    explicit_key = ""
    if "--session-key" in args:
        i = args.index("--session-key")
        explicit_key = args[i + 1] if i + 1 < len(args) else ""
        del args[i : i + 2]
    positional = [a for a in args if not a.startswith("--")]

    try:
        host_key, rec = _resolve_launch(explicit_key)
        if positional and positional[0].strip().lower() == "auto":
            _print_switch(_auto(host_key, rec), as_json)
            return EXIT_OK
        if positional and positional[0].strip().lower() == "pin":
            _print_switch(_pin(host_key, rec), as_json)
            return EXIT_OK
        if do_list or not positional:
            _print_listing(_list(host_key, rec), as_json)
            return EXIT_OK
        result = _switch(host_key, rec, positional[0])
        _print_switch(result, as_json)
        return EXIT_OK
    except SwitchError as exc:
        hook_log("switch_failed", {"code": exc.code, "error": str(exc)[:300], **exc.detail})
        if as_json:
            print(json.dumps({"error": str(exc), "code": exc.code, **exc.detail}))
        else:
            print(f"cognee-switch-datasets: {exc}", file=sys.stderr)
        return exc.code
    except Exception as exc:  # pragma: no cover - defensive
        hook_log("switch_crashed", {"error": str(exc)[:300]})
        if as_json:
            print(json.dumps({"error": str(exc), "code": EXIT_ERROR}))
        else:
            print(f"cognee-switch-datasets: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
