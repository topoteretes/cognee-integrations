---
name: cognee-code
description: >-
  Index a repository (local path or git URL) into Cognee's code graph and answer exact
  structural queries with no LLM calls: callers, dependencies, impact of changing a
  symbol, call paths, endpoints, re-index changes.
when_to_use: >-
  E.g. "index this repo", "what calls or uses X?", "what breaks if I change X?", "how
  does A reach B?", "list all API endpoints", "what did the last re-index change?". Not
  for overviews, hotspots, diagrams or a whole change's impact (cognee-architecture),
  conceptual questions naming no symbol (cognee-search), storing one file
  (cognee-remember), or ordinary edits or debugging.
---

# Cognee Code Graph

Build and query an architectural graph of a codebase (symbols, calls, imports,
endpoints, dependencies) via Cognee's enola-backed pipeline. Requires a Cognee
server >= 1.5.3. Building the graph makes **no LLM or embedding calls** — it is fast,
deterministic, and token-free. In coding memory, indexing a folder also has the server
write first lessons, which sends the repository's `CLAUDE.md`, `AGENTS.md` and README
files to its configured model.


## Visible search progress

Before running a Cognee search, send one short user-visible progress sentence,
for example: "Searching Cognee for the earlier decision…" or "Checking Cognee's
code graph for callers of this function…". Name Cognee in the normal working
text before the tool call; keep this to one update per related search batch.
Afterwards, describe relevant findings, an empty result, or a failed search
accurately. Do not claim Cognee improved the answer merely because a search ran.

## Index a repository

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-index-repo.sh" <repo-path-or-git-url> [--branch <name>] [--dataset <name>] [--index-vectors] [--wait <seconds>]
```

- **Local path** (e.g. `.` or `/path/to/repo`): a local server reads it in
  place. A cloud or other remote server cannot read this disk, so the command
  sends it the checkout's git remote as an `https` URL instead and the server
  clones that (no file is uploaded, no local credential is sent). A checkout
  with no git remote cannot be indexed there, and the server must be able to
  clone the URL without credentials — a private repository fails.
- **Git URL** (`https://github.com/org/repo`): the server shallow-clones it.
  Freshness follows *pushed* commits — local edits are invisible to it.
- `--branch <name>`: index that branch instead of the remote's default, when the
  user names one ("index the `dev` branch"). It applies when the server clones: a
  git URL, or a path on a cloud server. A local server reads a path as it is
  checked out, so there the option is an error: the branch must be checked out, or
  the git URL passed. Only pushed commits count. The checkout's graph then follows
  that branch, also when you index it again without the option; name another branch
  to move it. A server too old for it answers with an error and indexes nothing:
  tell the user, do not fall back to the default branch on your own.
- Default dataset is `codebase-<repo-name>-<digest>`, one per indexed repo —
  narrow datasets keep code searches fast, and the path digest keeps two
  checkouts that share a basename (`~/work/a/service`, `~/work/b/service`) from
  landing in one graph. The name is printed on success; you rarely need it,
  because `--code` searches resolve it from the current checkout.
- `--index-vectors`: also embeds the code facts so semantic/hybrid search can
  see them (needs an embedding provider). Without it, code knowledge is
  reachable ONLY through code search below — conceptual questions about the
  code then rely on ingested docs/READMEs.
- The submit returns quickly (background pipeline). `--wait 60` polls until
  the graph is queryable. Poll manually via
  `GET /api/v1/datasets/status?dataset=<id>&pipeline=code_graph_pipeline`.

Indexing writes enola's snapshot to `<repo>/.enola/` (untracked) — add it to
`.gitignore` or global excludes. The plugin's change detection ignores it.

**Indexing is also the freshness opt-in**: for local-path repos the plugin
records a git fingerprint and automatically re-submits the repo in the
background when a turn changed the working tree, so the graph tracks your
edits. **Not in coding memory, the default in local mode:** nothing refreshes the graph
there, so run the index command again after changes before you rely on its answers.
Re-indexing an unchanged repo is skipped server-side (content hashes),
so re-running the command is always safe.

## Indexing at session start: the user decides

A repository is never indexed on the plugin's own initiative. In coding memory, the
default in local mode, there is no question either: index only when the user asks. When a
session with the recall
opens inside a git repository that holds code and is not indexed yet, the
session-start context tells you to ask the user once, with their first message
(AskUserQuestion), and gives the command for each answer. A run with nobody to
answer (`claude -p`, the Agent SDK, CI) gets no question; without an
AskUserQuestion tool, do not ask and do not mention it. Follow it as written:

| Answer | What you do |
|--------|-------------|
| Index it | Run the index command the context gives (`cognee-index-repo.sh <repo> --server <url> --expect-server <local\|remote> --wait 60`) and report the outcome in one line. `wait_outcome` `errored` means the server built no graph, so nothing is recorded and a later session asks again |
| Not now | Nothing. A later session asks again |
| Never for this repository | Run `cognee-index-repo.sh <repo> --server <url> --expect-server <local\|remote> --decline`. It is not asked again; "index this repo" still works |

