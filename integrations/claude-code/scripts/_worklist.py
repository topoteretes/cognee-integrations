#!/usr/bin/env python3
"""Open items carried across the sessions of a project (coding memory, Claude Code).

The server keeps the worklist. Each session's summary document carries, in the
metadata the dataset listing exposes, the items the session left open
(``opened_items``: ``{"id", "text"}``) and the ids of earlier sessions' items it
resolved (``closed_items``); the server decides both when it summarises the
session. The project's worklist is every opened item of the project's summaries
that no summary closed. This module only reads it, and nothing is decided here:
a server with ``coding_memory_v1`` returns the list with the project's lessons
(``_coding_read``, the request the session-start lessons already made); from a
server without it, the list is worked out from one dataset listing
(``open_items``).

``at_start`` renders the list for SessionStart. It fails quiet: no list, one
line in ``hook.log``.
"""

from __future__ import annotations

import time

import _coding_memory
import _coding_read
from _plugin_common import hook_log

SUMMARY_TYPE = "session_summary"
#: Characters the items may take in the model's context at session start; items
#: past it are counted, not listed.
CONTEXT_CAP = 1800
#: Items in the user-visible message; the rest are counted.
MESSAGE_ITEMS = 5
#: Characters of an item in the user-visible message.
MESSAGE_CHARS = 100
TITLE = "Open items from earlier sessions in this project (Cognee worklist)"
HOW_IT_CLOSES = (
    "An item leaves this list when a later session's summary shows it done or dropped: "
    "say so in your answer when you finish or drop one."
)


def open_items(rows: list, project: list) -> list:
    """The project's open items from the dataset listing, newest first: ``{"id",
    "text", "session_id", "updated_at"}`` for every item a summary of the project
    opened and none closed."""
    opened: list = []
    closed: set = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        metadata = row.get("externalMetadata", row.get("external_metadata"))
        if not isinstance(metadata, dict) or metadata.get("summary_type") != SUMMARY_TYPE:
            continue
        if not _coding_memory._project_ok(metadata, project):
            continue
        closed.update(str(item) for item in metadata.get("closed_items") or [])
        for item in metadata.get("opened_items") or []:
            if isinstance(item, dict) and item.get("id") and str(item.get("text") or "").strip():
                opened.append(
                    {
                        "id": str(item["id"]),
                        "text": " ".join(str(item["text"]).split()),
                        "session_id": str(metadata.get("session_id") or ""),
                        "updated_at": str(metadata.get("updated_at") or ""),
                    }
                )
    items = [item for item in opened if item["id"] not in closed]
    items.sort(key=lambda item: item["updated_at"], reverse=True)
    return items


def _rows(dataset: str, deadline: float) -> list:
    """Every row of the dataset listing (the paging ``_coding_memory.list_lessons``
    uses; that function returns lessons only, so the listing is read again here)."""
    from _plugin_common import _json_http_request

    dataset_id = _coding_memory.resolve_dataset_id(dataset, deadline)
    if not dataset_id:
        return []
    rows: list = []
    size = _coding_memory.LISTING_PAGE_SIZE
    for page in range(_coding_memory.MAX_LISTING_PAGES):
        if time.monotonic() >= deadline:
            break
        batch = _json_http_request(
            "/api/v1/datasets/{}/data?limit={}&offset={}".format(dataset_id, size, page * size),
            None,
            method="GET",
            timeout=_coding_memory._remaining(deadline),
        )
        batch = batch if isinstance(batch, list) else []
        rows.extend(batch)
        if len(batch) < size:
            break
    return rows


def _line(item: dict) -> str:
    date = item["updated_at"][:10]
    return (
        "- %s (open since the session of %s)" % (item["text"], date)
        if date
        else ("- " + item["text"])
    )


def _short(text: str) -> str:
    return text if len(text) <= MESSAGE_CHARS else text[: MESSAGE_CHARS - 1].rstrip() + "…"


def at_start(cwd: str, deadline: float) -> dict:
    """``{"context", "message", "items"}`` for SessionStart, or {} without open items."""
    try:
        session_id, dataset = _coding_memory._session()
        if not dataset or time.monotonic() >= deadline:
            return {}
        project = _coding_memory.project_scope(dataset, session_id, cwd)
        reader = _coding_memory._reader()
        if reader is not None:
            items = reader.read(dataset, project, deadline)["worklist"]
        else:
            items = open_items(_rows(dataset, deadline), project)
        if not items:
            return {}
        lines, used = [], 0
        for item in items:
            line = _line(item)
            if used + len(line) + 1 > CONTEXT_CAP:
                break
            lines.append(line)
            used += len(line) + 1
        if not lines:
            return {}
        left = len(items) - len(lines)
        context = ["%s, %d:" % (TITLE, len(items)), *lines]
        if left:
            context.append("… %d more open items not listed" % left)
        context.append(HOW_IT_CLOSES)
        shown = items[:MESSAGE_ITEMS]
        message = [
            "Cognee: %d open %s from earlier sessions"
            % (len(items), "item" if len(items) == 1 else "items"),
            *("- " + _short(item["text"]) for item in shown),
        ]
        if len(items) > len(shown):
            message.append("… %d more" % (len(items) - len(shown)))
        hook_log(
            "coding_worklist",
            {"open": len(items), "listed": len(lines), "items": [item["id"] for item in items]},
        )
        return {"context": "\n".join(context), "message": "\n".join(message), "items": len(items)}
    except _coding_read.ReadFailed:
        return {}
    except Exception as exc:
        hook_log("coding_worklist_failed", {"error": str(exc)[:200]})
        return {}
