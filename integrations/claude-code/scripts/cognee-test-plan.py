#!/usr/bin/env python3
"""Build a test plan for the current change from the repository's code graph.

Usage:
  cognee-test-plan.py [<base-ref>] [--json]

<base-ref>:  what the change is measured against (a branch, tag or commit).
             Default: the remote default branch (refs/remotes/origin/HEAD);
             required when git names none. The change is the working tree,
             uncommitted edits included, against the merge-base with it.
--json:      print the plan as data instead of the report.

The plan lists, in this order: the symbols the change touched and, for each,
the test files that reference it (nearest first, with the hop count); the
changed symbols no test references; the endpoints and the flows that pass
through the change; and what to run first.

The Cognee server computes the plan from the stored code graph: this script
runs no enola and calls no LLM. It makes the graph current first (a working
tree edited since the last index is re-indexed, as the review does, because
the graph's line numbers are those of the last index), then sends the diff in
one `test_plan` CODE operation. It needs a server that has that operation and
a repository indexed by path.

A test references a symbol by name. One that drives the code through a router,
a subprocess, a browser or reflection is invisible here, so "no test
references it" means no test names a path to it within 6 hops, not that it is
certainly untested. What the graph cannot say is never reported as "no test":
it is listed under "Not determined" (a symbol whose name another symbol of the
repository shares, a route whose handler the graph does not resolve, a graph
that could not be brought up to the working tree).

Exit status: 0 the plan was printed (also when there is no change), 1 bad
arguments, 2 the plan could not be built.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _code_analysis
import _code_graph
import _code_review

FEATURE = "test plan"
#: Seconds the server's one ``test_plan`` answer may take.
PLAN_TIMEOUT_SECONDS = 45.0
#: Why a changed file touches no symbol (the server's ``reason``), in words.
_NO_SYMBOL_REASONS = {
    "deleted": "deleted by the change",
    "test_file": "a test file: run it itself",
    "outside_symbols": "its changed lines are in no symbol",
    "no_symbol_span": "the graph has no symbol span for it (a document)",
    "not_in_graph": "not in the code graph",
}


def _where(file: str, line) -> str:
    return "%s:%s" % (file, line) if file and line else str(file or "")


def of_this_repository(raw: dict, repo: str) -> dict:
    """The server's plan without what belongs to another repository.

    ``repo`` is matched as a substring by the server, so a dataset that also
    holds a repository whose name contains this one's answers for both. The
    lists that carry ``repo`` are filtered by it; a flow is kept when a kept
    symbol lists it, and ``run_first``, which merges the test files of every
    symbol, is put together again from the kept symbols in the server's order.
    """
    symbols = _code_analysis.of_repo(raw.get("symbols"), repo)
    flow_ids = {flow.get("id") for symbol in symbols for flow in symbol.get("flows") or []}
    tests: dict = {}
    for symbol in symbols:
        for test in symbol.get("tests") or []:
            entry = tests.setdefault(
                test["file"], {"file": test["file"], "depth": test["depth"], "symbols": []}
            )
            entry["depth"] = min(entry["depth"], test["depth"])
            entry["symbols"].append(symbol["name"])
    return {
        "max_depth": raw.get("max_depth"),
        "repositories": _code_analysis.of_repo(raw.get("repositories"), repo),
        "symbols": symbols,
        "untested": _code_analysis.of_repo(raw.get("untested"), repo),
        "endpoints": _code_analysis.of_repo(raw.get("endpoints"), repo),
        "flows": [
            flow
            for flow in raw.get("flows") or []
            if isinstance(flow, dict) and flow.get("id") in flow_ids
        ],
        "run_first": sorted(
            tests.values(), key=lambda t: (t["depth"], -len(t["symbols"]), t["file"])
        ),
        "files_without_symbols": [
            entry for entry in raw.get("files_without_symbols") or [] if isinstance(entry, dict)
        ],
        "not_determined": [
            note
            for note in raw.get("not_determined") or []
            if isinstance(note, dict) and note.get("repo", repo) == repo
        ],
    }


def build_plan(cwd: str, base: str, rt: dict, *, opener=None) -> dict:
    """``{"ok": True, ...the plan}`` or ``{"ok": False, "code", "message"}``."""
    state, message = _code_analysis.indexed_repo(cwd, FEATURE, rt)
    if not state:
        return {"ok": False, "code": "not_indexed_by_path", "message": message}
    root = str(state["repo_root"])
    repo = _code_analysis.repo_name(state)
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
    untracked = [
        path
        for path in _code_graph._run_git(
            [
                "ls-files",
                "--others",
                "--exclude-standard",
                "-z",
                *_code_graph._FINGERPRINT_PATHSPEC,
            ],
            root,
        ).split("\0")
        if path
    ]
    plan = {
        "ok": True,
        "repo": repo,
        "base": base,
        "merge_base": merge_base,
        "untracked_files": untracked,
        "graph_lag": "",
        **of_this_repository({}, repo),
    }
    change = _code_review.change_diff(root, merge_base)
    if not change.strip():
        return plan
    try:
        plan["graph_lag"] = _code_review._refresh_graph(
            state, rt, _code_review.REFRESH_TIMEOUT_SECONDS, opener
        )
    except Exception as exc:
        plan["graph_lag"] = str(exc)[:160]
    answer = _code_analysis.code_operation(
        rt,
        state["dataset"],
        {"operation": "test_plan", "repo": repo, "diff": change},
        timeout=PLAN_TIMEOUT_SECONDS,
        opener=opener,
    )
    if not answer["ok"]:
        if answer["code"] == "unknown_operation":
            answer["message"] = _code_analysis.newer_server_message(
                FEATURE, rt, "test_plan CODE operation"
            )
        else:
            answer["message"] = "Cognee test plan: could not read the plan: " + str(
                answer["message"]
            )
        return answer
    plan.update(of_this_repository(answer["raw"], repo))
    return plan


def _hops(depth: int) -> str:
    return "directly" if depth == 1 else "%d hops" % depth


def _reach(depth: int) -> str:
    """How an endpoint's handler reaches a changed symbol (0: it is the handler)."""
    return "its handler" if depth == 0 else _hops(depth)


