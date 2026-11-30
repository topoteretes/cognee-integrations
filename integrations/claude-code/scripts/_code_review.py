#!/usr/bin/env python3
"""Architecture review of a change (enola ``check``, run by the Cognee server).

Its parts, shared by ``cognee-review.py`` and the prompt hook:

* ``run_review`` asks the server to grade the working tree of the checkout's
  path-indexed repository against a base ref. The server stores the verdict on
  the repository's code graph.
* ``report`` renders a verdict as a short text report.
* ``where_to_look`` asks the server, in one ``review`` CODE operation that
  carries the change's diff, for the places a reviewer should read first: the
  symbols the change touched, how much depends on each (counted over the stored
  graph), the stored verdict's findings that name them and the symbols the
  change removed, most depended-on first. Which symbols fix commits changed
  before is git history, so it stays one ``touched`` analysis. Both calls are
  optional and share one time budget. The same answer groups each place's
  dependents by area and says what the code graph did not see (blind spots).
* ``write_report`` writes the review as a Markdown file with the server's
  diagrams of the change and of the declared rules (``_code_report``).
* ``reviewer_lines`` renders the reviewers enola suggests for the change
  (``check --reviewers``, which every review asks for).
* ``prompt_notice`` is the prompt hook's part. A review run by the script leaves
  a marker for its repository; while the marker is pending, the next prompt
  reads the stored verdict with the ``review`` CODE operation and, when it
  reports a regression or changed rule files, returns a short block once for
  that verdict. A verdict that fails its policy opens with a line that says so
  and which rules it breaks. Without a marker it costs one file read and no
  request. A review the gate ran by itself (``auto-review.py``) also leaves its
  "Where to look" lines in the marker, with one line on blind spots and the
  path of its report file, and those and its suggested reviewers are shown
  once even when the verdict is clean.

Nothing here runs enola, and nothing here decides to run a review.
"""

from __future__ import annotations

import time

import _code_analysis
import _code_graph
import _code_report

FEATURE = "review"
#: Seconds the prompt hook waits for the stored verdict.
NOTICE_TIMEOUT_SECONDS = 2.0
#: Prompts that may fail to read the verdict before the marker is dropped.
NOTICE_MAX_ATTEMPTS = 3
NOTICE_MAX_CHARS = 900
_MAX_LISTED = 8
#: Failing findings a prompt notice lists (the rest is counted).
_NOTICE_FAILURES = 4
#: Places a "Where to look" section lists.
MAX_PLACES = 5
#: Seconds the two calls of ``where_to_look`` may take in all.
WHERE_BUDGET_SECONDS = 60.0
#: Seconds a report waits for the server's diagram of the declared rules.
RULES_DIAGRAM_TIMEOUT_SECONDS = 20.0
#: Seconds a review waits for the re-index of a working tree edited since the last one.
REFRESH_TIMEOUT_SECONDS = 60.0
#: Commit subjects that count as a fix (``touched``'s subject filter, a regular expression).
FIX_SUBJECT = "(?i)\\bfix"
_PLACE_LINE_CHARS = 220
#: The explainers that grade what the repository itself declares: the rules under
#: ``enola/constraints/`` (``constraints``) and the layer order and intent of
#: ``enola-intent.yaml`` (``layers``, ``intent``). enola is certain of a breach of
#: those (confidence 1.0), so naming them in ``fail_on`` fails a change that breaks
#: a declared rule and nothing else: an undeclared layer order or a heuristic
#: finding stays below the confidence floor (checked against enola 0.5.4).
DECLARED_RULE_EXPLAINERS = ("constraints", "layers", "intent")


def default_base(repo_root: str) -> str:
    """The remote default branch (``origin/main``), or "" when git names none."""
    return _code_graph._run_git(
        ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], repo_root
    ).strip()


def change_diff(repo_root: str, base_commit: str) -> str:
    """The working tree's diff against ``base_commit``, without the snapshot
    enola writes into the repository (``.enola/``): the index's own output."""
    return _code_graph._run_git(
        ["diff", base_commit, *_code_graph._FINGERPRINT_PATHSPEC], repo_root
    )


def _marker_path(repo_root: str):
    return _code_analysis.repo_state_path(repo_root)


