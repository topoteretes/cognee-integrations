#!/usr/bin/env python3
"""Build a test plan for the current change from the repository's code graph.

Usage:
  cognee-test-plan.py [<base-ref>] [--budget <seconds>] [--json]

<base-ref>:  what the change is measured against (a branch, tag or commit).
             Default: the remote default branch (refs/remotes/origin/HEAD);
             required when git names none. The change is the working tree,
             uncommitted edits included, against the merge-base with it.
--budget:    seconds the server calls may take in all (default 90). Whatever
             was not asked in that time is counted under "Not determined".
--json:      print the plan as data instead of the report.

The plan lists, in this order: the symbols the change touched and, for each,
the test files that reference it (nearest first, with the hop count); the
changed symbols no test references; the endpoints and the flows that pass
through the change; and what to run first.

The Cognee server runs enola; this script never does, and it calls no LLM. It
asks the server's code analyses one after another (each takes the dataset
lock): `locate` over the diff for the changed symbols, then for each symbol
`impact` (6 hops, for its `test_ref` dependents and affected endpoints) and
`flows` through it, then `endpoint` for each affected endpoint (its client
call sites, models and tables). It needs a local server with the code analysis
API and a repository indexed by path.

A test references a symbol by name. One that drives the code through a router,
a subprocess, a browser or reflection is invisible here, so "no test
references it" means no test names a path to it within 6 hops, not that it is
certainly untested. A call that failed or was not asked is never reported as
"no test": it is listed under "Not determined".

Exit status: 0 the plan was printed (also when there is no change), 1 bad
arguments, 2 the plan could not be built.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _code_analysis
import _code_graph
import _code_review

FEATURE = "test plan"
#: Hops of ``impact`` followed for tests and endpoints (enola allows 1-10).
MAX_DEPTH = 6
#: The most dependents ``impact`` and flows ``flows`` list in one answer (the
#: server's ceiling). The totals stay exact, so what is not listed is counted.
MAX_LISTED = 500
#: Seconds the server calls may take in all: under the two minutes a shell
#: command of the agent gets by default.
DEFAULT_BUDGET_SECONDS = 90.0


def _reason(answer: dict) -> str:
    return " ".join(str(answer.get("message") or answer.get("code") or "failed").split())[:200]


def _where(file: str, line) -> str:
    return "%s:%s" % (file, line) if file and line else file


def changed_symbols(located: dict) -> tuple:
    """``(symbols, files_without_symbols)`` of a ``locate`` diff answer.

    A symbol is kept once per enola id, so two symbols of one name in different
    files stay two. A changed file the graph has no symbol for (a test file, a
    document, configuration, a deleted file) is returned by path.
    """
    symbols, outside, seen = [], [], set()
    for entry in located.get("files") or []:
        if not isinstance(entry, dict):
            continue
        found = [s for s in entry.get("symbols") or [] if isinstance(s, dict) and s.get("name")]
        if not found:
            outside.append(str(entry.get("path") or entry.get("file") or ""))
        for symbol in found:
            key = str(symbol.get("id") or "") or (symbol["name"], symbol.get("file"))
            if key in seen:
                continue
            seen.add(key)
            symbols.append(
                {
                    "id": str(symbol.get("id") or ""),
                    "name": str(symbol["name"]),
                    "kind": str(symbol.get("symbol_kind") or ""),
                    "file": str(symbol.get("file") or ""),
                    "line": symbol.get("line"),
                    "end_line": symbol.get("end_line"),
                    "lines": int(symbol.get("lines") or 0),
                }
            )
    return symbols, outside


def read_impact(symbol: dict, output: dict) -> str:
    """Put an ``impact`` answer on ``symbol``; "" or why it does not describe it."""
    target = str(output.get("target") or "")
    if target != symbol["name"]:
        return "impact answered for %s" % (target or "no symbol")
    tests = []
    by_depth = output.get("by_depth") if isinstance(output.get("by_depth"), dict) else {}
    for nodes in by_depth.values():
        for node in nodes if isinstance(nodes, list) else []:
            if isinstance(node, dict) and node.get("kind") == "test_ref":
                tests.append(
                    {
                        "file": str(node.get("file") or node.get("name") or ""),
                        "depth": int(node.get("depth") or 0),
                    }
                )
    tests.sort(key=lambda t: (t["depth"], t["file"]))
    tally = output.get("tally") if isinstance(output.get("tally"), dict) else {}
    by_kind = tally.get("by_kind") if isinstance(tally.get("by_kind"), dict) else {}
    symbol["tests"] = tests
    # The tally is exact when the listing was capped at MAX_LISTED nodes.
    symbol["tests_total"] = max(int(by_kind.get("test_ref") or 0), len(tests))
    symbol["dependents"] = int(output.get("total_dependents") or 0)
    symbol["endpoints"] = [
        {
            "key": ("%s %s" % (e.get("method") or "", e.get("path") or "")).strip(),
            "handler": str(e.get("handler") or ""),
            "file": str(e.get("file") or ""),
            "line": e.get("line"),
            "depth": int(e.get("depth") or 0),
        }
        for e in output.get("endpoints") or []
        if isinstance(e, dict) and e.get("path")
    ]
    return ""


def read_flows(symbol: dict, output: dict) -> None:
    flows = [f for f in output.get("flows") or [] if isinstance(f, dict) and f.get("name")]
    symbol["flows"] = [
        {
            "id": str(f.get("id") or f["name"]),
            "name": str(f["name"]),
            "mechanism": str(f.get("mechanism") or ""),
            "rank": int(f.get("rank") or 0),
            "entry": str((f.get("entry") or {}).get("name") or ""),
            "file": str((f.get("entry") or {}).get("file") or ""),
            "line": (f.get("entry") or {}).get("line"),
        }
        for f in flows
    ]
    symbol["flows_total"] = max(int(output.get("total") or 0), len(flows))


def read_endpoint(endpoint: dict, output: dict) -> None:
    """Put an ``endpoint`` answer on ``endpoint``: who calls it and what it reaches.

    The query is matched as a substring of the path, so the answer may follow
    other routes too; a caller that names its routes is kept only for this one.
    """
    callers = []
    for caller in output.get("callers") or []:
        if not isinstance(caller, dict) or not caller.get("file"):
            continue
        calls = caller.get("calls")
        if isinstance(calls, list) and calls and endpoint["key"] not in calls:
            continue
        callers.append(
            {
                "file": str(caller["file"]),
                "calls_from": [str(name) for name in caller.get("calls_from") or []],
                "screen": str(caller.get("screen") or ""),
            }
        )
    endpoint["callers"] = callers
    for field in ("controllers", "models", "tables"):
        endpoint[field] = [str(name) for name in output.get(field) or []]


def build_plan(
    cwd: str, base: str, rt: dict, *, budget=DEFAULT_BUDGET_SECONDS, opener=None
) -> dict:
    """``{"ok": True, ...the plan}`` or ``{"ok": False, "code", "message"}``."""
    state, message = _code_analysis.indexed_repo(cwd, FEATURE, rt)
    if not state:
        return {"ok": False, "code": "not_indexed_by_path", "message": message}
    root = str(state["repo_root"])
    base = base or _code_review.default_base(root)
    if not base:
        return {
            "ok": False,
            "code": "no_base",
            "message": "Cognee test plan: name the base ref to compare against (for example "
            "`cognee-test-plan.sh main`); this checkout has no remote default branch "
            "(refs/remotes/origin/HEAD).",
        }
    merge_base = _code_graph._run_git(["merge-base", base, "HEAD"], root).strip()
    if not merge_base:
        return {
            "ok": False,
            "code": "no_merge_base",
            "message": "Cognee test plan: git finds no merge-base of %s and HEAD." % base,
        }
    # enola writes its snapshot into the indexed repository (.enola/); it is
    # the index's own output, never part of the change.
    own_output = _code_graph._FINGERPRINT_PATHSPEC
    untracked = [
        path
        for path in _code_graph._run_git(
            ["ls-files", "--others", "--exclude-standard", "-z", *own_output], root
        ).split("\0")
        if path
    ]
    plan = {
        "ok": True,
        "repo": os.path.basename(root),
        "base": base,
        "merge_base": merge_base,
        "max_depth": MAX_DEPTH,
        "symbols": [],
        "files_without_symbols": [],
        "untracked_files": untracked,
        "endpoints": [],
        "flows": [],
        "not_determined": [],
    }
    change = _code_graph._run_git(["diff", merge_base, *own_output], root)
    if not change.strip():
        return plan

    deadline = time.monotonic() + budget

    def call(analysis: str, params: dict):
        """The analysis' output, a failure, or None when the budget is spent."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        return _code_analysis.analyze(
            rt, FEATURE, analysis, params, state["dataset"], timeout=remaining, opener=opener
        )

    answer = call("locate", {"diff": change})
    if answer is None:
        return {"ok": False, "code": "timeout", "message": "Cognee test plan: no time budget."}
    if not answer["ok"]:
        return answer
    located = (answer["result"].get("output") or {}).get("diff") or {}
    symbols, plan["files_without_symbols"] = changed_symbols(located)
    plan["symbols"] = symbols
    notes = plan["not_determined"]

    def ask_each(items: list, what: str, analysis: str, params, read) -> None:
        """One call per item, in order; failures and what the budget left
        unasked are counted in ``not_determined``."""
        unasked = 0
        for item in items:
            answer = call(analysis, params(item))
            if answer is None:
                unasked += 1
                continue
            if not answer["ok"]:
                notes.append(
                    "%s of %s: %s" % (what, item.get("name") or item["key"], _reason(answer))
                )
                continue
            output = answer["result"].get("output")
            problem = read(item, output if isinstance(output, dict) else {})
            if problem:
                notes.append("%s of %s: %s" % (what, item.get("name") or item["key"], problem))
        if unasked:
            notes.append(
                "%s of %d of %d: not asked, the %d-second budget was spent (raise --budget)"
                % (what, unasked, len(items), int(budget))
            )

    by_size = sorted(symbols, key=lambda s: -s["lines"])
    ask_each(
        by_size,
        "tests and endpoints",
        "impact",
        lambda s: {
            # The file scope keeps a same-named symbol of another file out.
            "target": ("file:%s %s" % (s["file"], s["name"])) if s["file"] else s["name"],
            "max_depth": MAX_DEPTH,
            "max_nodes": MAX_LISTED,
        },
        read_impact,
    )
    ask_each(
        by_size,
        "flows",
        "flows",
        lambda s: {"through": s["name"], "top": MAX_LISTED},
        read_flows,
    )

    endpoints: dict = {}
    for symbol in symbols:
        for found in symbol.get("endpoints") or []:
            entry = endpoints.setdefault(found["key"], {**found, "through": []})
            entry["depth"] = min(entry["depth"], found["depth"])
            entry["through"].append({"name": symbol["name"], "depth": found["depth"]})
    plan["endpoints"] = sorted(endpoints.values(), key=lambda e: (e["depth"], e["key"]))
    ask_each(
        plan["endpoints"],
        "callers",
        "endpoint",
        lambda e: {"endpoint": e["key"]},
        read_endpoint,
    )

    flows: dict = {}
    for symbol in symbols:
        for found in symbol.get("flows") or []:
            flows.setdefault(found["id"], {**found, "through": []})["through"].append(
                symbol["name"]
            )
    plan["flows"] = sorted(flows.values(), key=lambda f: (f["rank"], f["name"]))
    return plan


