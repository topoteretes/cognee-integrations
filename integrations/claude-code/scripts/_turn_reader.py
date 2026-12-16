"""What happened in the turn that just ended, read from the transcript (SDK-2027).

The Stop hook is synchronous, so it cannot parse a long session's whole
transcript the way the capture does (``_coding_memory.parse_claude``).
``read_turn`` reads the main transcript from its end, a window at a time, until
it holds the user's last request, and then only the subagent transcripts written
since that request.

It returns ``{"request_time", "texts", "calls", "last_record"}``: every text
Claude and its subagents wrote in the turn, and every finished tool call as
``{"id", "name", "input", "output", "is_error", "exit_code", "time"}``, oldest
first. ``exit_code`` is 0 for a call that did not fail and None when a failure
names none (a call that never ran: denied or blocked). ``last_record`` is the
uuid of the last main-transcript record read; the next call passes it as
``after`` and reads only what came later.

The turn starts at the earliest time its records carry. Claude Code writes some
records without one (``api-request-blob``, ``last-prompt``, ``mode``…), and a
turn that a subagent's report started often begins with such a record. The
subagents' work counts from the time of the record an earlier Stop read last
(``after``): a subagent in the background works between two turns, before the
report that starts the next one. Without that mark, from the turn's start, and a
turn whose records carry no time reads no subagent transcript (SDK-2158).
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from _coding_memory import _EXIT_CODE_RE, _NOT_A_REQUEST, _block_text, _claude_files

#: Bytes of the main transcript read first, and how much more each further try reads.
WINDOW_BYTES = 4 * 1024 * 1024
WINDOW_GROWTH = 4
#: A subagent transcript larger than this is read from its end only.
SUBAGENT_BYTES = 8 * 1024 * 1024


def _records(path: Path, last_bytes: int | None = None) -> tuple[list, bool]:
    """The records of ``path``, or of its last ``last_bytes``; whether that is all of it."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            whole = last_bytes is None or last_bytes >= size
            if not whole:
                handle.seek(size - last_bytes)
                handle.readline()  # the rest of a record cut by the window
            raw = handle.read()
    except OSError:
        return [], True
    records = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("forkedFrom") is None:
            records.append(item)
    return records, whole


def _is_request(item: dict) -> bool:
    """A prompt the user typed in the main conversation (not a tool result or a notice)."""
    if item.get("type") != "user" or item.get("isMeta") or item.get("isSidechain"):
        return False
    if item.get("isCompactSummary"):
        return False
    message = item.get("message") if isinstance(item.get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "tool_result" for block in content
    ):
        return False
    text = _block_text(content).strip()
    return bool(text) and not text.startswith(_NOT_A_REQUEST)


def _time_at(records: list, index: int) -> str:
    """The time of ``records[index]``, or of the nearest record before it that has one."""
    for item in reversed(records[: index + 1]):
        if item.get("timestamp"):
            return str(item["timestamp"])
    return ""


def _since_last_request(transcript: Path, after: str = "") -> tuple:
    """``(records, mark time)``: the main transcript's records from the user's last
    request on, and the time of the record ``after`` names ("" when it is not found).

    ``after`` is the uuid of the last record an earlier Stop read. A turn that a
    task notification or a message from another session started has no request
    of its own, so the last request is the earlier turn's: the records after
    ``after`` are this turn's, and nothing is read twice.
    """
    window = WINDOW_BYTES
    while True:
        records, whole = _records(transcript, window)
        mark = -1
        if after:
            for index in range(len(records) - 1, -1, -1):
                if records[index].get("uuid") == after:
                    mark = index
                    break
        marked = _time_at(records, mark) if mark >= 0 else ""
        for index in range(len(records) - 1, -1, -1):
            if _is_request(records[index]):
                return records[max(index, mark + 1) :], marked
            if index <= mark:
                return records[mark + 1 :], marked
        if mark >= 0:
            return records[mark + 1 :], marked
        if whole:
            return [], ""
        window *= WINDOW_GROWTH


def _epoch(stamp: str) -> float:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _collect(records: list, since: str, texts: list, uses: dict, results: dict) -> None:
    for item in records:
        stamp = str(item.get("timestamp") or "")
        if since and stamp and stamp < since:
            continue
        message = item.get("message") if isinstance(item.get("message"), dict) else {}
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if item.get("type") == "assistant" and kind == "text":
                if str(block.get("text") or "").strip():
                    texts.append(str(block["text"]))
            elif item.get("type") == "assistant" and kind == "tool_use" and block.get("id"):
                uses[str(block["id"])] = {
                    "name": str(block.get("name") or "unknown"),
                    "input": block.get("input"),
                }
            elif item.get("type") == "user" and kind == "tool_result":
                tool_id = str(block.get("tool_use_id") or "")
                if tool_id:
                    output = block.get("content")
                    results[tool_id] = {
                        "output": output if isinstance(output, str) else _block_text(output),
                        "is_error": bool(block.get("is_error")),
                        "time": stamp,
                    }


def _first_time(records: list) -> str:
    """The earliest timestamp of ``records``; records without one are left out."""
    stamps = [str(item.get("timestamp") or "") for item in records]
    return min((stamp for stamp in stamps if stamp), default="")


def read_turn(transcript_path: str, after: str = "") -> dict:
    """The texts and tool calls of the turn that just ended; see the module docstring.

    ``after``: the ``last_record`` an earlier call returned, so that a turn without
    a request of its own does not read the earlier turn again.
    """
    empty = {"request_time": "", "texts": [], "calls": [], "last_record": after}
    transcript = Path(str(transcript_path or "")).expanduser()
    if not transcript.is_file():
        return empty
    main, marked = _since_last_request(transcript, after)
    if not main:
        return empty
    since = _first_time(main)
    last_record = next((str(item["uuid"]) for item in reversed(main) if item.get("uuid")), after)
    texts: list = []
    uses: dict = {}
    results: dict = {}
    _collect(main, "", texts, uses, results)
    # The subagents' work counts from where the earlier Stop stopped reading: a
    # subagent in the background works between two turns, and the turn its report
    # starts begins after that work (SDK-2158). Without that mark, from the turn's start.
    subagents_since = marked or since
    started = _epoch(subagents_since)
    # Without a start, every subagent transcript of the session would count as this turn's.
    for path in _claude_files(transcript)[1:] if started else []:
        try:
            if started and os.path.getmtime(path) < started - 1:
                continue
        except OSError:
            continue
        records, _whole = _records(path, SUBAGENT_BYTES)
        _collect(records, subagents_since, texts, uses, results)
    calls = []
    for tool_id, result in results.items():
        use = uses.get(tool_id)
        if not use:
            continue
        call = {"id": tool_id, **use, **result, "exit_code": None if result["is_error"] else 0}
        output = call["output"]
        if call["is_error"] and call["name"] == "Bash" and isinstance(output, str):
            match = _EXIT_CODE_RE.match(output)
            if match:
                call["exit_code"] = int(match.group(1))
                call["output"] = output[match.end() :]
        calls.append(call)
    calls.sort(key=lambda call: call["time"])
    return {"request_time": since, "texts": texts, "calls": calls, "last_record": last_record}
