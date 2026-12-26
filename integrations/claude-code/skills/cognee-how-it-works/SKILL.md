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
- Cloud calls go to `COGNEE_BASE_URL` using `COGNEE_API_KEY`; local mode uses a local
  server. Cloud credit status comes from the Cognee platform API.
- Usage telemetry goes to Cognee's telemetry endpoint, `https://test.prometh.ai`, not to
  `COGNEE_BASE_URL`: an event when a session starts, resumes, is cleared or
  compacted, and when it ends, with the plugin version, the app, the operating
  system and Python version, local or cloud mode, whether coding memory is on, usage counts,
  a random id of the user's Cognee plugins, a token for the session, and the
  cognee SDK's machine id when the SDK has created one (which links the events to
  the SDK's own telemetry); never prompts, answers, paths, names or memory text.
  The plugin sends nothing for the session that shows the one-time notice.
  In local mode the cognee server also sends the cognee SDK's own events to that
  address, from its first start; see "Telemetry" in the README for what they carry.
  `TELEMETRY_DISABLED=1` (shell or `~/.cognee/.env`) turns both off; a local server that is
  already running keeps sending until it restarts. Events wait in
  `~/.cognee-plugin/claude-code/telemetry/queue.jsonl` until a background process
  posts them.
- Recall injects selected memory into Claude's context. The injection budget drops
  whole entries and the session ledger avoids repeating cloud memory until context
  is cleared or compacted.
- A key that a Cognee Cloud workspace refuses (401 with `ApiKey error="api_key_rejected"`)
  is recorded under `~/.cognee-plugin/rejected-api-keys/`, one file per address and key,
  named by a hash; the key itself is not stored. Nothing is sent with that key for 24
  hours, or until the configured key changes; then it is tried once more, and another
  refusal pauses it for another day. Buffered writes are kept; captures queued during the
  pause wait up to 30 days, and those of a key the user replaced are dropped after 7 days.
  The user is told once per host. Deleting the file lets the plugin try the key at once.
- Local logs and markers live in `~/.cognee-plugin/claude-code/`. Each recall appends a
  body-free receipt (hashes, references, decisions; no prompt or memory text) to
  `sessions/<host id>/recall-receipts.jsonl`, removed with the session folder after a
  week idle. Server memory stays until explicitly deleted. `cognee-report` measures observed outcomes.
- Claude's native auto-memory is left alone unless the user asked: in cloud mode the
  button "only Cognee" under the status row, the plugin option "Turn off Claude's auto memory" or `COGNEE_DISABLE_AUTO_MEMORY=true` sets
  `autoMemoryEnabled: false` in `~/.claude/settings.json`. Turning the option off gives the
  setting back at the next session start. After removing the plugin, `/memory` (or deleting
  that line from the settings file) turns auto memory back on.
- The read gate (refusing a repeated read, answering a search from the code index) is off
  unless `COGNEE_CODING_READS=true`.
- The Stop hook reads the session transcript: the turn's messages to count credit lines
  (`COGNEE_CREDIT_LINE=off` stops that). In coding memory, on by default in local mode, the
  Stop and SessionEnd hooks and the background run that learns from a turn also read the
  transcripts of the session and its subagents, and send the Cognee server the prompts, final
  answers and tool calls not sent yet (`COGNEE_CODING_MEMORY=false` stops that reading; the
  hooks then send them as they happen; `COGNEE_CAPTURE=false` stops the sending, but prompts still
  go to the server as search queries). With the edit checks or the review on, the hooks that follow
  a subagent can read its transcript too, and `cognee-report` reads transcripts when asked for a
  report.

Distinguish an accepted capture, a landed graph improve, and recalled context.
Consult the installed README for background retries/cache behavior before claiming
it is available. Explain limitations directly when telemetry cannot establish an
outcome.
