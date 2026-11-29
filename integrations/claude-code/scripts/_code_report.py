#!/usr/bin/env python3
"""Areas, blind spots and the Markdown report of a review or a test plan.

The server's ``review`` and ``test_plan`` CODE operations count a change's
dependents by area, say what the code graph did not see (``blind_spots``) and,
on request, draw the change and the declared rules as Mermaid. This module
turns those answers into the lines the scripts print and into one Markdown
file a person can open or post:

* ``area_text`` is the "across 3 areas: api 4, billing 3, web 1" part of a
  line that counts dependents.
* ``blind_spot_lines`` is the "Blind spots" section, ``blind_spot_notice`` its
  one line for the prompt notice.
* ``write_report`` writes the text and the diagrams, each as a fenced
  ``mermaid`` block, to a file under the plugin's state directory (one per
  repository and head commit) or to a given path, and returns the path.

Nothing here draws: a diagram is the server's text, bounded by the server,
which also says what its bound left out. Nothing here posts anything: the
report ends with the ``gh pr comment`` command a person can run.

Stdlib only; no function raises.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

import _code_analysis
import _code_graph

#: Areas a line names; the rest is counted ("+2 more").
MAX_AREAS = 4
#: Changed files a "Blind spots" section names one by one; the rest is counted.
MAX_BLIND_FILES = 8
#: What GitHub accepts in one comment.
GITHUB_COMMENT_MAX_CHARS = 65536
#: The line a report has where a server older than the diagrams drew none.
OLDER_SERVER_LINE = (
    "Diagrams: this Cognee server draws none for a review or a test plan; a newer server does."
)


def _counted(counts, name=str) -> list:
    """``[(name, count)]`` of a server's ``{name: count}``, most first."""
    if not isinstance(counts, dict):
        return []
    pairs = [(name(key), int(value or 0)) for key, value in counts.items()]
    return sorted((pair for pair in pairs if pair[1] > 0), key=lambda pair: (-pair[1], pair[0]))


def area_name(area: str, repo: str) -> str:
    """An area as a line names it: its directory, ``(root)`` for the
    repository's own top level, the full name for another repository's."""
    if area == repo:
        return "(root)"
    return area[len(repo) + 1 :] if area.startswith(repo + "/") else area


def area_text(dependents_by, repo: str) -> str:
    """``across 3 area(s): api 4, billing 3, web 1``; "" without the server's grouping.

    An area is a repository and the first directory in it. The first
    ``MAX_AREAS`` are named, most dependents first, and the rest counted.
    """
    areas = _counted(
        dependents_by.get("area") if isinstance(dependents_by, dict) else None,
        lambda area: area_name(str(area), repo),
    )
    if not areas:
        return ""
    text = "across %d area(s): %s" % (
        len(areas),
        ", ".join("%s %d" % pair for pair in areas[:MAX_AREAS]),
    )
    if len(areas) > MAX_AREAS:
        text += ", +%d more" % (len(areas) - MAX_AREAS)
    return text


def of_repo(blind_spots, repo: str) -> dict:
    """The server's ``blind_spots`` for this repository alone (see
    ``_code_analysis.of_repo``); ``{}`` from a server that reports none."""
    if not isinstance(blind_spots, dict):
        return {}
    return {
        "repositories": _code_analysis.of_repo(blind_spots.get("repositories"), repo),
        "files": _code_analysis.of_repo(blind_spots.get("files"), repo),
    }


def _relations(counts) -> str:
    return ", ".join("%d %s" % (count, kind) for kind, count in _counted(counts))


