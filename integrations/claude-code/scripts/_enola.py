"""Ask enola, the code analyser, about a checkout through the Cognee server (SDK-2025).

The local Cognee server keeps one enola process per checkout (cognee SDK-2021).
``ask_enola`` sends it one tool call through ``POST /api/v1/enola/call`` and waits at
most ``_server_wait``'s 2 s. ``request_enola_refresh`` asks for a new index of a
checkout, which the server builds in the background; a session asks at its start, so
that the first question does not wait for the checkout to load, and a read hook asks
when it finds the index older than the files.

enola cannot answer when the server does not read this disk (Cognee Cloud), when it
does not accept local paths (``ACCEPT_LOCAL_FILE_PATH``), or when it predates these
routes and answers 404. None of that is a failure: the caller gets ``available``
false, logs nothing to chat, and lets its tool call through.

The ``parse_*`` functions read enola's answers: markdown for ``explore``, JSON for
``locate``. They are held to answers recorded from enola 0.5.4
(``tests/fixtures/enola_answers.json``) and return nothing for a text they do not
recognise, so a changed format costs an answer and never an error.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
from pathlib import Path
from typing import NamedTuple

import _server_wait
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_STATE = Path.home() / ".cognee-plugin" / "claude-code" / "enola.json"
#: After a server could not answer for a checkout, it is not asked again for this long.
UNAVAILABLE_SECONDS = 300
CALL_PATH = "/api/v1/enola/call"
REFRESH_PATH = "/api/v1/enola/refresh"


class EnolaAnswer(NamedTuple):
    """What enola said about one tool call.

    ``available`` is false when enola could not be asked or did not answer in time;
    ``line`` is then the session's first late line, if this is it. ``is_error`` is
    enola's own "no": it knows the checkout and has nothing for this question, such
    as a name it does not know. ``text`` is its markdown or JSON.
    """

    available: bool = False
    is_error: bool = False
    text: str = ""
    line: str = ""


def _read_state() -> dict:
    try:
        data = json.loads(_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _note(checkout: str, what: str) -> None:
    """Keep the time of a refresh request, or of an answer the server could not give."""
    from _injection_ledger import atomic_json

    state = _read_state()
    entry = state.get(checkout) if isinstance(state.get(checkout), dict) else {}
    atomic_json(_STATE, {**state, checkout: {**entry, what: time.time()}})


def _noted(checkout: str, what: str) -> float:
    entry = _read_state().get(checkout)
    try:
        return float(entry.get(what) or 0) if isinstance(entry, dict) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _log_unavailable(
    checkout: str, tool: str, reason: str, *, pause: bool = True, **detail
) -> None:
    """Log that the server could not answer, and do not ask it again for a while.

    A server from before these routes answers 404 to every question: without the
    pause each search would ask it, and log it, again. A server that nothing reached
    (``pause`` false) may only be starting, as at the start of a session.
    """
    append_event(_HOOK_LOG, "_enola", "unavailable", tool=tool, reason=reason, **detail)
    if pause:
        _note(checkout, "unavailable")


def _log_request_error(checkout: str, tool: str, error: Exception) -> None:
    answered = isinstance(error, urllib.error.HTTPError)
    _log_unavailable(checkout, tool, "http_error", pause=answered, error=str(error)[:200])


def _was_unavailable_lately(checkout: str) -> bool:
    return time.time() - _noted(checkout, "unavailable") < UNAVAILABLE_SECONDS


def _server_reads_this_disk(common) -> bool:
    from _code_graph import service_is_local

    return service_is_local(common._normalize_service_url(common._local_api_url()))


def ask_enola(
    checkout: str,
    tool: str,
    arguments: dict,
    *,
    session_id: str,
    prompt_id: str = "",
    agent_id: str = "",
    instead: str,
    seconds: float | None = None,
) -> EnolaAnswer:
    """Call one enola ``tool`` for ``checkout`` and wait at most 2 s for its answer.

    ``instead`` says what happened in place of the answer, for the late line:
    "this search went through unchanged". ``seconds`` is what is left of the limit
    when a hook asks more than one question.
    """
    common = _server_wait.load_plugin_common()
    if not _server_reads_this_disk(common) or _was_unavailable_lately(checkout):
        return EnolaAnswer()  # a state, not an event: nothing is logged per call

    def request():
        return common._json_http_request(
            CALL_PATH,
            {"checkout": checkout, "tool": tool, "arguments": arguments},
            timeout=_server_wait.wait_seconds() if seconds is None else max(seconds, 0.05),
        )

    try:
        answer = _server_wait.read_within_limit(
            request,
            session_id=session_id,
            prompt_id=prompt_id,
            agent_id=agent_id,
            waited_for="the code index",
            instead=instead,
            seconds=seconds,
            limit_named=_server_wait.wait_seconds(),
        )
    except Exception as exc:  # a server without these routes (404), or one that is down
        _log_request_error(checkout, tool, exc)
        return EnolaAnswer()
    if answer.late:
        return EnolaAnswer(line=answer.line)
    body = answer.value if isinstance(answer.value, dict) else {}
    if not body.get("available"):
        reason = str(body.get("reason") or "")[:200]
        _log_unavailable(checkout, tool, "available_false", server_reason=reason)
        return EnolaAnswer()
    return EnolaAnswer(True, bool(body.get("is_error")), str(body.get("text") or ""))


def request_enola_refresh(checkout: str) -> bool:
    """Ask the server for a new index of ``checkout``; True when it took the request.

    The server answers at once and builds the index in the background, and enola
    answers from the earlier index meanwhile. So a request says nothing about the age
    of an answer: ``parse_snapshot_time`` of a ``snapshot_receipt`` does.
    """
    common = _server_wait.load_plugin_common()
    if not _server_reads_this_disk(common) or _was_unavailable_lately(checkout):
        return False
    try:
        body = common._json_http_request(
            REFRESH_PATH, {"checkout": checkout}, timeout=_server_wait.wait_seconds()
        )
    except Exception as exc:
        _log_request_error(checkout, "refresh", exc)
        return False
    if not (isinstance(body, dict) and body.get("available")):
        reason = str((body or {}).get("reason") or "")[:200] if isinstance(body, dict) else ""
        _log_unavailable(checkout, "refresh", "available_false", server_reason=reason)
        return False
    return True


# ---------------------------------------------------------------------------
# Reading enola's answers
# ---------------------------------------------------------------------------


class Definition(NamedTuple):
    """One place a name is defined, and the symbols or files that use it."""

    name: str  # app/queue.send_batch
    file: str
    line: int
    kind: str
    used_by: tuple = ()


class Symbol(NamedTuple):
    """One symbol of a file or of the repository: its qualified name and where it starts."""

    name: str
    kind: str
    line: int
    file: str = ""


class Overview(NamedTuple):
    """``explore .``: the repository's modules, its key symbols, and how many files it has."""

    modules: tuple = ()
    symbols: tuple = ()
    files: int = 0


