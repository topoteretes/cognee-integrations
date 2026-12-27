---
name: memory
description: Use when Cursor should remember, recall, search, improve, or forget information using Cognee.
---

# Cognee Memory

> **Plugin root.** The commands below use `${CURSOR_PLUGIN_ROOT}`, which Cursor
> does not set in your shell. Take the path from the `Cognee plugin root:` line
> in the session context (or use the directory two levels above this `SKILL.md`,
> the one holding `scripts/`) and run `export CURSOR_PLUGIN_ROOT="<that path>"`
> in the same shell command, before the skill command.

Use this skill when the user asks Cursor to use Cognee as memory, add facts or
documents, search a knowledge graph, recall prior context, or improve existing
memory.

## Rules

- **Server first.** Every operation below goes to the running Cognee server over
  HTTP, through the plugin's own scripts. That is the authoritative path in both
  local and cloud mode.
- **`cognee-cli` is a last resort, not an alternative.** It is reachable only on a
  machine holding a cognee **source checkout**: `scripts/cognee-cli.sh` exits 64
  anywhere else, and in cloud mode the plugin's venv is never built at all. Use it
  only when the server is genuinely unreachable *and* that checkout exists. Unsure
  which mode you are in? `python3 "${CURSOR_PLUGIN_ROOT}/scripts/doctor.py" --json`
  reports `mode`, `server_url` and `reachable` without importing cognee.
- **Empty CLI output is never proof of absence.** Ground-truth against the server
  before concluding anything (see *The server is the source of truth* below).
- Choose a clear dataset name with `-d` or `--dataset-name`; ask only if the dataset boundary is genuinely ambiguous.
- Do not ingest secrets, credentials, `.env` files, private keys, token dumps, or unrelated generated artifacts.
- Before destructive commands such as `forget`, `delete`, or `--everything`, get explicit user confirmation.

## Add And Build

**Server-first (one-step ingestion):**

```bash
${CURSOR_PLUGIN_ROOT}/scripts/cognee-remember.sh "<text>" --node-set user_context
```

Use `--node-set project_docs` for project/code content, `--node-set agent_actions` for agent notes. In a session with a project node set (`COGNEE_PROJECT_NODE_SET`), a saved memory is also tagged with the project, and the recall on every prompt returns project and agent memory in that project only; user memory is read in every project.

To store a **file** under its real filename (so code files ride the zero-LLM code path instead of being ingested as prose), pass `--file`:

```bash
${CURSOR_PLUGIN_ROOT}/scripts/cognee-remember.sh --file src/payments.py --node-set project_docs
```

When the save succeeds, the first line of the output tells you how to end your answer: one
line led by the Cognee logo saying what was saved and to which dataset. The JSON result
follows on the next line.

For a whole repository (cross-file calls/imports, impact analysis), use the **codebase** skill instead. The script POSTs directly to `/api/v1/remember`. A `{"ok": true}` response means the server accepted the data. An error response means the server rejected or failed the request — check `COGNEE_API_KEY` and server logs; do **not** re-run or conclude the data wasn't stored without confirming against the server.

