#!/usr/bin/env python3
"""Code-analysis findings about one file, for the Read and the Edit hook.

enola's explainers write findings (a query in a loop, a function nothing
references, an import cycle) when a repository is indexed, and the server keeps
them in the code graph. ``file-context.py`` and ``edit-guidance.py`` print the
ones about the file at hand, as sections of the context each already injects.

One request per file and session: the ``insights`` CODE operation with
``file`` (the findings citing a fact of that file or the module declaring its
facts), ``sources`` (the explainers of ``COGNEE_FILE_FINDINGS``) and
``informational: false``. The parsed answer is kept in the session's directory,
so an edit of a file the session read asks nothing. It is asked again after a
re-index.

A server without the ``file`` filter ignores it and answers every finding of
the repository, without the ``file`` key a filtering server returns. That
answer is discarded and the server remembered (an hour, as for an unknown CODE
operation): no findings are shown and no request is made meanwhile.

What is shown when (the injection ledger, cleared by a compaction or /clear):

* on Read, the file's findings, whenever ``file-context.py`` gives the file
  its context (its own once-per-file marker);
* before an Edit, a finding not shown yet for the file in this session, and a
  finding about the code the edit replaces even when a Read showed it, once.

Line numbers are those of the last index. Every failure is quiet: no section,
and one ``file_findings_skipped`` line in ``hook.log``.
"""

from __future__ import annotations

import os
import time

import _code_analysis
import _injection_ledger
from _plugin_common import hook_log

ENV_FINDINGS = "COGNEE_FILE_FINDINGS"
#: The explainers shown by default: about code in the file, and something to
#: act on while reading or changing it. See the README for the ones left out.
DEFAULT_EXPLAINERS = (
    "query-loops",
    "performance",
    "complexity-outliers",
    "god-class",
    "hotspots",
    "dead-code",
    "dead-methods",
    "cycles",
    "final-inheritance",
    "constraints",
    "intent",
    "layers",
    "packwerk",
)
#: Explainers that report a breach of an architecture rule: these findings rank
#: with the declared rules and the lessons, above the other findings.
RULE_EXPLAINERS = frozenset({"constraints", "intent", "layers", "packwerk"})
_OFF = frozenset({"0", "false", "no", "off", "none"})
#: The capability a server has when ``insights`` takes ``file``.
CAPABILITY = "insights:file"
#: Below this much of a hook's budget a request cannot return anything useful.
MIN_TIMEOUT = 0.3
#: Names listed after a finding that does not name them in its title.
NAMES_PER_FINDING = 3
#: Kept free in the injection limit for the "not shown" lines.
NOT_SHOWN_RESERVE = 300
STALE_NOTE = (
    "(This file changed after the code graph was last indexed: "
    "line numbers may have shifted — trust the file.)"
)
RULES_TITLE = "Architecture rule findings about this file (code analysis, enola):"
EDIT_TITLE = "Findings about the code this edit changes (code analysis, enola):"
FILE_TITLE = "Findings about this file (code analysis, enola):"
OTHER_TITLE = "Other findings about this file (code analysis, enola):"
_EDITED_MARK = " (in the code this edit changes)"


def explainers() -> list:
    """The explainers to show findings of; [] when the section is turned off."""
    raw = os.environ.get(ENV_FINDINGS, "").strip().lower()
    if raw in _OFF:
        return []
    return [name.strip() for name in raw.split(",") if name.strip()] or list(DEFAULT_EXPLAINERS)


def edited_since_index(file_path: str, last_index_at: object) -> bool:
    """Whether the file changed after the code graph's snapshot of its repo.

    ``last_index_at`` is stamped before the server reads the tree (first index
    and every Stop-hook re-index alike), so an mtime past it means the graph
    predates the file on disk: symbols likely still hold, line numbers may not.
    Unknown on either side (no stamp, unreadable file) is "not edited" — the
    note is a hint, and a missing hint only restores the pre-note behaviour.
    A re-index that was submitted but is still processing server-side is not
    caught; the stamp cannot tell submitted from done.
    """
    try:
        stamp = float(last_index_at or 0)
        return stamp > 0 and os.stat(file_path).st_mtime > stamp
    except (TypeError, ValueError, OSError):
        return False


def _runtime() -> dict:
    from _plugin_common import _api_key, _local_api_url

    return {"service_url": _local_api_url(), "api_key": _api_key()}


# -- The findings of a file ----------------------------------------------------------


def _short(name: str) -> str:
    """``pkg/mod.Class.method`` -> ``Class.method``: the name without its module."""
    tail = name.rsplit("/", 1)[-1]
    return tail.split(".", 1)[1] if "." in tail else tail


