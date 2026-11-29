---
name: cognee-architecture
description: >-
  Explain a repository's architecture (modules, routes, storage, services), find risky
  hotspots, draw a Mermaid diagram of the code graph, or review what a change did to
  the architecture, from Cognee's code graph.
when_to_use: >-
  E.g. "explain the architecture of this repo", "how is this codebase structured?",
  "where are the hotspots?", "which parts are riskiest to change?", "draw a diagram of
  the code graph", "review my change's impact before I merge". Not for lookups or
  indexing (cognee-code); rules (cognee-rules); test plans (cognee-test-plan);
  FigJam diagrams; a bug or security review; or writing CLAUDE.md.
---

# Explain architecture from code facts


## Visible search progress

Before running a Cognee search, send one short user-visible progress sentence,
for example: "Searching Cognee for the earlier decision…" or "Checking Cognee's
code graph for callers of this function…". Name Cognee in the normal working
text before the tool call; keep this to one update per related search batch.
Afterwards, describe relevant findings, an empty result, or a failed search
accurately. Do not claim Cognee improved the answer merely because a search ran.

Run `"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-doctor.sh" --json` and check
`cognee_server` before these queries. `architecture`, `insights`, and diagram output
require server **1.6.3 or newer**. For an older or unknown version, explain the
requirement and stop these operations; do not silently replace them with invented
architecture. Index with the existing `cognee-code` skill if no graph exists.

Cloud indexing requires a git URL, for example:

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-index-repo.sh" https://github.com/org/repo --wait 60
```

Cloud facts reflect pushed commits. Identify that revision/freshness when local
changes have not been pushed and re-indexed. Cloud servers cannot read local paths.

Use these existing search commands (the code dataset resolves from the checkout;
add `--dataset <name>` for a different indexed repository):

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-search.sh" "architecture" --code --code-query '{"operation":"architecture","diagram":"mermaid"}'
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-search.sh" "hotspots" --code --code-query '{"operation":"insights","diagram":"mermaid"}'
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-search.sh" "process_payment" --code --code-query '{"operation":"impact_analysis","targets":["process_payment"],"diagram":"mermaid"}'
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-search.sh" "changes" --code --code-query '{"operation":"delta"}'
```

`architecture` gives the module, route, storage, and service map. `insights` gives
Enola explainer findings and their supporting facts. `impact_analysis` follows the
named target's dependencies; replace the example with the user's actual symbol.
`delta` describes changes from the last index, not an arbitrary unindexed diff.

The findings about one file are also printed without asking, when the file is read and
before it is edited (the default explainers of `COGNEE_FILE_FINDINGS`). For every
finding about a file, of every explainer, add `"file":"<path in the repository>"` to the
`insights` query.

Cite fact names, files, and lines when explaining findings. Separate structural
facts from your interpretation of risk. Render `diagram.source` in a Mermaid block
when requested; if the result has no diagram, say so. Ask for an exact candidate
when a seed is ambiguous. Verify important claims against source before editing.

## Review a change

To review what the working tree (uncommitted edits included) did to the
architecture since it left a base ref, run:

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-review.sh" [<base-ref>] [--fail-on <explainers>] [--min-confidence <x>] [--max-spillover <n>] [--target <symbol-or-package>] [--report [<path>.md]]
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-review.sh" --stored
```

The base defaults to the remote default branch; when the script says git names
none, ask which ref to compare against. Send the same one-sentence progress
update first ("Asking Cognee to review this change against main…"). The server
runs enola's `check` on the repository and stores the verdict; `--stored` prints
the stored one without running a review.

Nothing is a regression until a policy says so: pass `--fail-on` with the
explainers that should fail (`cycles`, `layers`, `constraints`, `dead-code`, …)
and `--target` with `--max-spillover 0` when the user named what they meant to
change. Without them every finding is reported and the status stays clean. A
`--fail-on` finding counts only when enola is certain of it; heuristic findings
(`dead-code` is 0.8) need `--min-confidence 0.8`, and the report says when findings
fell below the floor.

Report the status, the new findings with their files, the edges added and removed
by kind, and what was reached outside the expected scope. When the status is a
regression, lead with it and with each line under "Failed the policy:": a line from
the `constraints`, `layers` or `intent` explainer is a rule the repository declared,
named by its id. Do not call such a change clean or ready. Then relay the "Where to
look" section: at most five symbols with file, line and the reason (how much depends
on each, earlier fix commits, a new finding, removed), and any `Not available:` line
as it is (that part of the section could not be computed or the graph cannot say;
the verdict stands). The dependent counts are read off the stored code graph, up to
3 hops; relay a note that other symbols share a symbol's name (its count may be
incomplete) as written, and a line saying the section needs a newer Cognee server.
A place line may end with the areas its dependents are in (`across 3 area(s): app 7,
(root) 1, tests 1`; an area is a top-level directory of the repository): say which
parts of the codebase a change reaches, not only how many symbols. Relay the "Blind
spots" section when the report has one: it is what the code graph did not see (files
enola did not parse, relations it could not resolve, a changed file with no symbols
because it was not parsed). Treat an empty or short "Where to look" as weaker when
blind spots are listed, and never say a changed file is unaffected when it is named
there. Do not add causes the section does not give.
Relay the "Suggested reviewers" lines when the report ends with them; when it has
none, do not name a reviewer yourself. Lead with the line about
changed rule files when it appears: the change then alters the rules it is graded
by, and those edits need the user's eyes first. When the report says the graph was
reloaded since the review, run it again before relying on it.

### A report with diagrams

When the user wants a picture of the change or of the rules, something to post on a
pull request, or a file to read later, add `--report`. The script prints
`Report: <path>`: a Markdown file with the report and two Mermaid diagrams the server
draws, the change (changed symbols, what depends on them, the test files, the
endpoints) and the declared rules (components and rules, a violated rule in red with
the offending relation). A terminal does not render Mermaid, so give the user the
path instead of pasting the diagram source, and quote a diagram only when asked. The
default place is the plugin's state directory, never the working tree; a path ending
in `.md` after `--report` writes there instead.

The pictures are bounded by the server. Relay what the report says was left out
(`Not drawn: ...`, `+N more in <package>`) and do not describe a bounded picture as
the whole change. Do not redraw, extend or invent a diagram yourself. When the report
has `Diagrams: this Cognee server draws none ...`, say a newer server draws them and
stop there.

The plugin posts nothing. The report ends with the command to post it
(`gh pr comment <n> --body-file <path>`): show it to the user, and run it only when
the user asks you to post the report and names the pull request.

The review needs a local Cognee server with the code analysis API and a
repository indexed by path; the script says so in one line when the server is
older, is Cognee Cloud, or holds only a clone of pushed commits. Relay that line
and stop; do not substitute a review of your own. A stored regression or changed
rule files are also shown once at the next prompt. In coding mode the plugin runs
this review by itself after a commit, a push or `gh pr create`, with the declared
rules as its policy (`--fail-on constraints,layers,intent`;
`COGNEE_AUTO_REVIEW_FAIL_ON` changes it), and shows its "Where to look" lines and
suggested reviewers at the next prompt, with one line on the graph's blind spots and
one naming the report file it wrote (`Report with diagrams ...: <path>`). Tell the
user that path when they ask for the diagrams or the full review. A prompt that opens with
`!! Cognee code review FAILED:` means the change broke a declared rule: tell the
user which one before anything else, then fix the change or, when the user decides
the rule should change, edit the rule file.