def _none_found(plan: dict, what: str) -> str:
    """An empty section's line; it says when the graph could not tell for some."""
    if any(note.get("what") == what for note in plan["not_determined"]):
        return "- none found (see Not determined)"
    return "- none found"


def _note(note: dict) -> str:
    """One ``not_determined`` entry of the server as a line."""
    about = ""
    if note.get("symbol"):
        about = " of %s%s" % (note["symbol"], " (%s)" % note["file"] if note.get("file") else "")
    return "%s%s: %s" % (note.get("what") or "?", about, note.get("reason") or "no reason given")


def report(plan: dict) -> str:
    symbols = plan["symbols"]
    against = "merge-base %s of %s" % (plan["merge_base"][:10], plan["base"])
    outside = plan["files_without_symbols"]
    lines = []
    if not symbols:
        lines.append(
            "Cognee test plan for %s: %s."
            % (
                plan["repo"],
                "the change touches no symbol in the code graph"
                if outside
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
        undetermined = 0
        for symbol in symbols:
            head = "- %s (%s)" % (
                symbol["name"],
                ", ".join(
                    p
                    for p in (
                        str(symbol.get("symbol_kind") or ""),
                        _where(symbol["file"], symbol.get("line")),
                    )
                    if p
                ),
            )
            tests = symbol.get("tests") or []
            shared = int(symbol.get("name_shared_by") or 0)
            if shared and not tests:
                # Never "no test": references to a shared name are not in the graph.
                undetermined += 1
                lines.append(head + ": tests not determined")
                continue
            lines.append(
                "%s: %s, %d dependent(s)%s"
                % (
                    head,
                    "%d test file(s)" % len(tests) if tests else "no test references it",
                    int(symbol.get("dependents") or 0),
                    " (may be incomplete, see Not determined)" if shared else "",
                )
            )
            lines += ["    %s (%s)" % (t["file"], _hops(t["depth"])) for t in tests]
        untested = plan["untested"]
        lines += [
            "",
            "No test references (%d of %d determined; within %d hops, by name)"
            % (len(untested), len(symbols) - undetermined, plan["max_depth"]),
        ]
        lines += [
            "- %s (%s)" % (s["name"], _where(s["file"], s.get("line"))) for s in untested
        ] or ["- none"]

        lines += ["", "Endpoints that reach the change (%d)" % len(plan["endpoints"])]
        for endpoint in plan["endpoints"]:
            lines.append(
                "- %s -> %s (%s), reaches %s"
                % (
                    endpoint["key"],
                    endpoint.get("handler") or "?",
                    _where(endpoint.get("file"), endpoint.get("line")),
                    ", ".join(
                        "%s (%s)" % (t["name"], _reach(t["depth"])) for t in endpoint["through"]
                    ),
                )
            )
            for caller in endpoint.get("callers") or []:
                lines.append(
                    "    called from %s%s"
                    % (
                        _where(caller.get("file"), caller.get("line")),
                        " (%s)" % caller["name"] if caller.get("name") else "",
                    )
                )
        if not plan["endpoints"]:
            lines.append(_none_found(plan, "endpoints"))
        lines += ["", "Flows through the change (%d)" % len(plan["flows"])]
        for flow in plan["flows"]:
            entry = flow.get("entry") if isinstance(flow.get("entry"), dict) else {}
            lines.append(
                "- %s [%s], enters at %s (%s), through %s"
                % (
                    flow["name"],
                    flow.get("mechanism") or "?",
                    entry.get("name") or "?",
                    _where(entry.get("file"), entry.get("line")),
                    ", ".join(flow["through"]),
                )
            )
        if not plan["flows"]:
            lines.append(_none_found(plan, "flows"))

        lines += ["", "Run first"]
        for index, test in enumerate(plan["run_first"], 1):
            lines.append(
                "%d. %s: references %s (%s)"
                % (index, test["file"], ", ".join(test["symbols"]), _hops(test["depth"]))
            )
        if not plan["run_first"]:
            lines.append("- no existing test references a changed symbol")
        if plan["endpoints"] or plan["flows"]:
            lines.append(
                "Then exercise the %d endpoint(s) and %d flow(s) above, in the order listed."
                % (len(plan["endpoints"]), len(plan["flows"]))
            )

    if outside:
        lines += [
            "",
            "Changed files with no symbol in the code graph (%d; test files, documents, "
            "configuration, deleted files): run a changed test file itself" % len(outside),
        ]
        lines += [
            "- %s (%s)"
            % (entry.get("file"), _NO_SYMBOL_REASONS.get(entry.get("reason"), entry.get("reason")))
            for entry in outside
        ]
    notes = [_note(note) for note in plan["not_determined"]]
    if plan["graph_lag"]:
        notes.append(
            "code graph refresh: %s; symbols are read from the graph as last indexed"
            % plan["graph_lag"]
        )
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
    base, flags = "", set()
    for arg in argv:
        if arg == "--json":
            flags.add(arg)
        elif arg in ("-h", "--help"):
            flags.add("--help")
        elif not arg.startswith("-") and not base:
            base = arg
        else:
            raise ValueError("unknown argument: " + arg)
    return base, flags


def main(argv: list) -> int:
    try:
        base, flags = _parse(argv)
    except ValueError as exc:
        print("Cognee test plan: %s (see --help)" % exc, file=sys.stderr)
        return 1
    if "--help" in flags:
        print(__doc__.strip())
        return 0
    plan = build_plan(os.getcwd(), base, _code_analysis.runtime())
    if not plan["ok"]:
        print(plan["message"])
        return 2
    print(json.dumps(plan) if "--json" in flags else report(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