def _repository_lines(entry: dict) -> list:
    lines = []
    files = entry.get("files") if isinstance(entry.get("files"), dict) else {}
    if files:
        causes = [
            "%s: %d" % (c.get("cause"), int(c.get("count") or 0))
            for c in entry.get("skip_causes") or []
            if isinstance(c, dict)
        ]
        causes += [
            "no extractor for %s: %d" % pair for pair in _counted(entry.get("excluded_kinds"))
        ]
        lines.append(
            "enola parsed %s of %s source file(s), %s not%s"
            % (
                files.get("parsed"),
                files.get("seen"),
                files.get("not_parsed"),
                " (%s)" % "; ".join(causes) if causes else "",
            )
        )
    if entry.get("parse_errors"):
        lines.append("%d parse error(s)" % int(entry["parse_errors"]))
    relations = entry.get("relations") if isinstance(entry.get("relations"), dict) else {}
    if relations.get("unresolved"):
        lines.append(
            "relations to a target the graph has no fact for (a package outside the "
            "repository, or code that was not parsed): " + _relations(relations["unresolved"])
        )
    if relations.get("ambiguous"):
        lines.append(
            "relations left out because several facts carry the target's name: "
            + _relations(relations["ambiguous"])
        )
    if relations.get("ambiguous_kept"):
        lines.append(
            "relations kept for each of several same-named symbols, marked ambiguous: "
            + _relations(relations["ambiguous_kept"])
        )
    if relations.get("malformed"):
        lines.append(
            "%d relation(s) enola wrote that could not be read" % int(relations["malformed"])
        )
    cross = entry.get("cross_repo") if isinstance(entry.get("cross_repo"), dict) else {}
    if cross:
        lines.append(
            "across repositories: %d coverage gap(s), %d unresolved edge(s)"
            % (int(cross.get("coverage_gaps") or 0), int(cross.get("unresolved_edges") or 0))
        )
    for account in entry.get("extraction") or []:
        if not isinstance(account, dict):
            continue
        counts = _relations({k: v for k, v in account.items() if k.startswith("unresolved_")})
        partial = account.get("parsed_with_errors") or []
        parts = [
            p
            for p in (counts, "%d file(s) read only in part" % len(partial) if partial else "")
            if p
        ]
        lines.append("extractor %s: %s" % (account.get("name"), "; ".join(parts)))
    if entry.get("not_recorded"):
        lines.append(
            "not recorded at the last index, so unknown (index again to have it): "
            + ", ".join(str(part) for part in entry["not_recorded"])
        )
    return lines


def blind_spot_lines(blind_spots: dict) -> list:
    """The "Blind spots" section; ``[]`` when the server reported none."""
    if not isinstance(blind_spots, dict):
        return []
    lines = []
    for entry in blind_spots.get("repositories") or []:
        lines.extend("  - %s: %s" % (entry.get("repo"), line) for line in _repository_lines(entry))
    files = [f for f in blind_spots.get("files") or [] if isinstance(f, dict)]
    lines.extend("  - " + str(f.get("statement") or f.get("file")) for f in files[:MAX_BLIND_FILES])
    if len(files) > MAX_BLIND_FILES:
        lines.append(
            "  (%d more changed file(s) not parsed; --json lists all)"
            % (len(files) - MAX_BLIND_FILES)
        )
    if not lines:
        return []
    return [
        "Blind spots (what the code graph did not see, so an empty answer is not proof):",
        *lines,
    ]


def blind_spot_notice(blind_spots: dict) -> str:
    """One line for the prompt notice; "" when the server reported none."""
    if not isinstance(blind_spots, dict):
        return ""
    parts = []
    not_parsed = unresolved = unknown = 0
    for entry in blind_spots.get("repositories") or []:
        files = entry.get("files") if isinstance(entry.get("files"), dict) else {}
        not_parsed += int(files.get("not_parsed") or 0)
        relations = entry.get("relations") if isinstance(entry.get("relations"), dict) else {}
        unresolved += sum(count for _kind, count in _counted(relations.get("unresolved")))
        unresolved += sum(count for _kind, count in _counted(relations.get("ambiguous")))
        unknown += 1 if entry.get("not_recorded") else 0
    files = [f for f in blind_spots.get("files") or [] if isinstance(f, dict)]
    if files:
        parts.append(
            "%d changed file(s) not parsed (%s%s)"
            % (
                len(files),
                ", ".join(str(f.get("file")) for f in files[:2]),
                ", +%d more" % (len(files) - 2) if len(files) > 2 else "",
            )
        )
    if not_parsed:
        parts.append("%d source file(s) not parsed" % not_parsed)
    if unresolved:
        parts.append("%d relation(s) not resolved" % unresolved)
    if unknown:
        parts.append("extraction quality not recorded for %d repository(ies)" % unknown)
    if not parts:
        return ""
    return "Blind spots of the code graph: %s. The report lists them." % "; ".join(parts)


# -- Report file -------------------------------------------------------------------


def default_path(kind: str, repo_root: str) -> Path:
    """Where a report goes unasked: the plugin's state directory, never the
    repository's working tree; one file per kind, repository and head commit."""
    head = _code_graph._run_git(["rev-parse", "HEAD"], repo_root).strip()
    name = "%s-%s-%s.md" % (kind, _code_graph._repo_slug(repo_root), head[:12] or "no-commit")
    return _code_analysis._STATE_DIR / "reports" / name


