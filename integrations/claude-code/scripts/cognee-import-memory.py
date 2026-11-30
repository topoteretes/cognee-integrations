#!/usr/bin/env python3
"""Import the project's hand-written memory files into Cognee as coding lessons.

Usage:
  cognee-import-memory.py [--dry-run] [--no-llm] [--include-user-memory] [--json] [<file>...]

Without a file it finds the repository's memory files: CLAUDE.md,
CLAUDE.local.md, AGENTS.md, GEMINI.md, .cursorrules and .cursor/rules/*.mdc at
the root and in subdirectories (shop/pricing/AGENTS.md governs shop/pricing),
and at the root .github/copilot-instructions.md, MEMORY.md, docs/MEMORY.md and
every *.md under memory/, docs/memory/ and .claude/memory/. Only files git
tracks, or leaves untracked without ignoring them, are found; a sensitive path
(the capture deny list) and a symlink that leaves the repository are left out
and named in the report.

<file>...:              import these files of the repository instead (whatever
                        their name, ignored by git or not). Nothing else is
                        looked for, and no other file's lessons are touched.
--dry-run:              list the files that would be sent, with their sizes,
                        and send nothing.
--no-llm:               no model call on the server: lesson types are read from
                        the wording and only explicit, unambiguous anchors are
                        kept. Changing this replaces every lesson of the files.
--include-user-memory:  also import your own Claude Code auto-memory of this
                        project (~/.claude/projects/<project>/memory/*.md).
--json:                 print the plan and the server's whole report as data
                        (every lesson, also the unchanged ones).

The files' text is redacted like everything the plugin sends (credentials,
keys, connection strings, <private> spans) and posted in one request to the
Cognee server of this session, which stores each statement (a bullet, a
numbered item, a paragraph) as a coding lesson of this project and stamps it
onto the code it names. Lessons go to the repository's dataset and project
scope, where coding memory reads them: those of a session working in this
repository, else what a new session started in it would get (never those of a
session of another directory). Stamps need this checkout indexed by path
(cognee-index-repo.sh <path>): the code graph is brought up to the working tree
first; without an index the lessons are stored unstamped and the report says so.

Importing again converges: an unchanged statement writes nothing and makes no
model call, a changed one replaces its lesson, a removed one removes it (also
when its file was deleted since the last import here).

Exit status: 0 the import ran (or the dry run was printed), 1 bad arguments,
2 the import could not be made.

--auto <cwd> is the automatic import SessionStart starts in the background in
coding mode (COGNEE_MEMORY_FILES=off turns it off); it prints nothing and
writes one line to hook.log.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _code_analysis
import _memory_files

_FLAGS = {"--dry-run", "--no-llm", "--include-user-memory", "--json"}
_AUTO_ARG = "--auto"


def _parse(argv: list) -> tuple:
    flags, paths = set(), []
    for arg in argv:
        if arg in _FLAGS:
            flags.add(arg)
        elif arg in ("-h", "--help"):
            flags.add("--help")
        elif arg.startswith("-"):
            raise ValueError("unknown argument: " + arg)
        else:
            paths.append(arg)
    if paths and "--include-user-memory" in flags:
        raise ValueError("--include-user-memory does not go with named files")
    return flags, paths


def _auto(cwd: str) -> None:
    """The detached automatic import: silent, one ``hook.log`` line."""
    from _plugin_common import hook_log, is_observer_child, quiet_hook_output

    if is_observer_child():
        return
    try:
        with quiet_hook_output("memory-files"):
            outcome = _memory_files.auto_import(cwd, _code_analysis.runtime())
    except Exception as exc:
        hook_log("memory_files_import_failed", {"code": "error", "error": str(exc)[:200]})
        return
    if outcome["imported"]:
        hook_log(
            "memory_files_imported",
            {key: outcome[key] for key in ("files", "stamped", "llm_calls", "totals")},
        )
    elif "failed" in outcome:
        hook_log(
            "memory_files_import_failed", {"code": outcome["failed"], "error": outcome["error"]}
        )
    else:
        hook_log("memory_files_import_skipped", {"reason": outcome["skipped"]})


def main(argv: list) -> int:
    if argv[:1] == [_AUTO_ARG]:
        _auto(argv[1] if len(argv) > 1 else os.getcwd())
        return 0
    try:
        flags, paths = _parse(argv)
    except ValueError as exc:
        print("Cognee memory import: %s (see --help)" % exc, file=sys.stderr)
        return 1
    if "--help" in flags:
        print(__doc__.strip())
        return 0
    outcome = _memory_files.run(
        os.getcwd(),
        _code_analysis.runtime(),
        paths=paths,
        dry_run="--dry-run" in flags,
        use_llm="--no-llm" not in flags,
        include_user_memory="--include-user-memory" in flags,
    )
    if not outcome["ok"]:
        print(outcome["message"])
        return 2
    if "--json" in flags:
        print(
            json.dumps(
                {
                    "plan": outcome["plan"],
                    "graph_lag": outcome["graph_lag"],
                    "result": outcome["result"],
                }
            )
        )
    elif "--dry-run" in flags:
        print(_memory_files.dry_run_report(outcome["plan"]))
    else:
        print(_memory_files.report(outcome))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
