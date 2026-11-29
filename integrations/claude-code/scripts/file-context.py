#!/usr/bin/env python3
"""PreToolUse(Read) hook: file-scoped memory for the file about to be read.

Fires on Claude Code's ``Read`` tool and returns ``additionalContext`` — what the
code graph knows about that file (symbols with line numbers, what they call,
imports), the coding lessons earlier sessions left about it, and, optionally,
what the knowledge graph remembers about it. The
model sees the map before the territory: it can jump to the right line
instead of scrolling, and it knows which other files the read one leans on.

The context is additive: it never modifies the read, never raises, and prints
nothing when there is nothing to say. Bounded by
``COGNEE_FILE_CONTEXT_BUDGET`` (seconds) so a slow server cannot stall the
read; a Read the model does dozens of times per turn cannot afford more.

Gates, in order (each logs ``file_context_skipped`` with its reason):

* off — ``COGNEE_FILE_CONTEXT`` is false;
* not a file path (``Read`` on a notebook cell, a directory, an image);
* sensitive path (``.env``, keys, credentials — the capture deny list);
* seen — the same session already got context for this path within
  ``COGNEE_FILE_CONTEXT_TTL`` seconds (default 30 min): the model has it;
* server known down (connection marker in a definitive failure state) or the
  shared circuit breaker is open;
* no lane — the file is outside every indexed repo AND the graph lane is off.

Lanes (``COGNEE_FILE_CONTEXT_SCOPES``, default ``code,lessons``):

* ``code`` — deterministic ``query_facts`` filtered to the file, against the
  indexed repo's own dataset (``/code-index`` must have run for the repo);
* ``lessons`` — coding memory's lessons that name the file or a symbol in it
  (``_coding_lessons.for_file``), from what the session already read; each line opens with
  the symbols it is about, so it reads against the code lane's symbol map.
  Needs coding memory on; works without an indexed repo;
* ``graph`` — a HYBRID_COMPLETION recall over the session dataset with the
  path as the query: notes, decisions and prior-session facts about the file.
  Off by default: it is an LLM-free vector+graph search, but it costs a graph
  round trip on every first read of a file.

Findings (``COGNEE_FILE_FINDINGS``, a comma list of enola explainers, ``off``
for none): for a file of an indexed repo, the code-analysis findings about it
(a query in a loop, a function nothing references, a cycle its package takes
part in), one more request inside what is left of the budget
(``_file_findings``). Dropped, with one log line, when no time is left, the
request fails or the server is older than the ``file`` filter of ``insights``.

Read gate (``COGNEE_READ_GATE``, on by default): the one case where the hook
refuses a Read. A whole-file read (no ``offset``/``limit``) of a file of
``COGNEE_READ_GATE_BYTES`` (32 KB) or more is refused when the same session
already read the whole file, the file has not changed since (size and
modification time), and the context was not compacted or cleared in between.
The refusal tells the model to read a range, and that repeating the Read goes
through: a refusal is never given twice in a row for a file, so a model that
does need the file again gets it on the second try. Reads are kept per agent
when the payload names one (a subagent has its own context). Images, PDFs and
notebooks are left alone. Any failure lets the read through.

Output: ``{"hookSpecificOutput": {"hookEventName": "PreToolUse",
"additionalContext": ...}}`` — the documented PreToolUse shape; a refusal is
``permissionDecision: "deny"`` with its reason.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _file_findings import STALE_NOTE, edited_since_index  # noqa: E402
from _injection_budget import fit_sections, injection_limit
from _plugin_common import (  # noqa: E402
    DEFINITIVE_FAILURE_STATES,
    _float_env,
    _session_key_path_safe,
    elapsed_ms,
    get_session_key,
    hook_log,
    is_observer_child,
    load_resolved,
    quiet_hook_output,
    read_connection_state,
    recall_via_http,
    resolve_session_key_from_payload,
    set_session_key,
)

ENV_ENABLED = "COGNEE_FILE_CONTEXT"
ENV_SCOPES = "COGNEE_FILE_CONTEXT_SCOPES"
ENV_BUDGET = "COGNEE_FILE_CONTEXT_BUDGET"
ENV_TTL = "COGNEE_FILE_CONTEXT_TTL"
ENV_MAX_SYMBOLS = "COGNEE_FILE_CONTEXT_MAX_SYMBOLS"

ENV_READ_GATE = "COGNEE_READ_GATE"
ENV_READ_GATE_BYTES = "COGNEE_READ_GATE_BYTES"

DEFAULT_READ_GATE_BYTES = 32 * 1024
# Read returns these as pictures, pages or cells: a range does not apply.
_UNGATED_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".pdf", ".ipynb")
DEFAULT_BUDGET = 3.0
DEFAULT_TTL = 1800.0
DEFAULT_MAX_SYMBOLS = 40
GRAPH_TOP_K = 3
GRAPH_SNIPPET = 400
# Below this much of the budget a request cannot return anything useful.
MIN_LANE_TIMEOUT = 0.3
# Enough for a large file's facts: one line per symbol plus a call target list.
CODE_LIMIT = 200

_SEEN_DIR = Path.home() / ".cognee-plugin" / "claude-code" / "file-context"
# A seen-file grows one entry per distinct path; cap it so a long session that
# reads thousands of files does not turn the marker into a liability.
_SEEN_MAX_ENTRIES = 2000


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


def enabled() -> bool:
    return os.environ.get(ENV_ENABLED, "true").strip().lower() not in ("0", "false", "no", "off")


def scopes() -> list[str]:
    """The lanes to run: a subset of {"code", "lessons", "graph"}, code and
    lessons by default."""
    raw = os.environ.get(ENV_SCOPES, "code,lessons")
    wanted = [p.strip().lower() for p in raw.split(",") if p.strip()]
    out = [s for s in ("code", "lessons", "graph") if s in wanted]
    return out or ["code", "lessons"]


def file_path_from(payload: dict) -> str:
    """The absolute path ``Read`` is about to open, or "" when there is none."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return ""
    raw = str(tool_input.get("file_path") or "").strip()
    if not raw:
        return ""
    cwd = str(payload.get("cwd") or "")
    path = raw if os.path.isabs(raw) else os.path.join(cwd, raw) if cwd else raw
    return os.path.normpath(path)