Never index without a yes, and do not ask twice in one session. Keep the
`--server` and `--expect-server` the context gives: the yes covers the server
the question named, read the way the question said, and nothing else; the
command stops with an error instead of doing anything else. A graph belongs to the server that built it, so on another server
(another Cognee tenant, another local port) the repository is asked about
again. What the yes means depends on the server, and the question says so:

| Situation | Behavior |
|-----------|----------|
| Local server (default) | The server reads the working tree in place, so the code never leaves the machine |
| Cloud/remote server | The server clones the checkout's git remote (`https` URL): pushed commits on the default branch only (or on the branch `--branch` names), and it must be cloneable without credentials |
| Cloud/remote server, checkout with no git remote | Not offered; nothing the server could clone |
| Already-indexed repo | In coding memory, not refreshed. Otherwise refreshed without asking — after a turn that changed the tree (local), or at the session start after a push (cloud) |
| Not a git repo / no code files | Not offered |

`COGNEE_CODE_AUTOINDEX=always` indexes new repos without asking, whatever
their size; `off` never asks and never indexes. Indexed repos keep refreshing
either way, except in coding memory.

## What the graph reflects (freshness)

The graph tracks different things depending on where the Cognee server runs. Both are
normal, expected behavior — but the results look identical, so know which one applies:

| Server | Graph reflects | Stays current via |
|--------|----------------|-------------------|
| **Local** (default) | The working tree, **uncommitted and untracked changes included** | Automatic re-index after any turn that changed a file; in coding memory, running the index command again |
| **Cloud / remote** | The **last pushed commit** on the default branch, or on the one given with `--branch` — the server clones the repo and cannot read this machine's disk | Pushing; the checkout is re-indexed at the next session start (or run the index command again) |

On a cloud server, local edits are invisible to the graph until they are pushed. Nothing
errors and nothing looks unusual: a question about a symbol you just renamed locally is
answered from the pushed state, confidently. So when the answer matters and the work is
in progress, either push first or say so in the answer. `{"operation": "delta"}` shows
what the last index actually changed and is the fastest way to check what the graph
currently knows.

A cloud server therefore never gets a local path: given one, the index command sends
the checkout's git remote, and fails when there is none.

## Query the code graph

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-search.sh" "<seed>" 10 --code [--code-query '<json>']
```

The repository's code dataset is resolved from the current directory, so
`--dataset` is only needed to query a repo you are not standing in.

Without `--code-query`, the query text is a seed name (exact/suffix/substring
match). With it, pick one exact operation:

| Operation | Answers | Example |
|-----------|---------|---------|
| `query_facts` | filtered listing | `{"operation":"query_facts","kind":"route","limit":50}` — all API endpoints |
| `explore` | neighborhood of one node | `{"operation":"explore","name":"UserService","max_depth":1}` |
| `traverse` | follow edges from seeds | `{"operation":"traverse","start":"main","direction":"forward","max_depth":3}` |
| `find_path` | how A reaches B | `{"operation":"find_path","source":"AuthMiddleware","target":"Database"}` |
| `impact_analysis` | what breaks if X changes | `{"operation":"impact_analysis","targets":["process_payment"]}` |
| `architecture` (>=1.6.3) | module, route, storage and service map | `{"operation":"architecture","diagram":"mermaid"}` |
| `insights` (>=1.6.3) | explainer findings with cited facts | `{"operation":"insights","diagram":"mermaid"}` |
| `delta` | what the last index changed | `{"operation":"delta"}` |

An ambiguous seed returns an error **listing the candidates** — pick one and
retry with its exact id or a `repo` filter. A seed that doesn't resolve
returns empty (not an error): the graph simply has no such symbol.

## When to use which search

- **Structural question naming a symbol/file** ("what calls X", "what breaks
  if I change X", "list all endpoints") → `--code`. Exact, instant, no tokens.
- **Conceptual question naming nothing** ("how does auth work here?") →
  regular `cognee-search.sh` (hybrid/graph). Remember: graph-only code is
  invisible there unless indexed with `--index-vectors` or docs were ingested.
- **Chain them**: hybrid discovers the name ("the payment flow" →
  `PaymentProcessor`), then `--code` gives the exact structure around it.
- **Verify freshness**: after edits, `{"operation":"delta"}` shows what the
  last re-index added/updated/removed. Use it when facts look stale.

Treat results as a map, not ground truth — verify important claims against
the actual files before editing.

## Credit the code graph

A `--code` query may end with a line that starts with `Crediting Cognee:`. Follow it
when a message of yours relies on what the query returned. When the query prints no
such line (`COGNEE_CREDIT_LINE=off`), add no credit.

## Per-file ingestion (no repo index)

To store a single code file in normal memory under its real filename (routes
down the zero-LLM code path server-side, no cross-file edges):

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-remember.sh" --file src/payments.py --node-set project_docs
```

Prefer the repo index above when you care about callers/imports across files.

## Automatic recall

Once a repo is indexed from its checkout, the per-prompt memory recall adds a
code lane automatically when your prompt mentions an identifier-shaped token
(`process_payment`, `UserService`, `billing/api.py`) — the facts appear in the
injected context as `=== Code graph facts ===`. No action needed.
