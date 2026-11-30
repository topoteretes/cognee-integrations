#!/usr/bin/env python3
"""One read of a project's coding lessons and open worklist (coding memory, Claude Code).

A server that advertises ``coding_memory_v1`` in ``/health`` answers
``POST /api/v1/datasets/coding-memory`` with the lessons of one dataset and
project scope (each with its statement), the scope's open worklist and a
``revision`` of the two. The session-start list, the first prompt's block, a
prompt's lessons, a file's lessons and the worklist all read that one answer.

The last answer of each (server, dataset, project scope) is kept on disk
(``coding/read/``) with its ``revision``. A refresh sends the revision as
``if_revision``; the server answers ``unchanged`` when it still holds and the
kept answer is used, so nothing is downloaded twice.

When a request is made:

* ``read`` refreshes at most once per hook process and scope: SessionStart, each
  UserPromptSubmit and the background warm make one request each.
* ``stored`` never makes one. It returns the kept answer once this session has
  refreshed the scope (``read`` records that in the session's coding state), so
  a file read after the session's start or a prompt costs no request.

Which servers: ``available`` reads the capability (cached an hour per server
with the other server capabilities). A server without it is read through the
dataset listing in ``_coding_memory``; the choice is made by the capability,
never by retrying a failed call the other way.

A failed read raises ``ReadFailed`` after one ``coding_read_failed`` line in
``hook.log``; asking again in the same process raises it again without a
second request or line.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import _coding_memory
from _plugin_common import hook_log

CAPABILITY = "coding_memory_v1"
ENDPOINT = "/api/v1/datasets/coding-memory"
#: Seconds for the ``/health`` probe that reads the capability (once an hour per server).
HEALTH_TIMEOUT = 2.0
#: Seconds to wait for the session's coding state when recording a refresh; a
#: refresh that is not recorded costs the next file read one request.
MARK_LOCK_SECONDS = 1.0

_lock = threading.Lock()
#: What this process already asked: key -> the result, or the ``ReadFailed`` raised.
_asked: dict = {}


class ReadFailed(Exception):
    """The read could not be made; already logged (``coding_read_failed``)."""


def _once(key: str, step: str, ask):
    """``ask()`` once per process and ``key``; a failure is logged once and kept."""
    with _lock:
        if key not in _asked:
            try:
                _asked[key] = ask()
            except Exception as exc:
                hook_log("coding_read_failed", {"step": step, "error": str(exc)[:200]})
                _asked[key] = ReadFailed(str(exc)[:200])
        result = _asked[key]
    if isinstance(result, ReadFailed):
        raise result
    return result


def _base_url() -> str:
    from _plugin_common import _local_api_url, _normalize_service_url

    return _normalize_service_url(_local_api_url())


# -- Capability --------------------------------------------------------------------


def _probe(url: str, capability: str = CAPABILITY) -> bool:
    """Whether the server's ``/health`` lists ``capability`` (kept an hour per server)."""
    import _code_analysis
    from _plugin_common import _json_http_request

    cached = _code_analysis._cached_capability(url, capability)
    if cached is not None:
        return bool(cached)
    health = _json_http_request("/health", None, method="GET", timeout=HEALTH_TIMEOUT)
    capabilities = health.get("capabilities") if isinstance(health, dict) else None
    ok = isinstance(capabilities, list) and capability in capabilities
    _code_analysis._store_capability(url, capability, ok)
    return ok


def available() -> bool:
    """Whether the server has the read. A server that answers ``/health`` without
    the capability does not; one that does not answer raises ``ReadFailed`` (it
    is neither kind, and nothing is cached)."""
    url = _base_url()
    return _once("capability " + url, "capability", lambda: _probe(url))


# -- The kept answer ---------------------------------------------------------------


def _scope_key(dataset: str, project: list) -> str:
    return _coding_memory._digest(json.dumps([_base_url(), dataset, sorted(project)]))


def _path(key: str) -> Path:
    return _coding_memory._root() / "read" / (key + ".json")


def _load(key: str, dataset: str, project: list) -> dict:
    """The kept answer of this scope, or {} (none, unreadable, or another scope's)."""
    kept = _coding_memory._read_json(_path(key))
    same = (
        kept.get("base_url") == _base_url()
        and kept.get("dataset") == dataset
        and kept.get("project_node_sets") == sorted(project)
    )
    return kept if same and kept.get("revision") else {}