def run_review(
    cwd: str,
    base: str,
    params: dict,
    rt: dict,
    *,
    opener=None,
    timeout: float = 600.0,
    refresh: bool = False,
) -> dict:
    """``{"ok": True, "result", "state", "graph_lag"}`` or ``{"ok": False, "message", "code"}``.

    With ``refresh``, a working tree edited since the last index is re-indexed
    before the review, so the verdict and the places read after it describe
    the same graph; ``graph_lag`` says why when that could not be done ("" otherwise).
    """
    state, message = _code_analysis.indexed_repo(cwd, FEATURE, rt)
    if not state:
        return {"ok": False, "code": "not_indexed_by_path", "message": message}
    base = base or default_base(state["repo_root"])
    if not base:
        return {
            "ok": False,
            "code": "no_base",
            "message": "Cognee review: name the base ref to compare against (for example "
            "`cognee-review.sh main`); this checkout has no remote default branch "
            "(refs/remotes/origin/HEAD).",
        }
    lag = ""
    if refresh:
        try:
            lag = _refresh_graph(state, rt, REFRESH_TIMEOUT_SECONDS, opener)
        except Exception as exc:
            lag = str(exc)[:160]
    answer = _code_analysis.analyze(
        rt,
        FEATURE,
        "check",
        {"base": base, "reviewers": True, **params},
        state["dataset"],
        timeout=timeout,
        opener=opener,
    )
    if not answer["ok"]:
        return answer
    review = answer["result"].get("review") or {}
    if review.get("reviewed_at"):
        marker = _code_analysis.read_json(_marker_path(state["repo_root"]))
        # A new verdict: the lines an earlier automatic review left are not its.
        marker.update(
            pending=str(review["reviewed_at"]),
            attempts=0,
            where=[],
            where_for="",
            blind="",
            report="",
        )
        _code_analysis.write_json(_marker_path(state["repo_root"]), marker)
    return {"ok": True, "result": answer["result"], "state": state, "graph_lag": lag}


def stored_review(cwd: str, rt: dict, *, timeout=30.0, opener=None) -> dict:
    """The verdict the server stored for this checkout's repository:
    ``{"ok": True, "review": dict | None}`` or a failure."""
    state, message = _code_analysis.indexed_repo(cwd, FEATURE, rt)
    if not state:
        return {"ok": False, "code": "not_indexed_by_path", "message": message}
    return _read_review(state, rt, timeout=timeout, opener=opener)


def _read_review(state: dict, rt: dict, *, timeout, opener=None) -> dict:
    repo = _code_analysis.repo_name(state)
    answer = _code_analysis.code_operation(
        rt, state["dataset"], {"operation": "review", "repo": repo}, timeout=timeout, opener=opener
    )
    if not answer["ok"]:
        if answer["code"] == "unknown_operation":
            answer["message"] = _code_analysis.unsupported_message(
                FEATURE, rt, "this server has no review CODE operation"
            )
        else:
            answer["message"] = "Cognee review: could not read the stored verdict: " + str(
                answer["message"]
            )
        return answer
    reviews = [r for r in answer["raw"].get("reviews") or [] if isinstance(r, dict)]
    exact = [r for r in reviews if r.get("repo") == repo]
    return {"ok": True, "review": (exact or reviews or [None])[0]}


# -- Report ----------------------------------------------------------------------


def _counts(mapping) -> str:
    if not isinstance(mapping, dict) or not mapping:
        return ""
    items = sorted(mapping.items(), key=lambda item: (-int(item[1] or 0), str(item[0])))
    return ", ".join("%s %s" % (name, count) for name, count in items)


def _finding_line(finding: dict) -> str:
    where = ""
    for evidence in finding.get("evidence") or []:
        if isinstance(evidence, dict) and evidence.get("file"):
            where = " (%s%s)" % (
                evidence["file"],
                ":%s" % evidence["line"] if evidence.get("line") else "",
            )
            break
    confidence = finding.get("confidence")
    sure = ", confidence %s" % confidence if isinstance(confidence, (int, float)) else ""
    return "[%s] %s%s%s" % (
        finding.get("source") or "?",
        finding.get("title") or "",
        where,
        sure,
    )


def below_floor_line(verdict: dict) -> str:
    """One line when findings of the --fail-on explainers did not count because enola
    was less sure of them than the policy's confidence floor; "" when none."""
    policy = verdict.get("policy") or {}
    explainers = policy.get("fail_explainers") or []
    floor = policy.get("min_confidence")
    if not explainers or not isinstance(floor, (int, float)):
        return ""
    confidences = [
        finding["confidence"]
        for finding in (verdict.get("diff") or {}).get("findings_new") or []
        if isinstance(finding, dict)
        and finding.get("source") in explainers
        and isinstance(finding.get("confidence"), (int, float))
        and finding["confidence"] < floor
    ]
    if not confidences:
        return ""
    return (
        "%d new finding(s) of the --fail-on explainers did not count: enola's confidence "
        "in them (highest %s) is below the floor %s. Pass --min-confidence %s to count them."
        % (len(confidences), max(confidences), floor, max(confidences))
    )