def _listed(names: list) -> str:
    more = len(names) - NAMES_PER_FINDING
    return ", ".join(names[:NAMES_PER_FINDING]) + (" (+%d more)" % more if more > 0 else "")


def _line(insight: dict, rel: str) -> tuple:
    """``(text, spans)``: the finding as one line, and the line spans of the
    facts of ``rel`` it cites (``[start, end]``, as of the last index)."""
    properties = insight.get("properties") if isinstance(insight.get("properties"), dict) else {}
    title = " ".join(str(insight.get("name") or "").split())
    evidence = [fact for fact in insight.get("evidence") or [] if isinstance(fact, dict)]
    in_file = [f for f in evidence if f.get("file") == rel and f.get("kind") != "module"]
    in_file.sort(key=lambda f: (int(f.get("line") or 0), str(f.get("name") or "")))
    spans, places, named = [], [], False
    for fact in in_file:
        name, line = str(fact.get("name") or ""), fact.get("line")
        if isinstance(line, int) and not isinstance(line, bool):
            end = fact.get("end_line")
            spans.append([line, end if isinstance(end, int) and end >= line else line])
        place = _short(name) + (":%d" % line if isinstance(line, int) else "")
        if name and name in title:
            title, named = title.replace(name, place, 1), True
        elif name != rel:
            places.append(place)
    if not in_file:
        # Cited through the file's module (a cycle names modules, not files).
        places = [str(f.get("name")) for f in evidence if f.get("kind") == "module"]
        places = [name for name in places if name not in title]
        if places:
            title += ": " + _listed(places)
    elif places:
        title += " (%s %s)" % ("also at" if named else "at", _listed(places))
    confidence = properties.get("confidence")
    doubt = ""
    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) and confidence < 1:
        doubt = " (confidence %g, may be wrong)" % confidence
    return "  - [%s] %s%s" % (properties.get("source") or "unknown", title, doubt), spans


def parse(raw: dict, rel: str) -> dict:
    """``{"findings", "more"}`` of an ``insights`` answer for ``rel``: per
    finding ``id``, ``source``, ``line`` (its text) and ``spans``, in the
    server's order (most confident first); ``more`` counts the findings past
    the server's page."""
    findings = []
    for insight in raw.get("insights") or []:
        if not isinstance(insight, dict) or not insight.get("name"):
            continue
        properties = insight.get("properties")
        text, spans = _line(insight, rel)
        findings.append(
            {
                "id": str(insight.get("id") or text),
                "source": str((properties if isinstance(properties, dict) else {}).get("source")),
                "line": text,
                "spans": spans,
            }
        )
    try:
        total = int(raw.get("total") or 0)
    except (TypeError, ValueError):
        total = 0
    return {"findings": findings, "more": max(0, total - len(raw.get("insights") or []))}


def _cache_path(session_key: str):
    return _injection_ledger.session_dir(session_key) / "file-findings.json"


def _skipped(reason: str, **detail) -> None:
    hook_log("file_findings_skipped", {"reason": reason, **detail})


def load(session_key: str, file_path: str, target: dict, deadline: float, opener=None):
    """``{"findings", "more"}`` for the file of ``target`` (``dataset``, ``rel``,
    ``last_index_at``), from the session's copy or one request inside
    ``deadline``. None when there is nothing to read them from: turned off, or
    (logged) an older server, no time left, a failed request."""
    sources = explainers()
    if not sources:
        return None
    stamp = [target.get("last_index_at"), sources]
    cache = _code_analysis.read_json(_cache_path(session_key))
    kept = cache.get(file_path)
    if isinstance(kept, dict) and kept.get("stamp") == stamp:
        return kept
    rt = _runtime()
    if not (
        _code_analysis.operation_known(rt, "insights")
        and _code_analysis.operation_known(rt, CAPABILITY)
    ):
        return _skipped("older_server")
    remaining = deadline - time.monotonic()
    if remaining < MIN_TIMEOUT:
        return _skipped("no_time")
    from _deadlines import bounded_call

    started = time.monotonic()
    query = {
        "operation": "insights",
        "file": target["rel"],
        "sources": sources,
        "informational": False,
    }
    try:
        answer = bounded_call(
            lambda: _code_analysis.code_operation(
                rt, target["dataset"], query, timeout=remaining, opener=opener
            ),
            remaining,
        )
    except TimeoutError:
        return _skipped("request_failed", code="timeout")
    if not answer["ok"]:
        return _skipped("request_failed", code=str(answer["code"]))
    if answer["raw"].get("file") != target["rel"]:
        _code_analysis.operation_unsupported(rt, CAPABILITY)
        return _skipped("older_server")
    found = {**parse(answer["raw"], target["rel"]), "stamp": stamp}
    found["request_ms"] = int((time.monotonic() - started) * 1000)
    cache[file_path] = found
    _code_analysis.write_json(_cache_path(session_key), cache)
    return found