_BLOCK = re.compile(r"^## (?P<name>\S+)\s*$", re.MULTILINE)
_FIELD = re.compile(r"^- (File|Line|Kind): (.+)$", re.MULTILINE)
_USED_BY = re.compile(r"^- (?P<name>\S+) \(", re.MULTILINE)
_FILE_SYMBOL = re.compile(
    r"^- \*\*(?P<name>[^*]+)\*\* \(line (?P<line>\d+)\) \[(?P<kind>[^\]]+)\]", re.MULTILINE
)
_TABLE_ROW = re.compile(
    r"^\| (?P<name>[^|]+?) \| (?P<kind>[^|]+?) \| (?P<file>[^|]+?) \| (?P<line>\d+) \|$",
    re.MULTILINE,
)


def _section(text: str, heading: str) -> str:
    """The text under a ``heading`` (``### Referenced By``), up to the next heading or rule."""
    start = text.find(heading)
    if start < 0:
        return ""
    body = text[start + len(heading) :]
    end = re.search(r"^(#{1,3} |---\s*$)", body, re.MULTILINE)
    return body[: end.start()] if end else body


def short_name(qualified: str) -> str:
    """``send_batch`` of ``app/queue.send_batch``; ``drain`` of ``app/queue.UploadQueue.drain``."""
    return qualified.rsplit("/", 1)[-1].rsplit(".", 1)[-1]


def parse_definitions(text: str, name: str) -> list:
    """The definitions of exactly ``name`` in the answer of ``explore`` for it.

    enola also answers with names that only contain the text asked for (``_send`` and
    ``send_batch`` for ``send``). Those are not this name, and are left out.
    """
    starts = list(_BLOCK.finditer(text))
    found = []
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(text)
        block = text[match.start() : end]
        fields = dict(_FIELD.findall(block))
        if short_name(match.group("name")) != name or not fields.get("Line", "").isdigit():
            continue
        used_by = tuple(
            m.group("name") for m in _USED_BY.finditer(_section(block, "### Referenced By"))
        )
        found.append(
            Definition(
                match.group("name"),
                fields.get("File", ""),
                int(fields["Line"]),
                fields.get("Kind", ""),
                used_by,
            )
        )
    return found


def parse_locations(text: str) -> dict:
    """``{name: (file, line)}`` from ``locate``, for each name it found exactly once."""
    try:
        names = json.loads(text).get("names") or []
    except (ValueError, AttributeError):
        return {}
    found = {}
    for entry in names:
        if not isinstance(entry, dict):
            continue
        symbols = entry.get("symbols")
        if entry.get("match") == "one" and symbols:
            try:
                found[str(entry["name"])] = (str(symbols[0]["file"]), int(symbols[0]["line"]))
            except (KeyError, TypeError, ValueError):
                continue
    return found


def parse_file_symbols(text: str) -> list:
    """The symbols of one file, in the order of ``explore <file>``: classes, methods, functions."""
    listed = _section(text, "## Symbols")
    return [
        Symbol(m.group("name"), m.group("kind"), int(m.group("line")))
        for m in _FILE_SYMBOL.finditer(listed)
    ]


_GENERATED = re.compile(r"\*\*Generated:\*\* (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")


def parse_snapshot_time(text: str) -> float:
    """When enola built the index it answers from, in epoch seconds; 0 when unknown.

    Read from the answer of ``snapshot_receipt``, which dates the index to the second.
    """
    import calendar

    match = _GENERATED.search(text or "")
    if not match:
        return 0.0
    return float(calendar.timegm(time.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ")))


def parse_overview(text: str) -> Overview:
    """Modules, key symbols and the number of files from ``explore .``."""
    modules = tuple(
        line[2:].strip()
        for line in _section(text, "## Modules").splitlines()
        if line.startswith("- ")
    )
    symbols = tuple(
        Symbol(m.group("name"), m.group("kind"), int(m.group("line")), m.group("file"))
        for m in _TABLE_ROW.finditer(_section(text, "## Key Symbols"))
    )
    files = re.search(r"^- Files: (\d+)$", text, re.MULTILINE)
    return Overview(modules, symbols, int(files.group(1)) if files else 0)
