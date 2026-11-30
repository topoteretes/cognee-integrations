---
name: cognee-import-memory
description: >-
  Import the project's hand-written agent memory files (CLAUDE.md, AGENTS.md, MEMORY.md,
  Cursor and Copilot rules) into Cognee as coding lessons stamped onto the code they
  name, and report notes naming code that is gone.
when_to_use: >-
  E.g. "import my CLAUDE.md into Cognee", "sync AGENTS.md to memory", "which of my
  project notes are out of date?", "load our Cursor rules into Cognee memory". Not for
  storing one fact or file (cognee-remember), rules mined from the code (cognee-rules),
  the session itself (cognee-sync), or writing or editing CLAUDE.md, AGENTS.md or MEMORY.md.
---

# Import the project's memory files

A repository already holds memory written by hand. This skill sends those files to
Cognee, which stores each statement (a bullet, a numbered item, a paragraph) as one
coding lesson of the project, anchors it to the code it is about and stamps it with
that code's current version. The lessons then reach sessions the way distilled
lessons do, and a lesson whose code changed is marked.

## Look before sending

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-import-memory.sh" --dry-run
```

The dry run sends nothing. It lists the files that would be sent with their sizes,
where the lessons would go (dataset, project scope, code dataset) and what is left
out and why. Use it when the user asks what would be imported, and before the first
import of a repository you do not know.

Found without naming them: `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `GEMINI.md`,
`.cursorrules` and `.cursor/rules/*.mdc` at the repository root and in subdirectories
(`shop/pricing/AGENTS.md` governs `shop/pricing`); at the root
`.github/copilot-instructions.md`, `MEMORY.md`, `docs/MEMORY.md` and every `*.md`
under `memory/`, `docs/memory/` and `.claude/memory/`. Only files git tracks or leaves
untracked without ignoring them: a `CLAUDE.local.md` in `.gitignore` is not found.
Sensitive paths (the capture deny list) and symlinks out of the repository are never
sent; the report names them under **Not sent**.

## Import

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-import-memory.sh" [--no-llm] [--include-user-memory] [--json] [<file>...]
```

Send one progress sentence first ("Importing this project's memory files into
Cognee…"). The files' text is redacted like everything the plugin sends
(credentials, keys, connection strings, `<private>` spans) and posted in one request
to the Cognee server of this session; in cloud mode that is your Cognee Cloud
instance. The server judges new and changed statements with its model, so the import
can take minutes on a first run and seconds afterwards.

- `<file>...` imports just these files of the repository, whatever their name and
  whether or not git ignores them. Use it when the user names the files.
- `--include-user-memory` adds the user's own Claude Code auto-memory of this project
  (`~/.claude/projects/<project>/memory/*.md`). These are personal notes: pass it only
  when the user asks for their own memory, never on your own.
- `--no-llm` makes no model call on the server: types are read from the wording and
  only explicit, unambiguous anchors are kept. Switching it replaces every lesson of
  the files, so do not flip it between runs without a reason.
- `--json` prints the plan and the server's whole report, every lesson included.

Importing again converges: an unchanged statement writes nothing and costs no model
call, an edited one replaces its lesson, a removed one removes it, and a file deleted
since the last import here is sent empty so its lessons go too. Lessons distilled from
sessions and lessons of files not in the request are never touched.

## Report it so the user can audit it

Relay the report's sections; do not replace them with a summary of your own.

1. **Files**: per file what was found, stored, replaced, relocated, unchanged,
   removed and dropped.
2. **Stored or replaced**: each new lesson with its type, its line in the file, and
   under it every anchor with HOW it was found: `explicit_path` and `explicit_symbol`
   (the text names it), `searched` (the text names no symbol, the server searched
   the code and the model chose), `scope` (the directory the file governs). `stamped`
   means a later change of that symbol will mark the lesson. Point out every
   `AMBIGUOUS` line: the name fits several symbols, and either the model chose one or
   none was chosen. Relocated and unchanged lessons are counted, not listed.
3. **Possibly out of date**: every reference the code graph does not hold, with its
   statement and line. This is the answer to "which of my notes are out of date?":
   the file names code that is not there (renamed, moved, deleted, or never
   committed). Show the whole list. Do not edit the memory file unless the user asks;
   offer to fix the stale lines.
4. **Removed** and **Dropped**: lessons deleted because their statement left the
   file, and blocks that became no lesson, each with the reason.
5. **Totals** and whether the **model step** ran.

Say what the report says and no more:

- `Not stamped: this checkout is not indexed by path` means the lessons were stored
  without anchors, so nothing could be checked for being out of date. Offer to index
  the repository (`cognee-index-repo.sh <path>`, the `cognee-code` skill) and run the
  import again; that replaces the lessons with stamped ones.
- `Code graph refresh: ...` means the working tree could not be re-indexed first:
  anchors come from the graph as last indexed.
- "Not in the code graph" is not "wrong": a reference to a file enola does not parse,
  or to code in another repository, is listed too. Say "the graph does not hold it".

## When it cannot run

The script answers with one line; relay it and stop.

- **Needs a newer Cognee server**: the server has no memory-file route. Nothing was
  stored; do not fall back to storing the files with `cognee-remember`.
- **HTTP 403**: the import has lessons to remove or replace and the key has no delete
  permission on the dataset. Nothing was written.
- **HTTP 404**: the lessons dataset does not exist yet or is not writable, or the code
  dataset is not readable.
- **HTTP 422**: the server refused the request, with its reason (a code dataset
  without a code graph, a repository name the graph does not hold).

## The automatic import

In coding mode the plugin runs this import by itself in the background at session
start when the repository's memory files changed since the last import. It prints
nothing in the session and never includes the user's own auto-memory.
`COGNEE_MEMORY_FILES=off` (or `COGNEE_CAPTURE=false`) turns it off; this skill keeps
working. Its outcome is one `memory_files.*` line in `hook.log`.
