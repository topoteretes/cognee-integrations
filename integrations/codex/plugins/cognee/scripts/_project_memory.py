"""Opt-in project tags and server-verified companion routing, pinned per session."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import _messages
import _project_identity


def _is_setting_off(setting: str) -> bool:
    return not setting or setting.lower() in ("0", "false", "off", "no")


def resolve_project_tags(cwd: str, setting: str) -> tuple:
    """``(tag, read_tags)`` from one look at the checkout of ``cwd``.

    ``tag`` is the node set this session's memory is written with: the setting, or
    the project of ``cwd`` by its git remote ("auto", ``_project_identity``).
    ``read_tags`` is every tag the project's memory may carry, ``tag`` first. With
    "auto", then the tags by path a session in ``cwd`` wrote before SDK-2022: the
    checkout's and, from a subfolder, the folder's. So lessons stored before
    still count.
    """
    found = _resolve_project(cwd, setting)
    return found["tag"], found["read_tags"]


def _resolve_project(cwd: str, setting: str) -> dict:
    """``{"tag", "read_tags", "source"}``: ``resolve_project_tags``, and where the tag is from.

    ``source`` is "setting" for a fixed tag, else what named the project:
    "remote:<name>" or "path" (``_project_identity``); "" when the setting is off.
    """
    if _is_setting_off(setting):
        return {"tag": "", "read_tags": [], "source": ""}
    if setting.lower() != "auto":
        if len(setting) > 200 or not setting.strip():
            raise ValueError("Project node set must contain 1–200 characters")
        return {"tag": setting.strip(), "read_tags": [setting.strip()], "source": "setting"}
    found = _project_identity.identify_project_and_checkout(cwd)
    tags = list(found["read_tags"])
    folder = _project_identity.path_tag(cwd)
    tags += [folder] if folder not in tags else []
    return {"tag": found["tag"], "read_tags": tags, "source": found["source"]}


def project_tag(cwd: str, setting: str) -> str:
    """The node set this session's memory is written with (``resolve_project_tags``)."""
    return resolve_project_tags(cwd, setting)[0]


def project_read_tags(cwd: str, setting: str) -> list:
    """Every tag this project's memory may carry, the written one first."""
    return resolve_project_tags(cwd, setting)[1]


def resolve_read_node_sets(target: dict, cwd: str) -> list:
    """The node sets a session reads its project's memory with, one tag in each.

    Session start pins them in the session's state (``begin``). A session that
    began before SDK-2022 and is resumed after it has none pinned: they are then
    worked out from ``cwd``, so its lessons and its graph recall read alike.
    """
    pinned = target.get("read_node_sets") if isinstance(target, dict) else None
    if pinned:
        return pinned
    setting = os.environ.get("COGNEE_PROJECT_NODE_SET", "")
    try:
        from _coding_memory import git_root

        root = git_root(cwd)
    except Exception:
        root = ""
    return [[tag] for tag in project_read_tags(root or cwd, setting)]


def _path(dataset: str, session_id: str) -> Path:
    from _plugin_common import _PLUGIN_DIR, resolved_http_endpoint_auth

    url, _ = resolved_http_endpoint_auth()
    key = hashlib.sha256(
        (url.rstrip("/") + "\n" + dataset + "\n" + session_id).encode()
    ).hexdigest()
    return _PLUGIN_DIR / "project-memory" / (key + ".json")


def _identity() -> str:
    from _plugin_common import resolved_http_endpoint_auth

    _, key = resolved_http_endpoint_auth()
    return hashlib.sha256(key.encode()).hexdigest()


def _companion_wanted(dataset: str) -> bool:
    """Whether ``dataset`` gets a companion dataset for its sessions (opt-in)."""
    wanted = os.environ.get("COGNEE_SESSION_COMPANION_DATASET", "").lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    return wanted and dataset != "agent_sessions" and not dataset.endswith("-agent_sessions")


def begin(dataset: str, session_id: str, cwd: str) -> None:
    from _plugin_common import _load_json_file, _write_json_file, hook_log

    setting = os.environ.get("COGNEE_PROJECT_NODE_SET", "")
    companion = _companion_wanted(dataset)
    if _is_setting_off(setting) and not companion:
        return
    path = _path(dataset, session_id)
    if _load_json_file(path):
        return  # pinned at this session's first start: git is not asked again
    if setting.lower() == "auto":
        try:
            from _coding_memory import enabled as coding_enabled
            from _coding_memory import git_root

            if coding_enabled():
                # Coding memory scopes lessons per repository: tag the repository
                # root, not the subdirectory the session happened to open in.
                cwd = git_root(cwd) or cwd
        except Exception:
            pass
    found = _resolve_project(cwd, setting)
    tag, reads = found["tag"], found["read_tags"]
    if not tag and not companion:
        return
    if tag:
        # Which name the session got, and from what: "path" where a remote was
        # expected means git did not answer, and the session reads apart from its clones.
        hook_log(
            "project_tag_chosen", {"tag": tag, "source": found["source"], "read_tags": len(reads)}
        )
    _write_json_file(
        path,
        {
            "pending": True,
            "primary": dataset,
            "write": dataset,
            "node_set": [tag] if tag else [],
            # The scopes lessons of this project may carry: written now, then
            # before SDK-2022 (``_coding_memory.project_read_scopes``).
            "read_node_sets": [[t] for t in reads],
            "companion": companion,
        },
    )