def _lesson(item: dict) -> dict:
    """A lesson of the answer in the shape ``_coding_memory.list_lessons`` returns."""
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    return {
        "data_id": str(item.get("data_id") or ""),
        "lesson_type": str(metadata.get("lesson_type") or ""),
        "state_key": str(metadata.get("state_key") or ""),
        "session_id": str(metadata.get("session_id") or ""),
        "session_date": str(metadata.get("session_date") or ""),
        "git_commit": str(metadata.get("git_commit") or ""),
        "files": [str(f) for f in metadata.get("files") or [] if f],
        "symbols": [s for s in metadata.get("symbols") or [] if isinstance(s, dict)],
        "created_at": str(item.get("created_at") or ""),
        "body": str(item.get("statement") or ""),
    }


def _view(kept: dict) -> dict:
    """``{"dataset_id", "lessons", "worklist"}``: lessons newest first (the
    server's order), open items newest first (the server lists them oldest first)."""
    return {
        "dataset_id": str(kept.get("dataset_id") or ""),
        "lessons": [_lesson(item) for item in kept.get("lessons") or [] if isinstance(item, dict)],
        "worklist": [
            {
                "id": str(item.get("id") or ""),
                "text": " ".join(str(item.get("text") or "").split()),
                "session_id": str(item.get("session_id") or ""),
                "updated_at": str(item.get("updated_at") or ""),
            }
            for item in reversed(kept.get("worklist") or [])
            if isinstance(item, dict)
        ],
    }


# -- The read ----------------------------------------------------------------------


def _refresh(key: str, dataset: str, project: list, deadline: float) -> dict:
    """One request; the answer to keep (the kept one when the server says unchanged)."""
    from _plugin_common import _json_http_request, dataset_id_for

    kept = _load(key, dataset, project)
    dataset_id = dataset_id_for(dataset)
    body: dict = {"dataset_id": dataset_id} if dataset_id else {"dataset_name": dataset}
    body["project_node_sets"] = sorted(project)
    # The revision covers the dataset's id, so a name that now means another
    # dataset gets the whole answer.
    if kept:
        body["if_revision"] = kept["revision"]
    answer = _json_http_request(ENDPOINT, body, timeout=_coding_memory._remaining(deadline))
    if not isinstance(answer, dict):
        raise ValueError("the server's answer is not an object")
    unchanged = answer.get("unchanged") is True and answer.get("revision") == body.get(
        "if_revision"
    )
    if not unchanged:
        if not isinstance(answer.get("lessons"), list) or not answer.get("revision"):
            raise ValueError("the server's answer has no lessons or no revision")
        kept = {
            "base_url": _base_url(),
            "dataset": dataset,
            "project_node_sets": sorted(project),
            "dataset_id": str(answer.get("dataset_id") or dataset_id),
            "revision": answer["revision"],
            "lessons": answer["lessons"],
            "worklist": answer.get("worklist") or [],
        }
        _coding_memory._write_json(_path(key), kept)
    hook_log(
        "coding_read",
        {"unchanged": unchanged, "lessons": len(kept["lessons"]), "open": len(kept["worklist"])},
    )
    _mark_refreshed(key)
    return kept


def read(dataset: str, project: list, deadline: float) -> dict:
    """The scope's lessons and open items (see ``_view``), refreshed from the
    server once in this process. Raises ``ReadFailed``. Every call returns its
    own lesson dicts: callers mark them (``symbol_state``)."""
    key = _scope_key(dataset, project)
    return _view(_once("read " + key, "read", lambda: _refresh(key, dataset, project, deadline)))


def list_lessons(dataset: str, project: list, deadline: float) -> tuple:
    """``(dataset id, lessons)``, as ``_coding_memory.list_lessons`` returns them."""
    answer = read(dataset, project, deadline)
    return answer["dataset_id"], answer["lessons"]


def stored(dataset: str, project: list):
    """The kept answer (see ``_view``) without a request, or None when this
    session has not refreshed the scope yet or nothing is kept."""
    from _plugin_common import get_session_key

    key = _scope_key(dataset, project)
    session_key = get_session_key()
    if not session_key or key not in (_coding_memory.read_state(session_key).get("read") or []):
        return None
    kept = _load(key, dataset, project)
    return _view(kept) if kept else None


def _mark_refreshed(key: str) -> None:
    """Record in the session's coding state that it refreshed this scope."""
    from _plugin_common import get_session_key

    session_key = get_session_key()
    if not session_key or key in (_coding_memory.read_state(session_key).get("read") or []):
        return
    try:
        with _coding_memory._SessionState(session_key, timeout=MARK_LOCK_SECONDS) as state:
            if state.acquired:
                state.data["read"] = [*(state.data.get("read") or []), key]
                state.save()
    except OSError:
        pass  # not recorded: the next file read makes one request