def is_regression(verdict: dict, exit_code) -> bool:
    return str(verdict.get("status") or "").lower() == "regression" or exit_code == 1


def _scope_lines(verdict: dict) -> list:
    """What the change reached outside the scope it declared (``target``/``expected``)."""
    lines = []
    breached = {
        str((b.get("measurement") or {}).get("name") or "")
        for b in verdict.get("breaches") or []
        if isinstance(b, dict)
    }
    for measurement in verdict.get("measurements") or []:
        if not isinstance(measurement, dict) or not measurement.get("count"):
            continue
        line = "%s %s" % (measurement["count"], measurement.get("label") or measurement.get("name"))
        if measurement.get("name") in breached:
            line += " (over the limit)"
        lines.append(line)
    spillover = verdict.get("spillover")
    if isinstance(spillover, list) and spillover:
        names = [s if isinstance(s, str) else str(s.get("name") or s) for s in spillover]
        lines.append("reached: " + ", ".join(names[:_MAX_LISTED]))
    return lines


def failure_summary(verdict: dict) -> str:
    """What made a verdict fail its policy, in one clause: how many of the failing
    findings break a rule the repository declares, how many others, and the scope."""
    failures = [f for f in verdict.get("failures") or [] if isinstance(f, dict)]
    declared = sum(1 for f in failures if f.get("source") in DECLARED_RULE_EXPLAINERS)
    parts = []
    if declared:
        parts.append("%d declared rule violation(s)" % declared)
    if len(failures) - declared:
        parts.append("%d other failing finding(s)" % (len(failures) - declared))
    breaches = [b for b in verdict.get("breaches") or [] if isinstance(b, dict)]
    if breaches:
        parts.append("%d scope limit(s) exceeded" % len(breaches))
    explainers = (verdict.get("policy") or {}).get("fail_explainers") or []
    return (", ".join(parts) or "the policy failed") + (
        " (fail-on %s)" % ",".join(str(e) for e in explainers) if explainers else ""
    )


def status_line(verdict: dict, exit_code) -> str:
    status = str(verdict.get("status") or "unknown")
    if exit_code == 3:
        reason = ((verdict.get("diff") or {}).get("comparability") or {}).get("reason") or ""
        return "Status: DECLINED, the base is not comparable%s" % (": " + reason if reason else "")
    if is_regression(verdict, exit_code):
        return "Status: REGRESSION, the review's policy failed: " + failure_summary(verdict)
    return "Status: %s" % status


def suggested_reviewers(verdict: dict) -> list:
    """The reviewers enola suggests (``check --reviewers``), one per touched module.

    enola measures who wrote each module the change touched over the last
    ``window`` commits. It suggests a module's owner when the author of the
    change is a minor contributor there and is not that owner; an author it
    cannot place in the history gets no suggestion. ``[]`` when it gave none.
    """
    reviewers = verdict.get("reviewers") if isinstance(verdict.get("reviewers"), dict) else {}
    actor = str(reviewers.get("actor") or "")
    return [
        {
            "reviewer": str(route["owner"]),
            "module": str(route.get("module") or ""),
            "owner_share": route.get("owner_share"),
            "actor": actor,
            "actor_share": route.get("actor_share") or 0,
            "window": reviewers.get("window"),
        }
        for route in reviewers.get("routes") or []
        if isinstance(route, dict)
        and route.get("actor_is_minor")
        and route.get("owner")
        and route["owner"] != actor
    ]


def _percent(share) -> str:
    return "%d%%" % round(share * 100) if isinstance(share, (int, float)) else "?"


def reviewer_lines(verdict: dict) -> list:
    """The "Suggested reviewers" section of the report; ``[]`` when enola suggested none."""
    suggested = suggested_reviewers(verdict)
    if not suggested:
        return []
    lines = [
        "Suggested reviewers (authorship over the last %s commits; never part of the verdict):"
        % (suggested[0]["window"] or "?")
    ]
    lines.extend(
        "  - %s: wrote %s of %s, %s wrote %s"
        % (
            entry["reviewer"],
            _percent(entry["owner_share"]),
            entry["module"],
            entry["actor"] or "the author",
            _percent(entry["actor_share"]),
        )
        for entry in suggested
    )
    return lines