# The project-tag probe (``/openapi.json``) is retried on this schedule when the
# server never answered it (timeout, connection error, a reply that is not JSON,
# 408, 429 or a 5xx), instead of being persisted as a permanent error: 30 s,
# 2 min, then every 10 min. Any other HTTP status is an answer.
_RETRY_BACKOFF_SECONDS = (30.0, 120.0, 600.0)
PENDING_NOTICE = _messages.line(
    "couldn't confirm that the server stores project tags, so this session's "
    "memory is queued and will be sent once it can."
)


def _retry_delay(attempts: int) -> float:
    return _RETRY_BACKOFF_SECONDS[min(max(attempts, 1), len(_RETRY_BACKOFF_SECONDS)) - 1]


def _transport_failure(error: BaseException) -> bool:
    """True when the server never gave an answer to act on (retry later).

    An HTTP status is an answer, except a timeout, a throttle or a server/gateway
    error, which says nothing about what the server supports.
    """
    import http.client
    import json
    import urllib.error

    if isinstance(error, urllib.error.HTTPError):
        return error.code in (408, 429) or error.code >= 500
    return isinstance(
        error, (urllib.error.URLError, OSError, http.client.HTTPException, json.JSONDecodeError)
    )


def _hold(path: Path, state: dict, error: BaseException) -> dict:
    """Keep the state pending, with the next probe on the backoff schedule."""
    from _plugin_common import _write_json_file

    attempts = int(state.get("attempts", 0) or 0) + 1
    state["attempts"] = attempts
    state["retry_at"] = time.time() + _retry_delay(attempts)
    state["last_failure"] = type(error).__name__
    _write_json_file(path, state)
    return state


def prepare(dataset: str, session_id: str, timeout: float = 5.0) -> dict:
    """Confirm, once per session, what this session's writes may carry.

    Project tags: a spec without ``node_set``, or a spec the server refuses (an
    HTTP status other than 408, 429 or 5xx), is a permanent error (capture stays
    queued). A spec probe the server never answered leaves the state pending with
    a ``retry_at``, and ``route`` tries again once it has passed.

    Companion dataset: any failure, including a timeout or a 5xx, falls back to
    the primary dataset for the session, with no retry.
    """
    from _plugin_common import (
        _json_http_request,
        _load_json_file,
        _write_json_file,
        datasets_path,
    )

    path = _path(dataset, session_id)
    state = _load_json_file(path)
    if not state or not state.get("pending"):
        return state
    state["identity"] = _identity()
    state["write"] = dataset
    if state.get("node_set"):
        try:
            schema = _json_http_request("/openapi.json", None, method="GET", timeout=timeout)
        except Exception as error:
            if _transport_failure(error):
                return _hold(path, state, error)
            state["error"] = (
                f"Project tag capability could not be verified ({type(error).__name__}); "
                "capture remains queued"
            )
        else:
            models = (
                schema.get("components", {}).get("schemas", {}) if isinstance(schema, dict) else {}
            )
            if not all(
                "node_set" in models.get(name, {}).get("properties", {})
                for name in ("QAEntry", "TraceEntry")
            ):
                state["error"] = (
                    "Backend does not support project node sets; capture remains queued"
                )
    if state.get("companion") and not state.get("error"):
        try:
            rows = _json_http_request(datasets_path(), None, method="GET", timeout=timeout)
            matches = [row for row in rows or [] if row.get("name") == dataset]
            if len(matches) != 1:
                raise ValueError("Primary dataset is missing or ambiguous")
            primary_id = matches[0]["id"]
            result = _json_http_request(
                f"/api/v1/datasets/{primary_id}/session-companion", {}, timeout=timeout * 3
            )
            if (
                isinstance(result, dict)
                and result.get("permissions_verified") is True
                and result.get("primary_dataset_id") == primary_id
                and result.get("dataset_name") == dataset + "-agent_sessions"
                and result.get("dataset_id")
            ):
                state["write"] = result["dataset_name"]
            else:
                raise ValueError("Backend did not attest companion permissions")
        except Exception as error:
            # No local SQL queries and no speculative suffix routing on any
            # failure: fall back to the primary dataset.
            state["fallback"] = type(error).__name__
            state["write"] = dataset
    state["pending"] = False
    for key in ("retry_at", "last_failure"):
        state.pop(key, None)
    _write_json_file(path, state)
    return state