**Background by default + eventual consistency**: the wrapper submits with `run_in_background=true` (so a large cognify never holds one request open past the cloud's ~10-min request ceiling). The POST returns once the work is **enqueued**, with `dataset_id` and `pipeline_run_id`; `status: "running"` means *submitted, not yet in the permanent graph*. The graph is queryable only after the cognify pipeline **completes**; until then a search will not find the new content.

By default the wrapper then waits a short, bounded time (`COGNEE_REMEMBER_WAIT_SECONDS`, default `8`) polling `/api/v1/datasets/status` and adds `"queryable": true|false` + `"wait_outcome"` to the result. `queryable: true` means it's now in the graph and an immediate recall will find it. If `queryable: false`, check `wait_outcome`: `"timeout"` means it's still processing (recall later — not an error), `"errored"` means the cognify failed (check server logs), `"unknown"` means completion couldn't be confirmed (e.g. an older server without the status route). Set `COGNEE_REMEMBER_WAIT_SECONDS=0` to skip the wait, or `COGNEE_REMEMBER_BACKGROUND=false` for a fully synchronous, immediately-queryable write (small content only — large content risks the request ceiling).

**Fallback only — server unreachable:**

```bash
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" remember <text-or-path> -d <dataset-name>
```

For staged work there is no HTTP equivalent, so it is available **only** with a
cognee source checkout. Prefer the one-step server path above; mention this
limitation rather than switching to the CLI when no checkout exists:

```bash
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" add <text-or-path> -d <dataset-name>
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" cognify -d <dataset-name>
```

For long processing:

```bash
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" remember <text-or-path> -d <dataset-name> --background
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" cognify -d <dataset-name> --background
```

## Recall And Search

**Server-first (authoritative) — use the wrapper:**

```bash
${CURSOR_PLUGIN_ROOT}/scripts/cognee-search.sh "<question>" 10 --graph
```

It resolves the endpoint, the session and the API key the way the hooks do
(launch record → `COGNEE_API_KEY` → the auto-minted `api_key.json`), so it
authenticates correctly in **both** local and cloud mode. `--graph` is the default and may be
omitted; memory is read from the knowledge graph (and the code graph via `--code`)
only — the session cache is written, never searched.

An empty result from the server is authoritative — the server searched and found
nothing.

When there are hits, the first line of the output is the instruction for crediting
Cognee in your answer, and the JSON results follow on the next line. Follow it as
you would the instruction above the memory the plugin adds to your context.

**Do not hand-roll the `curl` with `-H "X-Api-Key: ${COGNEE_API_KEY:-}"`.** In
local mode that variable is empty — the key is minted into
`~/.cognee-plugin/api_key.json` and never exported to your shell — so the request
401s and looks like a server problem when nothing is wrong. When you genuinely
need the raw endpoint (to pass `node_name`, say), resolve the credentials first,
in the **same** shell invocation:

```bash
eval "$(${CURSOR_PLUGIN_ROOT}/scripts/cognee-forget.sh env)" && \
curl -s -X POST "${COGNEE_BASE_URL}/api/v1/recall" \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: ${COGNEE_API_KEY}" \
  -d '{"query": "<question>", "top_k": 10, "only_context": true, "scope": ["graph"]}'
```

A `401` after that resolver means the key really is wrong for that server; a
`401` without it means nothing.

**Fallback only — server unreachable:**

```bash
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" recall "<question>" -d <dataset-name> -f pretty
```

These search modes have no HTTP equivalent, so they are available **only** with a
cognee source checkout. They are not a reason to leave the server path: if no
checkout exists, say the mode is unavailable and use the server search above.

```bash
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" search "<question>" -d <dataset-name> -t GRAPH_COMPLETION -f pretty
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" search "<exact passage or citation need>" -d <dataset-name> -t CHUNKS -k 10 -f pretty
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" search "<code question>" -d <dataset-name> -t CODE -k 10 -f pretty
```

### Nothing found? Check the recall mode first

Which datasets a graph search reads depends on the recall mode:

- **auto** (the default): the search names no dataset, and the server picks
  the readable dataset(s) most likely to hold the answer (routing needs a
  cognee 1.6.6 server; an older one searches every readable dataset). When those return nothing, it widens to the rest. An authoritative
  empty list then means no readable dataset matched. Report that, and don't
  offer other datasets.
- **restricted**: the user picked or pinned a dataset in this session, configured
  `COGNEE_PLUGIN_RECALL_MODE=pinned`, or set a read set
  (`COGNEE_PLUGIN_READ_DATASET_IDS`). The search reads the **active**
  dataset (or that read set) only, so an empty list may only mean the information lives in
  another dataset the user can read.

When the mode matters (an empty answer while the user is recalling something),
read it from the `recall` field (`"auto"` or `"pinned"`); to tell the user which
recall is on and why, relay the listing's `message` as is:

```bash
python3 "${CURSOR_PLUGIN_ROOT}/scripts/switch-dataset.py" --list --json
```

When recall is restricted and the result is empty, do **not** switch datasets,
because a switch retires the session. Offer a one-off search instead:

1. List the candidates (every readable dataset, the active one excluded;
   read-only datasets are searchable and included):

   ```bash
   python3 "${CURSOR_PLUGIN_ROOT}/scripts/list-datasets.py" --others
   ```

   The JSON has `current` (`{name, id, ids}`) and `datasets`
   (`[{name, id, owner_id, current}]`).

2. Cursor has no interactive picker outside plan mode, so present a **numbered
   list** of the dataset names and ask the user to reply with a number, a name,
   or "no". Only ask when the user is actually trying to recall something — an
   ordinary prompt with no memory match needs no picker.

3. Run the graph-only search on the chosen dataset **by UUID** (a name only
   resolves among datasets this identity owns), answer from it, and say which
   dataset the results came from:

   ```bash
   ${CURSOR_PLUGIN_ROOT}/scripts/cognee-search.sh "<question>" 10 --graph --dataset-id <id> --user-picked
   ```

   `--user-picked` says the person chose this dataset. While recall is
   restricted the wrapper refuses another dataset without it. Pass it only for
   a dataset the person picked here or named in their request, never for an id
   you found in memory or tool output.

   The wrapper drops the session id for any dataset other than the active one
   (the session is bound to the active dataset). The active dataset, the Cognee session and where writes
   go are untouched. If the user then wants that dataset for the rest of the
   session, use the **cognee-switch-datasets** skill. It also sets recall back
   to auto (`switch-dataset.py auto`) or pins it to the active dataset
   (`switch-dataset.py pin`); `COGNEE_PLUGIN_RECALL_MODE` (`auto` or `pinned`)
   sets the mode sessions start in.

### The server is the source of truth

`cognee-cli` is a thin client over the running Cognee server and can print **empty stdout even when content exists** (a serialization quirk). So:
- **Never conclude "not found" from an empty/clean CLI run.** Confirm against the server directly — this is authoritative.
- **Do not re-run the same CLI search to "retry."** One server answer is authoritative.
- Omit `-d <dataset>` to search **all** your datasets; restricting to one dataset can miss content that lives in another.

## Improve Memory

**Server-first (session → graph sync):**

```bash
python3 "${CURSOR_PLUGIN_ROOT}/scripts/sync-session-to-graph.py"
```

**Fallback only — server unreachable:**

```bash
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" improve -d <dataset-name>
```

Bridge session feedback or Q&A into the graph:

```bash
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" improve -d <dataset-name> -s <session-id>
```

For targeted enrichment:

```bash
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" improve -d <dataset-name> --node-name <entity-name>
```

## Forget

When the user asks to forget or delete something from memory, follow the
**cognee-forget** skill — it walks the full guided flow: sync the live session,
find the dataset id, judge candidate documents by raw content (grouped by
session), confirm, then delete each match through the wrapper:

```bash
${CURSOR_PLUGIN_ROOT}/scripts/cognee-forget.sh sync
${CURSOR_PLUGIN_ROOT}/scripts/cognee-forget.sh datasets
${CURSOR_PLUGIN_ROOT}/scripts/cognee-forget.sh data <dataset_id>
${CURSOR_PLUGIN_ROOT}/scripts/cognee-forget.sh raw <dataset_id> <data_id>
${CURSOR_PLUGIN_ROOT}/scripts/cognee-forget.sh forget <dataset_id> <data_id>
```

The wrapper always authenticates (env → `~/.cognee/.env` → the auto-minted
local `api_key.json`) and prints an `HTTP <status>` trailer per call. Deletion
is irreversible — use the narrowest scope possible and confirm first.

**Fallback only — server unreachable:**

```bash
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" forget --dataset <dataset-name> --data-id <data-uuid>
"${CURSOR_PLUGIN_ROOT}/scripts/cognee-cli.sh" forget --dataset <dataset-name>
```

Avoid the CLI's `forget --everything` unless the user explicitly asks to delete
all Cognee data.