def reviewer_notice_line(verdict: dict) -> str:
    """One line for the prompt notice: each suggested reviewer with the modules
    they own; "" when enola suggested none."""
    modules: dict = {}
    for entry in suggested_reviewers(verdict):
        modules.setdefault(entry["reviewer"], []).append(entry["module"])
    if not modules:
        return ""
    return "Suggested reviewers: " + "; ".join(
        "%s (%s%s)"
        % (
            name,
            ", ".join(owned[:_MAX_LISTED]),
            ", +%d more" % (len(owned) - _MAX_LISTED) if len(owned) > _MAX_LISTED else "",
        )
        for name, owned in modules.items()
    )


def report(review: dict, verdict: dict, exit_code, enola_version: str = "") -> str:
    """The compact report of one verdict. ``review`` is the stored record (repo,
    base, base_commit, reviewed_at, rule_files_changed and, when read back, the
    current graph snapshot)."""
    lines = [
        "Cognee review: %s against %s (merge-base %s)%s"
        % (
            review.get("repo") or "repository",
            review.get("base") or "?",
            str(review.get("base_commit") or "?")[:10],
            ", enola " + enola_version if enola_version else "",
        ),
        status_line(verdict, exit_code),
    ]
    rule_files = [str(f) for f in review.get("rule_files_changed") or []]
    if rule_files:
        lines.append(
            "!! RULE FILES CHANGED by this change: %s. The change alters the rules it is "
            "graded by; review those edits first." % ", ".join(rule_files)
        )
    current = review.get("current_graph_snapshot_id")
    if current and review.get("graph_snapshot_id") and current != review["graph_snapshot_id"]:
        lines.append(
            "The code graph was reloaded since this review (reviewed %s): it describes an "
            "earlier graph. Run the review again." % (review.get("reviewed_at") or "earlier")
        )
    failures = [f for f in verdict.get("failures") or [] if isinstance(f, dict)]
    if failures:
        lines.append("Failed the policy:")
        lines.extend("  - " + _finding_line(f) for f in failures[:_MAX_LISTED])
        if len(failures) > _MAX_LISTED:
            lines.append("  (%d more; --json prints all)" % (len(failures) - _MAX_LISTED))
    new = [f for f in (verdict.get("diff") or {}).get("findings_new") or [] if isinstance(f, dict)]
    if new:
        by_explainer: dict = {}
        for finding in new:
            name = str(finding.get("source") or "?")
            by_explainer[name] = by_explainer.get(name, 0) + 1
        lines.append("New findings by explainer: " + _counts(by_explainer))
        lines.extend("  - " + _finding_line(f) for f in new[:_MAX_LISTED])
        if len(new) > _MAX_LISTED:
            lines.append("  (%d more; --json prints all)" % (len(new) - _MAX_LISTED))
    else:
        lines.append("New findings: none")
    below_floor = below_floor_line(verdict)
    if below_floor:
        lines.append(below_floor)
    added = _counts(verdict.get("edge_kinds_added"))
    removed = _counts(verdict.get("edge_kinds_removed"))
    lines.append(
        "Edges added: %s%s; removed: %s%s"
        % (
            verdict.get("edges_added", 0),
            " (" + added + ")" if added else "",
            verdict.get("edges_removed", 0),
            " (" + removed + ")" if removed else "",
        )
    )
    lines.append(
        "Facts added: %s; removed: %s; changed: %s"
        % (
            verdict.get("facts_added", 0),
            verdict.get("facts_removed", 0),
            verdict.get("facts_changed", 0),
        )
    )
    scope = _scope_lines(verdict)
    lines.append(
        "Outside the expected scope: " + ("; ".join(scope) if scope else "nothing reported")
    )
    lines.extend(reviewer_lines(verdict))
    return "\n".join(lines)


# -- Where to look ---------------------------------------------------------------


def _reason(answer: dict) -> str:
    return " ".join(str(answer.get("message") or answer.get("code") or "failed").split())[:160]