def allow_retry(dataset: str, session_id: str) -> None:
    """Let ``route`` prepare this session later: session setup ended before
    ``prepare`` ran, and nothing else will run it.

    Only for a setup that gave up for good (an inline registration failure, a
    lazy bootstrap that could not register). A setup that is still running, or
    that a worker retries, must leave the state alone: a hook preparing ahead of
    it would bind the session to a key or dataset that is not final yet.
    """
    from _plugin_common import _load_json_file, _write_json_file

    path = _path(dataset, session_id)
    state = _load_json_file(path)
    if not state or not state.get("pending") or "retry_at" in state:
        return
    state["retry_at"] = time.time() + _RETRY_BACKOFF_SECONDS[0]
    _write_json_file(path, state)


def carry_over(old_dataset: str, old_session_id: str, dataset: str, session_id: str) -> dict:
    """Pin the project of the session a dataset switch leaves on the one it starts.

    A switch starts a new session on the new dataset, and the state is kept per
    dataset and session: without this the new session has none, its turns are
    sent without the project's tag, and the server stores what it learns from
    them under no project. The project is the launch's, so its names are copied
    as session start pinned them; what the server and the new dataset allow is
    confirmed again (``prepare``). Returns the new state, or {} when the session
    left has no project and the new dataset no companion.
    """
    from _plugin_common import _load_json_file, _write_json_file

    old = _load_json_file(_path(old_dataset, old_session_id)) or {}
    companion = _companion_wanted(dataset)
    node_set = [str(tag) for tag in old.get("node_set") or []]
    if not node_set and not companion:
        return {}
    state = {
        "pending": True,
        "primary": dataset,
        "write": dataset,
        "node_set": node_set,
        **({"read_node_sets": old["read_node_sets"]} if old.get("read_node_sets") else {}),
        "companion": companion,
    }
    _write_json_file(_path(dataset, session_id), state)
    return prepare(dataset, session_id)


def pinned_project(dataset: str, session_id: str) -> dict:
    """The project a session pinned at its start, for a read that does not carry
    the session: ``{"node_set": [...]}`` with what else names the project, or {}.

    Unlike ``route`` it asks the server nothing and never raises. A state that is
    pending, holds an error or belongs to another principal stops this session's
    writes. The project's names stay the same, and a read without them returns the
    memory of every project (#807).
    """
    if not session_id:
        return {}
    try:
        from _plugin_common import _load_json_file

        state = _load_json_file(_path(dataset, session_id))
    except Exception:
        return {}
    if not isinstance(state, dict):
        return {}
    return {key: state[key] for key in ("node_set", "read_node_sets") if state.get(key)}


def remember_node_sets(node_set: str, dataset: str, session_id: str) -> list:
    """The project's node sets a memory saved under ``node_set`` also gets, or [].

    Every memory of a session with a project gets the project's tag, whatever
    it is saved under. Which node sets all projects read is a setting of the
    recall (``COGNEE_RECALL_SHARED_NODE_SETS``); a save does not depend on it,
    so a memory is still found in its project when that setting changes. The
    extra tag hides nothing: the recall matches any one of the node sets.
    """
    tags = pinned_project(dataset, session_id).get("node_set") or []
    return [str(tag) for tag in tags if str(tag).strip() and str(tag) != str(node_set)]


# The route-triggered retry runs inside a hook, so it waits less than session start.
ROUTE_PREPARE_TIMEOUT = 2.0


def route(dataset: str, session_id: str) -> dict:
    from _plugin_common import _load_json_file

    state = _load_json_file(_path(dataset, session_id))
    if not state:
        return {"primary": dataset, "write": dataset, "node_set": []}
    if state.get("pending"):
        # Only a state with a retry_at is retried here: a failed prepare(), or a
        # setup that gave up (allow_retry). Without one, session setup has not
        # run prepare() yet, and it alone may: it knows when the key and the
        # dataset are final.
        retry_at = state.get("retry_at")
        if isinstance(retry_at, (int, float)) and time.time() >= retry_at:
            state = prepare(dataset, session_id, timeout=ROUTE_PREPARE_TIMEOUT) or state
        if state.get("pending"):
            raise RuntimeError("Project memory provisioning is pending; capture remains queued")
    if state.get("identity") != _identity():
        raise RuntimeError("Project memory principal changed; restart the session")
    if state.get("error"):
        raise RuntimeError(state["error"])
    return state


def pending_notice(dataset: str, session_id: str) -> str:
    """The one-time note while a failed probe keeps this session's memory queued, or ''."""
    from _plugin_common import _load_json_file, _write_json_file

    path = _path(dataset, session_id)
    state = _load_json_file(path)
    if not state or not state.get("pending") or not state.get("attempts"):
        return ""
    if state.get("pending_noticed"):
        return ""
    state["pending_noticed"] = True
    _write_json_file(path, state)
    return PENDING_NOTICE