# -- What an edit replaces -------------------------------------------------------------


def edit_ranges(tool_name: str, tool_input: dict, file_path: str) -> list:
    """The 1-based line ranges ``Edit``/``MultiEdit`` replaces in the file as it
    is now. [] when that cannot be told: a ``Write`` (the whole file), text the
    file does not hold, an unreadable file."""
    if tool_name not in ("Edit", "MultiEdit"):
        return []
    from _symbol_stamps import _line_ranges

    try:
        with open(file_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return []
    edits = tool_input.get("edits") if tool_name == "MultiEdit" else [tool_input]
    ranges = []
    for edit in edits if isinstance(edits, list) else []:
        if isinstance(edit, dict):
            ranges.extend(
                _line_ranges(text, str(edit.get("old_string") or ""), bool(edit.get("replace_all")))
            )
    return ranges


def _touched(finding: dict, ranges: list) -> bool:
    return any(
        start <= last and first <= end for start, end in finding["spans"] for first, last in ranges
    )


# -- Sections ------------------------------------------------------------------------


def _sections(edited: list, others: list, general: int, note: str) -> list:
    """``fit_sections`` sections for the findings about the edited code and the
    others: rule findings at priority 4 (with the declared rules and the
    lessons), those about the edited code at 3, the rest at ``general``."""
    rules = [f["line"] + _EDITED_MARK for f in edited if f["source"] in RULE_EXPLAINERS]
    rules += [f["line"] for f in others if f["source"] in RULE_EXPLAINERS]
    focus = [f["line"] for f in edited if f["source"] not in RULE_EXPLAINERS]
    rest = [f["line"] for f in others if f["source"] not in RULE_EXPLAINERS]
    sections = [
        {"title": RULES_TITLE, "entries": rules, "priority": 4},
        {"title": EDIT_TITLE, "entries": focus, "priority": 3},
        {"title": OTHER_TITLE if focus else FILE_TITLE, "entries": rest, "priority": general},
    ]
    sections = [{**section, "separator": "\n"} for section in sections if section["entries"]]
    if sections and note:
        sections[0]["title"] += "\n" + note
    return sections


def for_read(found: dict, note: str = "") -> dict:
    """The sections of a Read: every finding of the file, above the symbol map
    and below the lessons. ``note`` is the stale-index note when the symbol
    map did not carry it."""
    return {
        "sections": _sections([], found["findings"], 3, note),
        "earlier": 0,
        "edited": 0,
        "found": found["findings"],
        "more": found["more"],
    }


def for_edit(found: dict, ranges: list, session_key: str, file_path: str, note: str = "") -> dict:
    """The sections before an edit replacing ``ranges``: the findings about
    that code not yet shown before an edit, then the file's findings the
    session has not been shown. ``earlier`` counts the ones left out as shown."""
    shown = _injection_ledger.findings_shown(session_key, file_path)
    edited = [f for f in found["findings"] if _touched(f, ranges) and shown.get(f["id"]) != "edit"]
    ids = {f["id"] for f in edited}
    others = [f for f in found["findings"] if f["id"] not in ids and f["id"] not in shown]
    return {
        "sections": _sections(edited, others, 2, note),
        "earlier": len(found["findings"]) - len(edited) - len(others),
        "edited": len(edited),
        "found": found["findings"],
        "more": found["more"],
    }


def close(view: dict, fitted: str, budget: dict, session_key: str, file_path: str, when: str):
    """``(text, stats)`` once ``fit_sections`` placed the sections of ``view``:
    the findings it kept are recorded as shown (``when``: read or edit), and
    what was left out is counted in lines after ``fitted``."""
    offered = {entry for section in view["sections"] for entry in section["entries"]}
    kept = offered & set(budget["entries"])
    cut = len(offered) - len(kept)
    stats = {"findings": len(kept), "findings_cut": cut, "findings_found": len(view["found"])}
    ids = [f["id"] for f in view["found"] if kept & {f["line"], f["line"] + _EDITED_MARK}]
    try:
        if ids:
            _injection_ledger.mark_findings_shown(session_key, file_path, ids, when)
    except (OSError, ValueError) as exc:
        hook_log("file_findings_skipped", {"reason": "ledger", "error": str(exc)[:200]})
    if cut:
        fitted += "\n… %d more finding(s) not shown (injection limit)" % cut
    if view["more"]:
        fitted += "\n… %d more finding(s) about this file not shown (first %d fetched)" % (
            view["more"],
            len(view["found"]),
        )
    if view["earlier"]:
        fitted += (
            "\n… %d other finding(s) about this file were shown earlier in this session"
            % view["earlier"]
        )
    return fitted, stats