def _refresh_graph(state: dict, rt: dict, timeout: float, opener=None) -> str:
    """Load a working tree edited since the last index, so the review and the
    graph operations that take its diff read the code under review (the graph's
    line numbers are those of the last index); "" or why the graph may lag."""
    kwargs = {"run_in_background": False, "timeout": timeout}
    if opener is not None:
        kwargs["opener"] = opener
    outcome = _code_graph.reingest_if_changed(
        state["repo_root"], rt["service_url"], rt.get("api_key", ""), **kwargs
    )
    if outcome.get("changed") is False or outcome.get("submitted"):
        return ""
    return str(outcome.get("error") or "the re-index was not started")[:160]


def where_to_look(
    state: dict,
    rt: dict,
    review: dict,
    verdict: dict,
    *,
    target: str = "",
    graph_lag: str = "",
    budget: float = WHERE_BUDGET_SECONDS,
    opener=None,
    diagram: bool = False,
) -> dict:
    """The pieces of the "Where to look" section, as data.

    ``changed_symbols`` and ``places`` are the server's (the ``review`` CODE
    operation, given the diff since the merge-base and read after ``check``
    stored its verdict): every symbol the change touches with ``dependents`` /
    ``direct_dependents`` and ``name_shared_by``, and every place with a reason
    to read it, most depended-on first. This adds ``fix_commits`` (``touched``
    over the history before the merge-base, commits whose subject matches
    ``FIX_SUBJECT``) and each place's ``reasons``; a changed symbol whose only
    reason is an earlier fix is a place after the server's. The report lists
    ``MAX_PLACES`` of them and counts the rest. ``unavailable`` has one line
    per part that failed, ran out of time or that the graph cannot say; the
    rest is still there. ``graph_lag`` is ``run_review``'s: why the graph could
    not be brought up to the working tree before the review.

    ``impact`` (the dependents of the change as a whole, grouped) and
    ``blind_spots`` (what the graph did not see of this repository) are the
    server's as well, None and ``{}`` from a server older than them. With
    ``diagram`` the same search asks for the change drawn as Mermaid
    (``diagram``: the server's block); ask only a server that draws
    (``_code_analysis.draws_changes``).
    """
    deadline = time.monotonic() + budget
    root = str(state["repo_root"])
    repo = _code_analysis.repo_name(state)
    base_commit = str(review.get("base_commit") or "")
    diff = verdict.get("diff") if isinstance(verdict.get("diff"), dict) else {}
    where = {
        "base_commit": base_commit,
        "changed_symbols": [],
        "resolved_findings": [
            f for f in diff.get("findings_resolved") or [] if isinstance(f, dict)
        ],
        "outside_scope": _scope_lines(verdict) if target else [],
        "target": target,
        "places": [],
        "impact": None,
        "blind_spots": {},
        "diagram": None,
        "unavailable": [],
    }

    def remaining() -> float:
        return deadline - time.monotonic()

    out_of_time = {"code": "timeout", "message": "no time left in the review's budget"}
    change = change_diff(root, base_commit) if base_commit else ""
    if not change.strip():
        where["unavailable"].append(
            "changed symbols: git shows no diff against the merge-base %s"
            % (base_commit[:10] or "?")
        )
        return where
    if graph_lag:
        where["unavailable"].append(
            "code graph refresh: %s; symbols are read from the graph as last indexed" % graph_lag
        )
    answer = (
        _code_analysis.code_operation(
            rt,
            state["dataset"],
            {
                "operation": "review",
                "repo": repo,
                "diff": change,
                **({"diagram": "mermaid", "view": "change"} if diagram else {}),
            },
            timeout=remaining(),
            opener=opener,
        )
        if remaining() > 0
        else {"ok": False, **out_of_time}
    )
    found = answer["raw"].get("where_to_look") if answer["ok"] else None
    if not answer["ok"]:
        where["unavailable"].append("changed symbols: " + _reason(answer))
        return where
    if not isinstance(found, dict):
        where["unavailable"].append(
            "where to look: "
            + _code_analysis.newer_server_message(
                FEATURE, rt, "`where_to_look` in its review CODE operation"
            )
        )
        return where
    symbols = _code_analysis.of_repo(found.get("changed_symbols"), repo)
    places = _code_analysis.of_repo(found.get("places"), repo)
    where["max_depth"] = found.get("max_depth")
    where["impact"] = found.get("impact") if isinstance(found.get("impact"), dict) else None
    where["blind_spots"] = _code_report.of_repo(found.get("blind_spots"), repo)
    where["diagram"] = answer["raw"].get("diagram") if diagram else None
    where["changed_symbols"] = symbols
    where["unavailable"].extend(
        "%s%s: %s"
        % (
            note.get("what") or "?",
            " of %s" % note["symbol"] if note.get("symbol") else "",
            note.get("reason") or "no reason given",
        )
        for note in found.get("not_determined") or []
        if isinstance(note, dict) and note.get("repo", repo) == repo
    )

    if symbols and base_commit:
        answer = (
            _code_analysis.analyze(
                rt,
                FEATURE,
                "touched",
                {"rev": base_commit, "subject": FIX_SUBJECT, "top": 0},
                state["dataset"],
                timeout=remaining(),
                opener=opener,
            )
            if remaining() > 0
            else {"ok": False, **out_of_time}
        )
        if not answer["ok"]:
            where["unavailable"].append("fix history: " + _reason(answer))
        else:
            ranking = (answer["result"].get("output") or {}).get("ranking") or []
            counts = {
                str(r.get("id") or r.get("name")): int(r.get("count") or 0)
                for r in ranking
                if isinstance(r, dict)
            }
            for symbol in symbols:
                count = counts.get(str(symbol.get("id") or "")) or counts.get(symbol["name"]) or 0
                if count:
                    symbol["fix_commits"] = count

    by_key = {(s["name"], s["file"]): s for s in symbols}
    placed = {(p["symbol"], p["file"]) for p in places}
    # The server knows no git history: a symbol only fix commits point at is added.
    places += [
        {
            "symbol": s["name"],
            "repo": repo,
            "file": s["file"],
            "line": s.get("line"),
            "changed": True,
            "removed": False,
            "dependents": 0,
            "direct_dependents": 0,
            "findings": [],
        }
        for s in sorted(symbols, key=lambda s: -int(s.get("fix_commits") or 0))
        if s.get("fix_commits") and (s["name"], s["file"]) not in placed
    ]
    for place in places:
        place["reasons"] = _reasons(place, by_key.get((place["symbol"], place["file"])) or {})
    where["places"] = places
    return where