def sensitive(path: str) -> bool:
    try:
        from _capture_policy import _sensitive_path

        return bool(_sensitive_path(path))
    except Exception:
        return False


def server_known_bad() -> str:
    """ "unreachable"/"breaker_open"/... when a call would only add latency, else ""."""
    try:
        state = str(read_connection_state().get("state") or "")
        if state in DEFINITIVE_FAILURE_STATES:
            return state
    except Exception:
        pass
    try:
        from _cognee_client import breaker_open

        is_open, _retry = breaker_open()
        if is_open:
            return "breaker_open"
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------------------
# Seen marker: one context per (session, path) per TTL
# ---------------------------------------------------------------------------


def _seen_path(session_key: str) -> Path | None:
    if not _session_key_path_safe(session_key):
        return None
    return _SEEN_DIR / f"{session_key}.json"


def _read_seen(session_key: str) -> dict:
    path = _seen_path(session_key)
    if path is None:
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def recently_seen(session_key: str, file_path: str, ttl: float, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    try:
        stamp = float(_read_seen(session_key).get(file_path) or 0)
    except (TypeError, ValueError):
        return False
    return bool(stamp) and (now - stamp) < ttl


def mark_seen(session_key: str, file_path: str, now: float | None = None) -> None:
    path = _seen_path(session_key)
    if path is None:
        return
    now = time.time() if now is None else now
    try:
        seen = _read_seen(session_key)
        seen[file_path] = now
        if len(seen) > _SEEN_MAX_ENTRIES:
            oldest = sorted(seen, key=lambda k: float(seen.get(k) or 0))
            for key in oldest[: len(seen) - _SEEN_MAX_ENTRIES]:
                seen.pop(key, None)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(seen), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        hook_log("file_context_error", {"stage": "mark_seen", "error": str(exc)[:200]})


# ---------------------------------------------------------------------------
# Code lane: facts about this file from the indexed repo's code graph
# ---------------------------------------------------------------------------


def code_lane_for(file_path: str) -> dict:
    """``{"dataset", "repo_root", "rel"}`` when the file sits in an indexed repo, else {}."""
    try:
        from _code_graph import CODE_EXTENSIONS, find_indexed_repo

        # CODE_EXTENSIONS holds bare extensions ("py", not ".py").
        if Path(file_path).suffix.lower().lstrip(".") not in CODE_EXTENSIONS:
            return {}
        state = find_indexed_repo(os.path.dirname(file_path))
        if not state or not state.get("dataset") or not state.get("repo_root"):
            return {}
        root = str(state["repo_root"])
        rel = os.path.relpath(os.path.realpath(file_path), root).replace(os.sep, "/")
        if rel.startswith(".."):
            return {}
        return {
            "dataset": str(state["dataset"]),
            "repo_root": root,
            "rel": rel,
            "last_index_at": state.get("last_index_at"),
        }
    except Exception as exc:
        hook_log("file_context_error", {"stage": "code_lane", "error": str(exc)[:200]})
        return {}


def facts_from(results: list) -> list[dict]:
    """Flatten the code-scope recall entries into their fact dicts."""
    facts: list[dict] = []
    for entry in results or []:
        if not isinstance(entry, dict):
            continue
        body = entry.get("raw")
        if not isinstance(body, dict):
            text = entry.get("text") or entry.get("content") or ""
            try:
                body = (
                    json.loads(text)
                    if isinstance(text, str) and text.strip().startswith("{")
                    else {}
                )
            except ValueError:
                body = {}
        for fact in body.get("facts") or []:
            if isinstance(fact, dict):
                facts.append(fact)
    return facts


def _short(name: str, rel: str) -> str:
    """``pkg/mod.Class.method`` -> ``Class.method`` for symbols of this file."""
    stem = rel.rsplit(".", 1)[0]
    if name.startswith(stem + "."):
        return name[len(stem) + 1 :]
    return name


def _module_of(name: str) -> str:
    """``pkg/mod.Class.method`` -> ``pkg/mod`` (the path-like part before the first dot)."""
    return name.split(".", 1)[0]


def _plural(kind: str) -> str:
    if kind.endswith(("s", "x", "ch", "sh")):
        return kind + "es"
    return kind + "s"


def format_code_facts(facts: list[dict], rel: str, max_symbols: int = DEFAULT_MAX_SYMBOLS) -> str:
    """A compact map of the file: symbols by kind with lines, external calls, imports.

    Only what a reader cannot get faster from the file itself: line numbers to
    jump to, and the cross-file edges (calls out of the file, dependencies)
    that a single file does not show.
    """
    symbols: list[dict] = []
    deps: list[str] = []
    calls_out: dict[str, set] = {}
    stem = rel.rsplit(".", 1)[0]
    for fact in facts:
        kind = str(fact.get("kind") or "")
        name = str(fact.get("name") or "")
        if kind in ("symbol", "file_ref"):
            if kind == "symbol":
                symbols.append(fact)
            # file_ref relations are the module-level calls (imports used at import time).
            for relation in fact.get("relations") or []:
                if not isinstance(relation, dict) or relation.get("type") != "calls":
                    continue
                target = str(relation.get("target") or "")
                if target and not target.startswith(stem + "."):
                    calls_out.setdefault(_module_of(target), set()).add(target.rsplit(".", 1)[-1])
        elif kind == "dependency":
            # "pkg/mod -> requests"
            dep = name.split("->", 1)[1].strip() if "->" in name else name
            if dep and dep not in deps:
                deps.append(dep)
    if not symbols and not deps:
        return ""

    symbols.sort(key=lambda f: (int(f.get("line") or 0), str(f.get("name") or "")))
    shown = symbols[:max_symbols]
    by_kind: dict[str, list[str]] = {}
    for fact in shown:
        props = fact.get("properties") if isinstance(fact.get("properties"), dict) else {}
        skind = str(props.get("symbol_kind") or "symbol")
        line = fact.get("line")
        label = _short(str(fact.get("name") or ""), rel)
        extra = ""
        if props.get("exported") is False:
            extra = " (private)"
        entry = f"{label}:{line}{extra}" if line else f"{label}{extra}"
        by_kind.setdefault(skind, []).append(entry)

    lines = [f"Symbols in {rel} (name:line):"]
    order = [
        "class",
        "function",
        "method",
        "interface",
        "struct",
        "enum",
        "type",
        "variable",
        "constant",
    ]
    for skind in sorted(by_kind, key=lambda k: (order.index(k) if k in order else len(order), k)):
        lines.extend(f"  {_plural(skind)}: {symbol}" for symbol in by_kind[skind])
    if len(symbols) > len(shown):
        lines.append(f"  … {len(symbols) - len(shown)} more symbols not shown")
    if calls_out:
        parts = []
        for module in sorted(calls_out)[:12]:
            names = sorted(calls_out[module])
            head = ", ".join(names[:5]) + (f", +{len(names) - 5}" if len(names) > 5 else "")
            parts.append(f"{module} ({head})")
        lines.append("Calls out to: " + "; ".join(parts))
    if deps:
        lines.append(
            "Imports: " + ", ".join(deps[:20]) + (f", +{len(deps) - 20}" if len(deps) > 20 else "")
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Graph lane: what memory says about this file
# ---------------------------------------------------------------------------


def format_graph_hits(results: list) -> str:
    snippets: list[str] = []
    for entry in results or []:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("content") or entry.get("text") or "").strip()
        if not text:
            continue
        snippets.append(text[:GRAPH_SNIPPET].replace("\n", " "))
        if len(snippets) >= GRAPH_TOP_K:
            break
    if not snippets:
        return ""
    return "Memory about this file:\n" + "\n".join(f"  - {s}" for s in snippets)


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def _block_section(block: str, source: str, priority: int) -> dict:
    """Keep each symbol/hit whole, with compact spacing and one shared heading."""
    title, _, body = block.partition("\n")
    entries = []
    for line in body.splitlines():
        if line.startswith("(This file changed") or line.startswith("  … "):
            title += "\n" + line
        elif line.strip():
            entries.append(line)
    return {
        "title": title,
        "entries": entries,
        "priority": priority,
        "separator": "\n",
        "source": source,
        "entry_ids": {entry: i for i, entry in enumerate(entries)},
    }


def lessons_block(session_key: str, cwd: str, file_path: str, deadline: float) -> str:
    """The file's coding lessons as a block, or "" (coding memory off, none, or any failure)."""
    from config import coding_memory_enabled

    if not coding_memory_enabled():
        return ""
    import _coding_lessons

    found = _coding_lessons.for_file(session_key, cwd, file_path, deadline)
    if not found or not found.get("lines"):
        return ""
    lines = ["Lessons from earlier sessions about this file:"]
    lines.extend("  " + line for line in found["lines"])
    if found.get("more"):
        lines.append("  … %d more lessons name this file" % found["more"])
    return "\n".join(lines)


def build_context(
    file_path: str,
    lane: dict,
    resolved: dict,
    deadline: float,
    session_key: str = "",
    cwd: str = "",
) -> tuple[str, dict]:
    """Run the enabled lanes inside the deadline; returns (context, stats).

    ``lane`` is ``code_lane_for(file_path)`` computed once by the caller ({}
    when the file is outside every indexed repo). ``stats["answered"]`` is True
    when at least one lane got a server response — empty or not — as opposed
    to every lane erroring, timing out, or being skipped for lack of budget.
    """
    stats: dict = {"code": 0, "lessons": 0, "graph": 0, "lanes": [], "answered": False}
    sections: list[dict] = []
    lanes = scopes()
    session_id = str(resolved.get("session_id") or "")
    stale = bool(lane) and edited_since_index(file_path, lane.get("last_index_at"))
    findings: dict = {}

    if "code" in lanes and lane:
        remaining = deadline - time.monotonic()
        if remaining >= MIN_LANE_TIMEOUT:
            stats["lanes"].append("code")
            t0 = time.monotonic()
            try:
                results = recall_via_http(
                    lane["rel"],
                    session_id=session_id,
                    top_k=1,
                    scope=["code"],
                    dataset=lane["dataset"],
                    code_query={
                        "operation": "query_facts",
                        "file": lane["rel"],
                        "limit": CODE_LIMIT,
                    },
                    timeout=remaining,
                )
                stats["answered"] = True
                facts = facts_from(results)
                stats["code"] = len(facts)
                block = format_code_facts(
                    facts, lane["rel"], _int_env(ENV_MAX_SYMBOLS, DEFAULT_MAX_SYMBOLS)
                )
                if block:
                    if stale:
                        stats["stale"] = True
                        block += "\n" + STALE_NOTE
                    sections.append(_block_section(block, "code", 2))
            except Exception as exc:
                hook_log(
                    "file_context_error",
                    {"stage": "code", "error": str(exc)[:200], "elapsed_ms": elapsed_ms(t0)},
                )
            stats["code_ms"] = elapsed_ms(t0)

    if "lessons" in lanes and session_key:
        if deadline - time.monotonic() >= MIN_LANE_TIMEOUT:
            stats["lanes"].append("lessons")
            t0 = time.monotonic()
            try:
                block = lessons_block(session_key, cwd, file_path, deadline)
                if not ("code" in lanes and lane):
                    # With no code lane to wait for, "no lesson" is the answer:
                    # do not ask again within the TTL. A failed code lookup
                    # still leaves the file unmarked.
                    stats["answered"] = True
                stats["lessons"] = block.count("\n  - ") if block else 0
                if block:
                    # With the findings about a broken rule (4), above the
                    # other findings (3) and the symbol map (2).
                    sections.append(_block_section(block, "lessons", 4))
            except Exception as exc:
                hook_log(
                    "file_context_error",
                    {"stage": "lessons", "error": str(exc)[:200], "elapsed_ms": elapsed_ms(t0)},
                )
            stats["lessons_ms"] = elapsed_ms(t0)

    if lane and session_key:
        # After the symbol map and the lessons, which outrank it, and before
        # the optional graph lane: inside what is left of the budget.
        try:
            import _file_findings

            found = _file_findings.load(session_key, file_path, lane, deadline)
            if found is not None:
                stats["answered"] = True
                findings = _file_findings.for_read(
                    found, STALE_NOTE if stale and not stats.get("stale") else ""
                )
                sections.extend(findings["sections"])
        except Exception as exc:
            hook_log("file_context_error", {"stage": "findings", "error": str(exc)[:200]})

    if "graph" in lanes and str(resolved.get("dataset") or ""):
        remaining = deadline - time.monotonic()
        if remaining >= MIN_LANE_TIMEOUT:
            stats["lanes"].append("graph")
            t0 = time.monotonic()
            try:
                query = lane["rel"] if lane else os.path.basename(file_path)
                results = recall_via_http(
                    query,
                    session_id=session_id,
                    top_k=GRAPH_TOP_K,
                    scope=["graph"],
                    search_type="HYBRID_COMPLETION",
                    dataset=str(resolved.get("dataset") or ""),
                    dataset_ids=list(resolved.get("dataset_ids") or []),
                    timeout=remaining,
                )
                stats["answered"] = True
                block = format_graph_hits(results)
                stats["graph"] = block.count("\n  - ") if block else 0
                if block:
                    sections.append(_block_section(block, "graph", 1))
            except Exception as exc:
                hook_log(
                    "file_context_error",
                    {"stage": "graph", "error": str(exc)[:200], "elapsed_ms": elapsed_ms(t0)},
                )
            stats["graph_ms"] = elapsed_ms(t0)

    if not sections:
        return "", stats
    fitted, budget_stats = fit_sections(
        [{"entries": [f"## Cognee: about {os.path.basename(file_path)}"], "required": True}]
        + sections
        + [
            {
                "entries": ['(For more: cognee-search.sh "<symbol>" --code)'],
                "priority": 0,
                "counted": False,
            }
        ],
        # Room for the lines that count the findings left out.
        injection_limit() - (_file_findings.NOT_SHOWN_RESERVE if findings.get("sections") else 0),
        measure=lambda text: len(json.dumps(_output(text))) + 1,
    )
    if findings.get("sections"):
        fitted, shown = _file_findings.close(
            findings, fitted, budget_stats, session_key, file_path, "read"
        )
        stats.update(shown)
    stats.update(
        retrieved_code=stats["code"],
        retrieved_lessons=stats["lessons"],
        retrieved_graph=stats["graph"],
    )
    stats.update(
        {
            k: v
            for k, v in budget_stats.items()
            if k not in {"entries", "dropped_entries", "source_hits"}
        }
    )
    for source in ("code", "lessons", "graph"):
        stats[source] = budget_stats["source_hits"].get(source, 0)
    return fitted if budget_stats["entries_kept"] else "", stats


# ---------------------------------------------------------------------------
# Read gate: a large file the context already holds, unchanged
# ---------------------------------------------------------------------------


def read_gate(payload: dict) -> str:
    """The reason to refuse this Read, or "" to let it through (see the module docstring)."""
    if os.environ.get(ENV_READ_GATE, "true").strip().lower() in ("0", "false", "no", "off"):
        return ""
    try:
        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, dict):
            return ""
        if any(tool_input.get(name) not in (None, "") for name in ("offset", "limit", "pages")):
            return ""
        file_path = file_path_from(payload)
        if not file_path or file_path.lower().endswith(_UNGATED_SUFFIXES):
            return ""
        if not os.path.isfile(file_path):
            return ""
        stat = os.stat(file_path)
        if stat.st_size < _int_env(ENV_READ_GATE_BYTES, DEFAULT_READ_GATE_BYTES):
            return ""
        session_key, _source = resolve_session_key_from_payload(payload)
        if not session_key or not _session_key_path_safe(session_key):
            return ""
        from _injection_ledger import repeats_whole_read

        agent = str(payload.get("agent_id") or "")
        signature = "%d:%d" % (stat.st_mtime_ns, stat.st_size)
        if not repeats_whole_read(session_key, agent + "|" + file_path, signature):
            return ""
        hook_log("read_gate_refused", {"bytes": stat.st_size, "subagent": bool(agent)})
        return (
            "Cognee: %s (%d KB) was already read in full in this session and has not changed "
            "since. Read the part you need with offset and limit (Grep gives the line "
            "numbers). If you need the whole file again, repeat this Read and it goes through."
            % (os.path.basename(file_path), stat.st_size // 1024)
        )
    except Exception as exc:
        hook_log("read_gate_error", {"error": str(exc)[:200]})
        return ""


def _refusal(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


def _output(context: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": context,
        }
    }


def emit(context: str) -> None:
    print(json.dumps(_output(context)))


def run(payload: dict) -> str:
    """The context to inject for this Read, or "" (every gate logs its reason)."""
    started = time.monotonic()
    file_path = file_path_from(payload)
    if not enabled():
        hook_log("file_context_skipped", {"reason": "disabled"})
        return ""
    if not file_path:
        hook_log("file_context_skipped", {"reason": "no_file_path"})
        return ""
    if sensitive(file_path):
        hook_log("file_context_skipped", {"reason": "sensitive_path"})
        return ""

    session_key_candidate, _source = resolve_session_key_from_payload(payload)
    if session_key_candidate:
        set_session_key(session_key_candidate)
    session_key = get_session_key()
    if not session_key:
        hook_log("file_context_skipped", {"reason": "no_session_key"})
        return ""

    ttl = _float_env(ENV_TTL, DEFAULT_TTL)
    if recently_seen(session_key, file_path, ttl):
        hook_log("file_context_skipped", {"reason": "seen"})
        return ""

    bad = server_known_bad()
    if bad:
        hook_log("file_context_skipped", {"reason": bad})
        return ""

    lanes = scopes()
    # Resolved once: the graph lane reuses it for its query, and each call
    # re-reads every repo index state from disk.
    lane = code_lane_for(file_path)
    if not ("code" in lanes and lane) and "graph" not in lanes and "lessons" not in lanes:
        hook_log("file_context_skipped", {"reason": "no_lane"})
        return ""

    resolved = load_resolved(session_key, identity=False)
    deadline = started + _float_env(ENV_BUDGET, DEFAULT_BUDGET)
    context, stats = build_context(
        file_path, lane, resolved, deadline, session_key, str(payload.get("cwd") or "")
    )
    # Mark only when the server answered: an empty answer is still an answer
    # (no point asking again within the TTL), but a timeout or error is not —
    # a cold first call must not cost the file its context for the whole TTL.
    if stats["answered"]:
        mark_seen(session_key, file_path)
    if not context:
        hook_log(
            "file_context_skipped", {"reason": "empty", **stats, "elapsed_ms": elapsed_ms(started)}
        )
        return ""
    hook_log(
        "file_context_injected", {**stats, "chars": len(context), "elapsed_ms": elapsed_ms(started)}
    )
    return context


def main() -> None:
    if is_observer_child():
        return
    payload_raw = sys.stdin.read()
    if not payload_raw.strip():
        return
    try:
        payload = json.loads(payload_raw)
    except json.JSONDecodeError:
        hook_log("invalid_payload_json")
        return
    if not isinstance(payload, dict):
        return
    if str(payload.get("tool_name") or "Read") != "Read":
        return
    with quiet_hook_output("file-context"):
        reason = read_gate(payload)
    if reason:
        print(json.dumps(_refusal(reason)))
        return
    context = ""
    try:
        # Everything but the final JSON line goes to the plugin log: a stray
        # print or warning on stdout would corrupt the hook output.
        with quiet_hook_output("file-context"):
            context = run(payload)
    except Exception as exc:
        hook_log("file_context_error", {"stage": "run", "error": str(exc)[:200]})
    if context:
        emit(context)


if __name__ == "__main__":
    main()