def _not_drawn(diagram: dict) -> str:
    """What the server's bound left out of a diagram, in words; "" when nothing."""
    left = diagram.get("not_drawn") if isinstance(diagram.get("not_drawn"), dict) else {}
    bound = diagram.get("bound") if isinstance(diagram.get("bound"), dict) else {}
    parts = []
    if left.get("beyond_diagram_depth"):
        parts.append(
            "%d dependent(s) more than %s hop(s) from the change"
            % (left["beyond_diagram_depth"], bound.get("diagram_depth", "?"))
        )
    if left.get("over_diagram_max_nodes"):
        parts.append(
            "%d node(s) over the limit of %s"
            % (left["over_diagram_max_nodes"], bound.get("diagram_max_nodes", "?"))
        )
    if left.get("edges"):
        parts.append(
            "%d edge(s) over the limit of %s" % (left["edges"], bound.get("diagram_max_edges", "?"))
        )
    if left.get("components"):
        parts.append("%d component(s)" % left["components"])
    if left.get("rules"):
        parts.append("%d rule(s)" % left["rules"])
    if not parts:
        return ""
    collapsed = [
        "%s %d" % (entry.get("group"), int(entry.get("count") or 0))
        for entry in diagram.get("collapsed") or []
        if isinstance(entry, dict)
    ]
    return "Not drawn: %s%s." % (
        "; ".join(parts),
        " (per package: %s)" % ", ".join(collapsed) if collapsed else "",
    )


def diagram_section(title: str, diagram) -> list:
    """One diagram as Markdown lines: what it shows, what the bound left out,
    the fenced Mermaid text and its legend. A block without a picture gives
    the server's note; no block gives nothing."""
    if not isinstance(diagram, dict):
        return []
    lines = ["## " + title, ""]
    if not diagram.get("source"):
        return [*lines, str(diagram.get("note") or "The server drew no diagram."), ""]
    summary = "%s node(s), %s edge(s)." % (diagram.get("nodes"), diagram.get("edges"))
    if diagram.get("view") == "rules":
        violated = [
            "%s (%s)" % (v.get("rule"), "; ".join(v.get("relations") or []) or "no relation named")
            for v in diagram.get("violated") or []
            if isinstance(v, dict)
        ]
        summary = "%s component(s), %s rule(s) declared; violated: %s." % (
            diagram.get("components"),
            diagram.get("rules"),
            ", ".join(violated) if violated else "none in the stored verdict",
        )
        stale = [str(v.get("rule")) for v in diagram.get("violations_without_rule") or []]
        if stale:
            summary += (
                " The verdict also names rule(s) the indexed graph does not declare: %s."
                % ", ".join(stale)
            )
    left_out = _not_drawn(diagram)
    lines += [summary + (" " + left_out if left_out else ""), ""]
    lines += ["```mermaid", str(diagram["source"]).rstrip("\n"), "```", ""]
    legend = diagram.get("legend") if isinstance(diagram.get("legend"), dict) else {}
    if legend:
        lines += ["Legend: " + "; ".join("%s: %s" % pair for pair in legend.items()) + ".", ""]
    return lines


def render(title: str, text: str, sections: list, path: Path) -> str:
    """The report's Markdown: the text as printed, the sections, and a footer
    that says nothing was posted and how a person posts it."""
    body = ["# " + title, "", "```text", text.rstrip("\n"), "```", ""]
    for section in sections:
        body += section
    command = "gh pr comment <n> --body-file %s" % shlex.quote(str(path))
    footer = [
        "---",
        "",
        "Written by the Cognee plugin; nothing was posted anywhere. To post this report on "
        "a pull request (`<n>` is its number or URL), run:",
        "",
        "    " + command,
        "",
    ]
    size = len("\n".join(body + footer))
    if size > GITHUB_COMMENT_MAX_CHARS:
        footer += [
            "This report is %d characters, over GitHub's limit of %d for one comment: "
            "the command above will be refused. Attach the file instead."
            % (size, GITHUB_COMMENT_MAX_CHARS),
            "",
        ]
    return "\n".join(body + footer)


def write_report(path: Path, title: str, text: str, sections: list) -> dict:
    """Write the report: ``{"ok": True, "path", "chars"}`` or ``{"ok": False, "message"}``."""
    try:
        path = Path(os.path.abspath(os.path.expanduser(str(path))))
        markdown = render(title, text, sections, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(".%s.%d.tmp" % (path.name, os.getpid()))
        tmp.write_text(markdown, encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        return {"ok": False, "message": "could not write the report to %s: %s" % (path, exc)}
    return {"ok": True, "path": str(path), "chars": len(markdown)}


def report_argument(argv: list, index: int) -> tuple:
    """``--report [<path>]`` at ``argv[index]``: ``(path or "", arguments read)``.

    The path is the next argument when it ends in ``.md``; anything else after
    ``--report`` is the script's own (a base ref, another flag).
    """
    following = argv[index + 1] if index + 1 < len(argv) else ""
    if following.lower().endswith(".md") and not following.startswith("-"):
        return following, 2
    return "", 1