def _reasons(place: dict, symbol: dict) -> list:
    """Why a place is worth reading, in the report's words. ``symbol`` is the
    changed symbol the place is, ``{}`` for a place the change did not touch."""
    reasons = []
    dependents = int(place.get("dependents") or 0)
    if dependents:
        notes = ["%d directly" % int(place.get("direct_dependents") or 0)]
        shared = int(symbol.get("name_shared_by") or 0)
        if shared:
            notes.append(
                "%d other symbol(s) share its name, so the count may be incomplete" % shared
            )
        areas = _code_report.area_text(place.get("dependents_by"), str(place.get("repo") or ""))
        reasons.append(
            "%d symbol(s) depend on it (%s)%s"
            % (dependents, "; ".join(notes), " " + areas if areas else "")
        )
    if symbol.get("fix_commits"):
        reasons.append("changed by %d fix commit(s) before" % symbol["fix_commits"])
    for finding in place.get("findings") or []:
        reason = "new finding [%s]" % (finding.get("source") or "?")
        if reason not in reasons:
            reasons.append(reason)
    if place.get("removed"):
        reasons.append("removed by this change; check what still refers to it")
    return reasons


def place_lines(where: dict) -> list:
    """One line per place, for the first ``MAX_PLACES``: ``symbol (file:line): reasons``."""
    lines = []
    for place in (where.get("places") or [])[:MAX_PLACES]:
        location = str(place.get("file") or "")
        if location and place.get("line"):
            location += ":%s" % place["line"]
        line = "%s%s: %s" % (
            place.get("symbol") or "?",
            " (%s)" % location if location else "",
            "; ".join(place.get("reasons") or []),
        )
        lines.append(line[:_PLACE_LINE_CHARS])
    return lines


def where_lines(where: dict) -> list:
    """The "Where to look" section of the report."""
    lines = ["Where to look:"]
    places = place_lines(where)
    lines.extend("  %d. %s" % (index + 1, line) for index, line in enumerate(places))
    if not places:
        changed = len(where.get("changed_symbols") or [])
        lines.append(
            "  nothing stands out: %d changed symbol(s), none with dependents, earlier fixes, "
            "a new finding or removed" % changed
        )
    more = len(where.get("places") or []) - len(places)
    if more:
        lines.append("  (%d more place(s) had a reason; --json lists all the pieces)" % more)
    resolved = where.get("resolved_findings") or []
    if resolved:
        lines.append("Resolved findings: %d" % len(resolved))
        lines.extend("  - " + _finding_line(f) for f in resolved[:_MAX_LISTED])
    removed = [p for p in where.get("places") or [] if p.get("removed")]
    if removed:
        lines.append(
            "Removed symbols: "
            + ", ".join(p["symbol"] for p in removed[:_MAX_LISTED])
            + (" (+%d more)" % (len(removed) - _MAX_LISTED) if len(removed) > _MAX_LISTED else "")
        )
    if where.get("target"):
        scope = where.get("outside_scope") or []
        lines.append(
            "Reached outside %s: %s" % (where["target"], "; ".join(scope) if scope else "nothing")
        )
    lines.extend(_code_report.blind_spot_lines(where.get("blind_spots") or {}))
    lines.extend("Not available: " + line for line in where.get("unavailable") or [])
    return lines


