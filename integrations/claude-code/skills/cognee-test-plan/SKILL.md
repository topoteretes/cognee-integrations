---
name: cognee-test-plan
description: >-
  Build a test plan for the current change from Cognee's code graph: the changed
  symbols, the existing tests that reference each, changed code no test references,
  the endpoints and flows through it, and what to run first.
when_to_use: >-
  E.g. "what should I test for this change?", "which tests cover my change?", "is this
  change covered by tests?", "build a test plan for this PR", "which tests do I run
  first?". Not for the change's architecture verdict (cognee-architecture), one
  symbol's callers or impact (cognee-code), proposing rules (cognee-rules), running
  or writing the tests, or coverage percentages.
---

# Test plan for a change


## Visible search progress

Before running a Cognee search, send one short user-visible progress sentence,
for example: "Searching Cognee for the earlier decision…" or "Checking Cognee's
code graph for callers of this function…". Name Cognee in the normal working
text before the tool call; keep this to one update per related search batch.
Afterwards, describe relevant findings, an empty result, or a failed search
accurately. Do not claim Cognee improved the answer merely because a search ran.

## Build the plan

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-test-plan.sh" [<base-ref>] [--report [<path>.md]] [--json]
```

The change is the working tree (uncommitted edits included) against its merge-base
with the base ref. The base defaults to the remote default branch; when the script
says git names none, ask which ref to compare against. Send the one-sentence
progress update first ("Asking Cognee which tests reach this change…").

The script calls no LLM and runs no enola. It re-indexes a working tree edited
since the last index, then sends the diff to the server once: the server reads
the plan off the stored code graph (dependents up to 6 hops). The report has, in
this order:

1. **Changed symbols and the tests that reference them**: each symbol with its file
   and line, how many dependents it has and in which areas (`across 3 area(s): app 8,
   (root) 1, tests 1`; an area is a top-level directory of the repository), and the
   test files that reach it. A line under the heading counts the dependents of the
   change as a whole the same way. `directly`
   means the test names the symbol; `3 hops` means it reaches it through two other
   symbols, so a failure there says less about this symbol.
2. **No test references**: the changed symbols no test file reaches within 6 hops.
3. **Endpoints that reach the change**: method, path, handler, and how near each
   changed symbol is (`its handler` when the symbol handles the route); under it
   the client call sites of the endpoint when the graph has them.
4. **Flows through the change**: the ways into the program (a route, a `main`, a
   framework hook) whose calls reach a changed symbol.
5. **Run first**: every referencing test file once, nearest first, then the
   endpoints and flows to exercise.

The script does not run tests. Turn the test files into the repository's own test
command (for example `pytest <files>`) only when the runner is evident from the
repository, and say that the command is yours.

## Report it honestly

- "No test references" means no test **names a path** to the symbol. A test that
  drives the code through a router, a subprocess, a browser or reflection is
  invisible to the graph. Say "no test references it", not "untested", and look in
  the symbol's package for an integration test before proposing a new one. For
  each symbol that stays uncovered, propose in one line what a test would call.
- Relay every line under **Not determined** as it is. A symbol marked
  `tests not determined` shares its name with another symbol of the repository,
  and the graph holds no reference it could not tie to one of them: the symbol is
  neither covered nor uncovered. A symbol marked `may be incomplete` has tests
  listed for the same reason, and may have more.
- A `code graph refresh:` line means the working tree could not be re-indexed:
  the plan was read from the graph as last indexed, so say that lines may be off.
- **Changed files with no symbol in the code graph** are test files, documents,
  configuration or deleted files, each with the reason. A changed test file is
  itself a test to run.
- Untracked files are not in the diff; the report counts and names them.
- Relay the **Blind spots** section when the plan ends with one: files enola did not
  parse, relations it could not resolve, and each changed file that has no symbols
  because it was not parsed. Code the graph did not see has no tests in this plan:
  say so for a changed file named there, and do not give a cause the section does not.
- Separate what the graph says from your own judgement of what is risky.

## A report with a diagram

When the user wants a picture of the change, something to post on a pull request or a
file to keep, add `--report`. The script prints `Report: <path>`: a Markdown file with
the plan and one Mermaid diagram the server draws (changed symbols by test coverage,
what depends on them one hop away, the test files, the endpoints). Give the user the
path; a terminal does not render Mermaid. The default place is the plugin's state
directory, never the working tree; a path ending in `.md` after `--report` writes
there instead. The server bounds the picture: relay what the report says was left out
(`Not drawn: ...`) and do not redraw or extend it yourself. `Diagrams: this Cognee
server draws none ...` means a newer server draws it. Nothing is posted: the report
ends with the command to post it (`gh pr comment <n> --body-file <path>`); run it only
when the user asks you to and names the pull request.

The plan needs a local Cognee server that has the `test_plan` code operation and a
repository indexed by path (`cognee-index-repo.sh <path>`, see the `cognee-code` skill). When
the script answers with one line saying the server cannot do it (an older server,
Cognee Cloud, a repository indexed from a git URL, an unreachable server), relay
that line and stop; do not substitute a plan guessed from file names.
