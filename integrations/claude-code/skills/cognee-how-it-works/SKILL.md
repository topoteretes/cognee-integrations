---
name: cognee-how-it-works
description: >-
  Explain what the Cognee plugin captures, recalls, stores and sends, where its data and
  logs live, and how to inspect or turn off each behavior; check its local or cloud
  connection and settings.
when_to_use: >-
  E.g. "how does Cognee work?", "what does this plugin send to the cloud?", "does it
  capture secrets?", "how do I turn off capture?", "is Cognee connected?", "why was auto
  memory disabled?", "why is memory added to my prompts?". Not for performance or why
  one memory was injected (cognee-report), deleting memory (cognee-forget), or editing
  settings.json, hooks or the status line.
---

# Explain the installed plugin

Read `${CLAUDE_PLUGIN_ROOT}/README.md`, especially “What this plugin runs, stores
and sends”, “Automatic capture controls”, “Telemetry”, and “Logs and state”. Those shipped
instructions describe this installed version. Run
`"${CLAUDE_PLUGIN_ROOT}/scripts/cognee-doctor.sh" --json` when the user asks about
their connection or settings. Do not expose keys or raw private memory in an answer.

Explain the paths relevant to the question:

- Prompts, answers, and selected tool traces are captured by hooks, with credential
  redaction and sensitive-file exclusions. `COGNEE_CAPTURE=false` opts out.
- Text inside `<private>…</private>` is replaced with `[private]` before it is
  logged, stored, sent as a query or uploaded. This covers explicit remember
  (`/cognee-remember`, `/cognee-handoff`) too, and no setting turns it off. Claude
  still sees the span in the live turn; a `--file` upload is sent unchanged.
- Cloud calls go to the configured server URL using the Cognee API key option (keys are plugin options, never read from the shell or `~/.cognee/.env`); local mode uses a local
  server. Cloud credit status comes from the Cognee platform API.
- Usage telemetry goes to Cognee's telemetry endpoint, not to
  `COGNEE_BASE_URL`: an event when a session starts, resumes, is cleared or
  compacted, and when it ends, with the plugin version, the app, the operating
  system and Python version, local or cloud mode, feature switches, usage counts,
  a random id of the user's Cognee plugins, a token for the session, and the
  cognee SDK's machine id when the SDK has created one (which links the events to
  the SDK's own telemetry); never prompts, answers, paths, names or memory text.
  The session that shows the one-time notice sends nothing.
  `TELEMETRY_DISABLED=1` (shell or `~/.cognee/.env`) turns it off. Events wait in
  `~/.cognee-plugin/claude-code/telemetry/queue.jsonl` until a background process
  posts them.
- Recall injects selected memory into Claude's context. The injection budget drops
  whole entries and the session ledger avoids repeating cloud memory until context
  is cleared or compacted.
- Local logs and markers live in `~/.cognee-plugin/claude-code/`. Each recall appends a
  body-free receipt (hashes, references, decisions; no prompt or memory text) to
  `sessions/<host id>/recall-receipts.jsonl`, removed with the session folder after a
  week idle. Server memory stays until explicitly deleted. `cognee-report` measures observed outcomes.
- Cloud setup manages native auto-memory only when there is no explicit user choice;
  `COGNEE_DISABLE_AUTO_MEMORY=false` restores the plugin-owned setting.

Distinguish an accepted capture, a landed graph improve, and recalled context.
Consult the installed README for background retries/cache behavior before claiming
it is available. Explain limitations directly when telemetry cannot establish an
outcome.