def note_where(repo_root: str, review: dict, where: dict, report: str = "") -> None:
    """Leave an automatic review's places for the next prompt's notice, with
    one line on the graph's blind spots and the path of its report file."""
    marker = _code_analysis.read_json(_marker_path(repo_root))
    marker.update(
        where=place_lines(where),
        where_for=str(review.get("reviewed_at") or ""),
        blind=_code_report.blind_spot_notice(where.get("blind_spots") or {}),
        report=report,
    )
    _code_analysis.write_json(_marker_path(repo_root), marker)


# -- Report file -------------------------------------------------------------------


def rules_diagram(state: dict, rt: dict, *, timeout=RULES_DIAGRAM_TIMEOUT_SECONDS, opener=None):
    """The server's diagram of the repository's declared components and rules
    (its ``review`` CODE operation, view ``rules``): the block, or a line that
    says why there is none."""
    answer = _code_analysis.code_operation(
        rt,
        state["dataset"],
        {
            "operation": "review",
            "repo": _code_analysis.repo_name(state),
            "diagram": "mermaid",
            "view": "rules",
        },
        timeout=timeout,
        opener=opener,
    )
    if not answer["ok"]:
        return "Rules diagram: not available (%s)." % _reason(answer)
    return answer["raw"].get("diagram")


def write_report(
    state: dict,
    rt: dict,
    result: dict,
    where,
    draws,
    *,
    path: str = "",
    opener=None,
) -> dict:
    """Write a review as Markdown: the report as printed, then the change and
    the rules diagrams. ``{"ok": True, "path", "chars"}`` or ``{"ok": False, "message"}``.

    ``result`` is the server's reply to ``check``, ``where`` what
    ``where_to_look`` returned (asked with ``diagram`` when ``draws``), and
    ``draws`` is ``_code_analysis.draws_changes``: a server that draws none
    gets one line saying a newer one does, and no picture is made here.
    ``path`` "" is the default place (``_code_report.default_path``).
    """
    review = result.get("review") or {}
    verdict = result.get("output") if isinstance(result.get("output"), dict) else {}
    text = report(review, verdict, result.get("exit_code"), str(result.get("enola_version") or ""))
    if where is not None:
        text += "\n" + "\n".join(where_lines(where))
    sections = []
    if draws:
        change = (where or {}).get("diagram")
        sections.append(
            _code_report.diagram_section("Change diagram", change)
            or ["Change diagram: not available (the change was not read from the graph).", ""]
        )
        rules = rules_diagram(state, rt, opener=opener)
        sections.append(
            [rules, ""]
            if isinstance(rules, str)
            else _code_report.diagram_section("Rules diagram", rules)
        )
    elif draws is False:
        sections.append([_code_report.OLDER_SERVER_LINE, ""])
    else:
        sections.append(["Diagrams: not available (the server could not be asked).", ""])
    target = path or _code_report.default_path("review", str(state["repo_root"]))
    title = "Cognee review: %s against %s" % (
        review.get("repo") or _code_analysis.repo_name(state),
        review.get("base") or "?",
    )
    return _code_report.write_report(target, title, text, sections)


# -- Prompt hook -----------------------------------------------------------------