def run_first(plan: dict) -> list:
    """Every referencing test file once, nearest first: ``{"file", "depth", "symbols"}``.

    Order: the fewest hops to a changed symbol, then the most changed symbols
    referenced, then the path.
    """
    tests: dict = {}
    for symbol in plan["symbols"]:
        for test in symbol.get("tests") or []:
            entry = tests.setdefault(test["file"], {"file": test["file"], "depth": test["depth"]})
            entry["depth"] = min(entry["depth"], test["depth"])
            entry.setdefault("symbols", []).append(symbol["name"])
    return sorted(tests.values(), key=lambda t: (t["depth"], -len(t["symbols"]), t["file"]))


def _hops(depth: int) -> str:
    return "directly" if depth == 1 else "%d hops" % depth


def _none_found(symbols: list, answered_key: str) -> str:
    """An empty section's line: empty for every symbol, or only for those answered."""
    answered = sum(1 for symbol in symbols if answered_key in symbol)
    if answered == len(symbols):
        return "- none found"
    return "- none found for the %d of %d symbol(s) answered (see Not determined)" % (
        answered,
        len(symbols),
    )


def report(plan: dict) -> str:
    symbols = plan["symbols"]
    against = "merge-base %s of %s" % (plan["merge_base"][:10], plan["base"])
    lines = []
    if not symbols:
        lines.append(
            "Cognee test plan for %s: %s."
            % (
                plan["repo"],
                "the change touches no symbol in the code graph"
                if plan["files_without_symbols"]
                else "no change against " + against,
            )
        )
    else:
        files = {s["file"] for s in symbols}
        lines.append(
            "Cognee test plan for %s: %d changed symbol(s) in %d file(s), against %s."
            % (plan["repo"], len(symbols), len(files), against)
        )
        lines += ["", "Changed symbols and the tests that reference them"]
        for symbol in sorted(symbols, key=lambda s: (s["file"], s["line"] or 0, s["name"])):
            head = "- %s (%s)" % (
                symbol["name"],
                ", ".join(p for p in (symbol["kind"], _where(symbol["file"], symbol["line"])) if p),
            )
            if "tests" not in symbol:
                lines.append(head + ": tests not determined")
                continue
            total = symbol["tests_total"]
            lines.append(
                "%s: %s, %d dependent(s)"
                % (
                    head,
                    "%d test file(s)" % total if total else "no test references it",
                    symbol["dependents"],
                )
            )
            lines += ["    %s (%s)" % (t["file"], _hops(t["depth"])) for t in symbol["tests"]]
            if total > len(symbol["tests"]):
                lines.append("    %d more test file(s) not listed" % (total - len(symbol["tests"])))
        untested = [s for s in symbols if "tests" in s and not s["tests_total"]]
        determined = [s for s in symbols if "tests" in s]
        lines += [
            "",
            "No test references (%d of %d determined; within %d hops, by name)"
            % (len(untested), len(determined), plan["max_depth"]),
        ]
        lines += ["- %s (%s)" % (s["name"], _where(s["file"], s["line"])) for s in untested] or [
            "- none"
        ]

        lines += ["", "Endpoints that reach the change (%d)" % len(plan["endpoints"])]
        for endpoint in plan["endpoints"]:
            lines.append(
                "- %s -> %s (%s), reaches %s"
                % (
                    endpoint["key"],
                    endpoint["handler"] or "?",
                    _where(endpoint["file"], endpoint["line"]),
                    ", ".join(
                        "%s (%s)" % (t["name"], _hops(t["depth"])) for t in endpoint["through"]
                    ),
                )
            )
            for caller in endpoint.get("callers") or []:
                lines.append(
                    "    called from %s%s%s"
                    % (
                        caller["file"],
                        " (%s)" % ", ".join(caller["calls_from"]) if caller["calls_from"] else "",
                        ", screen %s" % caller["screen"] if caller["screen"] else "",
                    )
                )
            for field in ("controllers", "models", "tables"):
                if endpoint.get(field):
                    lines.append("    %s: %s" % (field, ", ".join(endpoint[field])))
        if not plan["endpoints"]:
            lines.append(_none_found(symbols, "tests"))
        lines += ["", "Flows through the change (%d)" % len(plan["flows"])]
        for flow in plan["flows"]:
            lines.append(
                "- %s [%s], enters at %s (%s), through %s"
                % (
                    flow["name"],
                    flow["mechanism"] or "?",
                    flow["entry"] or "?",
                    _where(flow["file"], flow["line"]),
                    ", ".join(flow["through"]),
                )
            )
        if not plan["flows"]:
            lines.append(_none_found(symbols, "flows"))
        for symbol in symbols:
            missing = symbol.get("flows_total", 0) - len(symbol.get("flows") or [])
            if missing > 0:
                lines.append("- %d more flow(s) through %s not listed" % (missing, symbol["name"]))

        lines += ["", "Run first"]
        first = run_first(plan)
        for index, test in enumerate(first, 1):
            lines.append(
                "%d. %s: references %s (%s)"
                % (index, test["file"], ", ".join(test["symbols"]), _hops(test["depth"]))
            )
        if not first:
            lines.append("- no existing test references a changed symbol")
        if plan["endpoints"] or plan["flows"]:
            lines.append(
                "Then exercise the %d endpoint(s) and %d flow(s) above, in the order listed."
                % (len(plan["endpoints"]), len(plan["flows"]))
            )

    outside = plan["files_without_symbols"]
    if outside:
        lines += [
            "",
            "Changed files with no symbol in the code graph (%d; test files, documents, "
            "configuration, deleted files): run a changed test file itself" % len(outside),
        ]
        lines += ["- " + path for path in outside]
    notes = list(plan["not_determined"])
    if plan["untracked_files"]:
        notes.append(
            "%d untracked file(s) are not in the diff and not in this plan (git add them "
            "to include them): %s"
            % (len(plan["untracked_files"]), ", ".join(plan["untracked_files"]))
        )
    if notes:
        lines += ["", "Not determined (%d)" % len(notes)]
        lines += ["- " + note for note in notes]
    return "\n".join(lines)


def _parse(argv: list) -> tuple:
    base, budget, flags = "", DEFAULT_BUDGET_SECONDS, set()
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--budget":
            index += 1
            budget = float(argv[index] if index < len(argv) else "")
            if not math.isfinite(budget) or budget <= 0:
                raise ValueError("--budget must be a number of seconds above 0")
        elif arg == "--json":
            flags.add(arg)
        elif arg in ("-h", "--help"):
            flags.add("--help")
        elif not arg.startswith("-") and not base:
            base = arg
        else:
            raise ValueError("unknown argument: " + arg)
        index += 1
    return base, budget, flags


def main(argv: list) -> int:
    try:
        base, budget, flags = _parse(argv)
    except ValueError as exc:
        print("Cognee test plan: %s (see --help)" % exc, file=sys.stderr)
        return 1
    if "--help" in flags:
        print(__doc__.strip())
        return 0
    plan = build_plan(os.getcwd(), base, _code_analysis.runtime(), budget=budget)
    if not plan["ok"]:
        print(plan["message"])
        return 2
    if "--json" in flags:
        print(json.dumps({**plan, "run_first": run_first(plan)}))
    else:
        print(report(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
