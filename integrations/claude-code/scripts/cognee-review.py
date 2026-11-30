#!/usr/bin/env python3
"""Review what the working tree did to the architecture since a base ref.

Usage:
  cognee-review.py [<base-ref>] [--fail-on <explainers>] [--min-confidence <x>]
                   [--max-spillover <n>] [--target <symbol-or-package>]
                   [--expected <packages>] [--author <name>]
                   [--reviewer-window <commits>] [--report [<path>.md]] [--json]
  cognee-review.py --stored [--json]

<base-ref>:      what to compare against (a branch, tag or commit). Default: the
                 remote default branch (refs/remotes/origin/HEAD); required
                 when git names none.
--fail-on:       comma-separated enola explainers whose new findings count as a
                 regression (cycles, layers, constraints, dead-code, ...).
                 Without --fail-on / --max-spillover everything is reported and
                 nothing is a regression.
--min-confidence: how sure enola must be of a --fail-on finding for it to
                 count, above 0 up to 1. enola's default is 1: only certain
                 findings count, so a heuristic one (dead-code is 0.8) is
                 reported but is not a regression unless this is lowered.
--max-spillover: regression when more than <n> packages are reached outside
                 the scope given with --target / --expected.
--target:        the symbol, type or package you meant to change.
--expected:      comma-separated packages you expected to touch as well.
--author:        whose change this is, for the suggested reviewers. Default:
                 git's user.name as the server reads it for the repository.
--reviewer-window: how many recent commits authorship is measured over
                 (enola's default is 500).
--stored:        print the verdict the server stored for this repository,
                 without running a review (says when the graph was reloaded
                 since).
--json:          print the server's reply instead of the report, with the
                 pieces of the "Where to look" section under `where_to_look`.
--no-where:      skip the "Where to look" section, its two extra calls and the
                 re-index of an edited working tree before the review.
--report:        also write the review as a Markdown file with two diagrams
                 the server draws (Mermaid, which GitHub renders): the change
                 (changed symbols, what depends on them, the tests and the
                 endpoints) and the declared rules (components, rules, the
                 violated ones in red), and print the file's path. Without a
                 path (an argument ending in .md) the file goes to the
                 plugin's state directory, one per repository and head
                 commit, never into the working tree. Nothing is posted: the
                 file ends with the `gh pr comment <n> --body-file <path>`
                 command you can run. The diagrams are bounded by the server,
                 and the report says what the bound left out. A server older
                 than the diagrams gets the report with one line saying so.

The Cognee server runs enola on the repository this checkout was indexed from,
so the review needs a local server with the code analysis API and a repository
indexed by path (cognee-index-repo.sh <path>). The server stores the verdict;
a regression or changed rule files are then shown once at the next prompt.

After the verdict the report says where a reviewer should look: at most five
symbols the change touched, each with its file and line and the reason (how
much depends on it, earlier fix commits that changed it, a new finding, or
that the change removed it), then resolved findings, removed symbols and, with
--target, what the change reached outside it. A place's dependents are grouped
by area (a repository's first directory: "across 3 area(s): api 4, billing 3,
web 1"), and a "Blind spots" section says what the code graph did not see of
the repository (files enola did not parse, relations it could not resolve,
changed files with no symbols for that reason), when the server reports any.
The places come from the server
in one `review` search that carries the change's diff: it reads the changed
symbols, what depends on each (up to 3 hops) and the verdict's findings off the
stored code graph, so it needs a server that has that. Earlier fix commits are
git history: one `touched` analysis. The two calls share 60 seconds; one that
fails or runs out of time costs its part and a line saying so, never the
review. What the graph cannot say (a symbol whose name another symbol shares:
references to it may be missing) is a "Not available" line, never a zero.

Every review also asks enola who should review the change (`check
--reviewers`). The report ends with "Suggested reviewers" when enola names
any: the owner of a touched module in which the author of the change is a
minor contributor.

Exit status: 0 reviewed (clean), 1 regression, 2 the review could not run,
3 the base is not comparable.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _code_analysis
import _code_report
import _code_review

_VALUE_FLAGS = {
    "--fail-on": "fail_on",
    "--min-confidence": "min_confidence",
    "--max-spillover": "max_spillover",
    "--target": "target",
    "--expected": "expected",
    "--author": "author",
    "--reviewer-window": "reviewer_window",
}


def _parse(argv: list) -> tuple:
    base, params, flags = "", {}, set()
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in _VALUE_FLAGS:
            index += 1
            value = argv[index] if index < len(argv) else ""
            name = _VALUE_FLAGS[arg]
            if name in ("fail_on", "expected"):
                params[name] = [item.strip() for item in value.split(",") if item.strip()]
            elif name in ("max_spillover", "reviewer_window"):
                params[name] = int(value)
            elif name == "min_confidence":
                params[name] = float(value)
            else:
                params[name] = value
        elif arg in ("--stored", "--json", "--no-where"):
            flags.add(arg)
        elif arg == "--report":
            flags.add(arg)
            params["report"], read = _code_report.report_argument(argv, index)
            index += read - 1
        elif arg in ("-h", "--help"):
            flags.add("--help")
        elif not arg.startswith("-") and not base:
            base = arg
        else:
            raise ValueError("unknown argument: " + arg)
        index += 1
    return base, params, flags


def main(argv: list) -> int:
    try:
        base, params, flags = _parse(argv)
    except ValueError as exc:
        print("Cognee review: %s (see --help)" % exc, file=sys.stderr)
        return 2
    if "--help" in flags:
        print(__doc__.strip())
        return 0
    report_path = params.pop("report", "")
    if "--report" in flags and flags & {"--stored", "--no-where"}:
        print(
            "Cognee review: --report writes a review with its places and diagrams; "
            "it does not go with --stored or --no-where."
        )
        return 2
    rt = _code_analysis.runtime()
    cwd = os.getcwd()
    if "--stored" in flags:
        answer = _code_review.stored_review(cwd, rt)
        if not answer["ok"]:
            print(answer["message"])
            return 2
        review = answer["review"]
        if not review:
            print("Cognee review: no stored verdict for this repository. Run a review first.")
            return 0
        if "--json" in flags:
            print(json.dumps(review))
        else:
            verdict = review.get("verdict") if isinstance(review.get("verdict"), dict) else {}
            print(
                _code_review.report(
                    review, verdict, review.get("exit_code"), str(review.get("enola_version") or "")
                )
            )
        return 0
    answer = _code_review.run_review(cwd, base, params, rt, refresh="--no-where" not in flags)
    if not answer["ok"]:
        print(answer["message"])
        return 2
    result = answer["result"]
    verdict = result.get("output") if isinstance(result.get("output"), dict) else {}
    where = None
    draws = None
    if "--report" in flags:
        draws = _code_analysis.draws_changes(rt, answer["state"]["dataset"])
    if "--no-where" not in flags and result.get("exit_code") != 3:
        try:
            where = _code_review.where_to_look(
                answer["state"],
                rt,
                result.get("review") or {},
                verdict,
                target=str(params.get("target") or ""),
                graph_lag=answer.get("graph_lag", ""),
                diagram=bool(draws),
            )
        except Exception as exc:  # the verdict is printed whatever happens here
            where = {"places": [], "unavailable": ["where to look: %s" % str(exc)[:160]]}
    if "--json" in flags:
        print(json.dumps({**result, "where_to_look": where} if where is not None else result))
    else:
        print(
            _code_review.report(
                result.get("review") or {},
                verdict,
                result.get("exit_code"),
                str(result.get("enola_version") or ""),
            )
        )
        if where is not None:
            print("\n".join(_code_review.where_lines(where)))
    if "--report" in flags:
        written = _code_review.write_report(
            answer["state"], rt, result, where, draws, path=report_path
        )
        # With --json the reply is the only thing on stdout.
        print(
            ("Report: " + written["path"])
            if written["ok"]
            else "Cognee review: " + written["message"],
            file=sys.stderr if "--json" in flags else sys.stdout,
        )
    exit_code = result.get("exit_code")
    return exit_code if exit_code in (1, 3) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