def _notice_text(
    review: dict, where: list = (), automatic: bool = False, blind: str = "", report: str = ""
) -> str:
    """The block for one stored verdict. ``where`` are the places an automatic
    review left for it: they, and the reviewers enola suggests for an
    ``automatic`` review, are shown even when the verdict is clean. A verdict
    that fails its policy opens with ``!! Cognee code review FAILED``. ``blind``
    (one line on the graph's blind spots) and ``report`` (the path of the
    automatic review's report file) each add one line to a block that is shown."""
    verdict = review.get("verdict") if isinstance(review.get("verdict"), dict) else {}
    regression = is_regression(verdict, review.get("exit_code"))
    rule_files = [str(f) for f in review.get("rule_files_changed") or []]
    where = [str(line) for line in where or [] if str(line).strip()][:MAX_PLACES]
    reviewers = reviewer_notice_line(verdict)
    if not regression and not rule_files and not where and not (automatic and reviewers):
        return ""
    lines = [
        "%s %s against %s (stored verdict, reviewed %s): %s"
        % (
            "!! Cognee code review FAILED:" if regression else "Cognee code review of",
            review.get("repo") or "this repository",
            review.get("base") or "?",
            str(review.get("reviewed_at") or "?")[:19],
            "REGRESSION, " + failure_summary(verdict)
            if regression
            else str(verdict.get("status") or "no regression"),
        )
    ]
    failures = [f for f in verdict.get("failures") or [] if isinstance(f, dict)]
    lines.extend("- " + _finding_line(failure) for failure in failures[:_NOTICE_FAILURES])
    if len(failures) > _NOTICE_FAILURES:
        lines.append("- (%d more failing finding(s))" % (len(failures) - _NOTICE_FAILURES))
    lines.extend("- " + line for line in _scope_lines(verdict)[:2])
    if rule_files:
        lines.append("Rule files changed by the change itself: " + ", ".join(rule_files[:6]))
    current = review.get("current_graph_snapshot_id")
    if current and review.get("graph_snapshot_id") and current != review["graph_snapshot_id"]:
        lines.append("The code graph was reloaded since this review; run it again.")
    lines.append("Full report: cognee-review.sh --stored (the cognee-architecture skill).")
    text = "\n".join(lines)[:NOTICE_MAX_CHARS]
    if reviewers:
        text += "\n" + reviewers
    if where:
        text += "\nWhere to look:\n" + "\n".join("- " + line for line in where)
    if blind:
        text += "\n" + blind
    if report:
        text += "\nReport with diagrams (Markdown, nothing was posted): " + report
    return text


def prompt_notice(cwd: str, rt: dict, *, timeout=NOTICE_TIMEOUT_SECONDS, opener=None) -> tuple:
    """``(text, mark_shown)`` for the prompt hook; ``("", None)`` when there is
    nothing to show. ``mark_shown`` is called once the text was printed.

    ``rt`` is a callable returning the runtime, resolved only when a review is
    pending. The read is bounded by ``timeout`` in elapsed time.
    """
    state = _code_graph.find_indexed_repo(cwd)
    if state.get("spec_kind") != "path" or not state.get("dataset"):
        return "", None
    path = _marker_path(state["repo_root"])
    marker = _code_analysis.read_json(path)
    if not marker.get("pending"):
        return "", None
    runtime = rt() if callable(rt) else rt

    def settle(**changes) -> None:
        marker.update(changes)
        _code_analysis.write_json(path, marker)

    if not _code_analysis.operation_known(runtime, "review"):
        settle(pending="")
        return "", None
    from _deadlines import bounded_call

    try:
        answer = bounded_call(
            lambda: _read_review(state, runtime, timeout=timeout, opener=opener), timeout
        )
    except TimeoutError:
        answer = {"ok": False, "code": "timeout"}
    if not answer["ok"]:
        attempts = int(marker.get("attempts") or 0) + 1
        gone = answer["code"] == "unknown_operation" or attempts >= NOTICE_MAX_ATTEMPTS
        settle(attempts=attempts, pending="" if gone else marker["pending"])
        return "", None
    review = answer["review"] or {}
    reviewed_at = str(review.get("reviewed_at") or "")
    # ``note_where`` names the verdict an automatic review left its places for.
    automatic = bool(reviewed_at) and marker.get("where_for") == reviewed_at
    where = marker.get("where") if automatic else []
    text = ""
    if reviewed_at and reviewed_at != marker.get("shown"):
        text = _notice_text(
            review,
            where if isinstance(where, list) else [],
            automatic,
            str(marker.get("blind") or "") if automatic else "",
            str(marker.get("report") or "") if automatic else "",
        )
    settled = {"pending": "", "attempts": 0, "where": [], "blind": "", "report": ""}
    if not text:
        settle(shown=reviewed_at or marker.get("shown") or "", **settled)
        return "", None

    def mark_shown() -> None:
        settle(shown=reviewed_at, shown_at=time.time(), **settled)

    return text, mark_shown
