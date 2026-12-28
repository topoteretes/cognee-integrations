// Cognee memory: the in-process layer of the plugin.
//
// The settings hooks in hooks.json run the memory pipeline (recall, capture,
// learning from the session, sync) exactly as before. This module adds what
// only an in-process module can:
//
//   * the status row, above the prompt on every surface: it runs the plugin's
//     own status-line renderer in `--json` mode and lays the result out, so
//     the band shows the row the settings-file status line shows (the badge
//     included). In a
//     terminal the module marks its session (`band/<session>.json`) and the
//     renderer then prints nothing for it, so the row is never drawn twice;
//     with the `band` option off the settings status line is back below;
//   * live activity: it reads the per-session marker the hooks write
//     (`~/.cognee-plugin/claude-code/phase/<session>.json`) and shows it on
//     the row and after the spinner (the answer's own credit line is the
//     agent's, from the instruction `_credit.py` adds to what Cognee gives it);
//   * the dataset name on the row is a picker: choosing another writable
//     dataset, or typing the name of a new one, switches the session there
//     without a model turn (`/cognee-dataset <name>` does the same from the
//     prompt);
//   * a `see fix` button beside a red ✕ on the row: a dialog pane that says what
//     is wrong in plain words and how to fix it, runs the plugin's doctor, and
//     for a key or URL problem takes the value and writes it to ~/.cognee/.env;
//   * a first-run tour: three dim hint lines under the row, each about the
//     thing above it, shown once per machine (the plugin's store remembers)
//     and again on `/cognee-tour`;
//   * a question under the row in cloud mode, while Claude's auto memory is on
//     beside Cognee: keep both, or only Cognee. It stays until a button is
//     pressed, and nothing changes without that press;
//   * two tools the model calls directly, `mcp__cognee-memory__search` and
//     `mcp__cognee-memory__remember`, served by the plugin's own Python
//     scripts: no skill file to read, no Bash row, structured arguments.
//
// Everything the module runs is one of the plugin's own Python scripts, named
// in full at its call site and started directly under a Python interpreter
// (never a shell), as a local process; the only network traffic is theirs,
// on the person's or the model's
// explicit action, plus the listing of the writable datasets for the picker
// (once the SessionStart hook has run; a few more tries while a server is
// still starting). Nothing here runs on a fixed timer while the session is
// idle: the marker is read on the events the hooks fire, and polled once a
// second only while an operation is running (a server boot the hook handed
// off included) or for a short window after one was started.
//
// Only native events are hooked (prompt.submit, tool.call, turn.complete,
// session.compact, session.start, session.end), never the classic.* mirrors
// of the settings hooks: the built-in guard bypasses a user-installed mod's
// classic.* hooks for Team and Enterprise sign-ins and wherever managed
// settings exist, so nothing here would run for those users.
import type { Register, RenderElement } from 'claude-code'

type Activity = { kind: 'active' | 'result'; phase: string; text: string; age: number; ok: boolean; count?: number }

type Snapshot = {
  enabled: boolean
  state: string
  reason: string
  dataset: string
  // 'auto' | 'pinned', from local state; absent from an older renderer.
  recall?: string
  mode: string
  // Whether the checkout has a code index ('code index on', 'not indexed', …);
  // '' outside a repository, absent from an older renderer.
  code_index?: string
  // Which reviewer is working and which has returned, while a review of the
  // whole change runs ('review: behaviour working, cross-system returned');
  // '' otherwise, absent from an older renderer.
  review?: string
  credits: string
  credits_exhausted?: boolean
  billing_url?: string
  update: string
  // Whether to ask which memory to use (_auto_memory.should_ask); absent from
  // an older renderer.
  ask_memory?: boolean
  text: string
}

// The brand lavender (#BC9BFF), a deeper violet on a light theme so it keeps
// its contrast on white.
const PURPLE_DARK = '#bc9bff'
const PURPLE_LIGHT = '#7c4dff'

type PhaseResult = { count?: unknown; at?: unknown; ok?: unknown; buffered?: unknown }
type PhaseMarker = {
  active?: { phase?: unknown; detail?: unknown; updated_at?: unknown } | null
  results?: Record<string, PhaseResult>
}

const FRAMES = ['⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏']
const FRAME_MS = 120
const POLL_MS = 1000
// How long after a hook fired the marker keeps being polled for the async
// work (saving, learning from the session) that hook started.
const POLL_WINDOW_MS = 30_000
// After a session start the connection marker lands when the SessionStart
// hook finishes, which can be well after the module's first snapshot. While
// the row still says "unknown", the snapshot is retaken every few seconds for
// this long, then left to the next prompt. A server the hook handed to its
// bootstrap worker keeps the `setting_up` phase alive for as long as it boots
// (minutes on a cold start); the poll follows that phase past the warm-up,
// retaking the snapshot every half minute, and stops when the phase ends.
const WARMUP_MS = 120_000
// How long after a /clear or /resume the band watches for the new session id.
const ADOPT_MS = 30_000
const WARMUP_RETRY_TICKS = 5
const BOOT_RETRY_TICKS = 30
// While a reviewer of the whole change runs (SDK-2028), the row says which
// reviewer is working and which has returned: the snapshot is retaken this often.
const REVIEW_RETRY_TICKS = 3
// Mirrors the renderer: an active phase older than this is a hook that died.
const STALE_MS = 90_000
const DIM_AFTER_MS = 60_000
// A result older than this is no longer news: it leaves the row.
const HIDE_AFTER_MS = 300_000
const RENDERER_TIMEOUT_MS = 5000
const RENDERER_RETRY_MS = 60_000
// Phases whose settings hook runs async, so the terminal spinner shows no
// statusMessage for them; the mod adds its own suffix there. The sync hooks
// (recall, anchor, session start) already announce themselves in a terminal.
const ASYNC_PHASES = ['saving', 'consolidating', 'indexing', 'syncing']

const ACTIVE_LABELS = {
  connecting: 'connecting…',
  setting_up: 'setting up memory',
  recalling: 'recalling…',
  saving: 'saving…',
  consolidating: 'learning from this session…',
  indexing: 'indexing repository…',
  anchoring: 'preserving context…',
  syncing: 'saving session…',
  // The module's own work, never written to the marker.
  searching: 'searching memory…',
  remembering: 'remembering…',
  switching: 'switching dataset…',
} as const
type Phase = keyof typeof ACTIVE_LABELS
// What the module runs itself shows after a terminal spinner too: the tool row
// there says only which tool runs.
const OWN_PHASES = ['searching', 'remembering', 'switching']
// How a call to each of the plugin's tools is labelled in the transcript.
const TOOL_ROW_LABELS: Record<string, string> = {
  'mcp__cognee-memory__search': 'Cognee search',
  'mcp__cognee-memory__remember': 'Cognee remember',
}

const SEARCH_TIMEOUT_MS = 60_000
// Above the wrapper's own worst case (a 120 s POST, an 8 s wait for the
// cognify to become queryable, the interpreter's start), so the module never
// cuts off a write that is still in flight and then calls it not stored.
const REMEMBER_TIMEOUT_MS = 150_000
// What the remember tool takes in one call. Each call runs a cognify on the
// tenant's key (an LLM pass per chunk plus embeddings), and a typed tool
// whose description invites a whole file lowers the bar for a large one.
// Past these the call is refused with a pointer to the cognee-remember
// skill, which has no cap.
const REMEMBER_MAX_CHARS = 16_000
const REMEMBER_MAX_FILE_BYTES = 64_000
// And per session: each call is a paid cognify, and nothing else bounds how
// many the model makes. Past either the call is refused with a pointer to the
// skill, which has no allowance, so a person who wants more is never stopped.
const REMEMBER_SESSION_CALLS = 5
const REMEMBER_SESSION_BYTES = 64_000
let rememberCalls = 0
let rememberBytes = 0
// The listing makes several HTTP calls of up to 15 s each; its budget sits
// above their sum, so a slow server is a late list, not a wiped one.
const LIST_TIMEOUT_MS = 45_000
// A listing that fails is tried again: it runs before the SessionStart hook
// has written the launch record it needs, or against a server that is up but
// not answering. The wait grows with each attempt (5 s, 10 s, ...), and after
// the last the name stays plain text until the next prompt, /cognee-dataset
// or a switch starts the attempts over. A boot the hook handed to its worker
// is not an attempt: the listing waits for the `setting_up` phase to end.
const LIST_RETRY_MS = 5_000
const LIST_MAX_ATTEMPTS = 5
// A switch only starts the sync of the session it leaves (it never waits for
// it), so what remains is a few HTTP calls of up to 15 s each.
const SWITCH_TIMEOUT_MS = 120_000
const NODE_SETS: Record<string, string> = {
  user: 'user_context',
  project: 'project_docs',
  agent: 'agent_actions',
}

// ── module state (reset on a reload, which is fine: it is all redrawn) ──────
let sessionId = ''
// The id a /clear or /resume ended, and the watch for the id that follows it:
// the engine sends no session.start for the new conversation, so the band
// adopts it on its own instead of drawing an unbound row until the next prompt.
let endedSessionId = ''
let adopting = false
let adoptWatch: { cancel: () => void } | null = null
// Until when the row reads "connecting…" after a /clear or /resume while the
// new conversation is not bound yet (the adopt watch's own window).
let adoptUntil = 0
let phasePath = ''
let bandPath = ''
let rendererPython: string | null = null
// Set by runPython: true only when every interpreter name came back "not found".
let pythonMissing = false
let missingWindowsPython = false
let rendererFailures = 0
// When the renderer last failed for the third time: the cutoff below expires
// after RENDERER_RETRY_MS, so a slow start does not freeze the row for good.
let rendererFailedAt = 0
let snapshotInFlight = false
let snapshot: Snapshot | null = null
let active: Activity | null = null
let result: Activity | null = null
// When the shown activity was set, and whether the marker itself says one is
// running: a 'saving' the Stop hook announced but nothing ever reported (a
// cloud capture the worker could not deliver, no marker at all) expires
// after the marker's own stale window instead of spinning for the session.
let activeSince = 0
let markerActive = false
let frame = 0
// Whether a terminal has drawn the band, the only surface whose spinner
// frames are worth a redraw (see startSpin).
let terminalBand = false
let spin: { cancel: () => void } | null = null
let poll: { cancel: () => void } | null = null
let pollUntil = 0
let pollTicks = 0
// Reviewer subagents running now (Agent calls of a cognee-review-* agent).
let reviewersRunning = 0
let warmupUntil = 0
// The mark: cognee's waveform icon, drawn only where it can be drawn as
// itself, the official SVG on the desktop row, read from the plugin's assets
// at session start. Text gets no stand-in: no glyph in a terminal, nothing
// after the spinner or in toasts (a character never looks like the mark).
// The terminal's credit line draws the display logotype instead (LOGOTYPE).
let markOn = true
// The credit lines a turn draws: no more than MAX_CREDITS (``_credit.MAX_LINES``).
// A message first drawn after a prompt takes the next place of that prompt's turn;
// one first drawn before this module saw any prompt (a resumed chat, the redraw
// after a reload) is drawn as it is, so old answers keep their mark. Each message
// keeps its decision, by id, so a redraw or a scroll never moves it.
const MAX_CREDITS = 4
const CREDIT_DECISIONS_KEPT = 500
let creditTurnStarted = false
let creditsThisTurn = 0
const creditDecisions = new Map<string, boolean>()
let waveSvg = ''
let purple = PURPLE_DARK
let bandOn = true
let spinnerOn = true
let toolsOn = true

// The dataset picker on the band.
type DatasetRow = { name: string; id: string; current: boolean }
let switchTargets: DatasetRow[] = []
let switching = false
// Where a running switch is going: the row reads "<current> → <target>" until
// it lands, instead of a picker already showing the pick.
let switchingTo = ''
// The picker's last entry: picking it turns the picker into a text field for
// a dataset that does not exist yet (the switch script creates it). Spaces
// make the value one no dataset can be named, so it never collides.
const NEW_DATASET = '+ new dataset…'
// The picker's first entry: recall from the best-matching dataset (dataset
// routing, a cognee 1.6.6 server) instead of only the one saves go to. Spaces keep it
// apart from any dataset name, like NEW_DATASET.
const AUTO_RECALL = 'auto (best-matching dataset)'
// The placeholder entry while the datasets are being listed; a pick of it
// does nothing. Spaces keep it apart from any dataset name.
const LOADING_DATASETS = 'loading datasets…'
// Recall mode in effect from the last listing: 'auto' (routed) or 'pinned' to
// the active dataset; '' until listed. Anything but 'auto' reads as restricted.
let recallMode: '' | 'auto' | 'pinned' = ''
// What the same listing says about recall, in switch-dataset.py's own words
// (its `message`); '' until listed or when an older script sent none.
let recallMessage = ''
let namingDataset = false

// The first-run tour: one hint line under the row per step, about what is
// right above it. Shown once per machine (the store key survives sessions);
// bump TOUR_VERSION to show a rewritten tour once more. -1 is "not showing".
const TOUR_VERSION = 1
const TOUR_STEPS = [
  'The dataset name ↑ is a picker: pick another, or "+ new dataset…" to create one',
  '↑ ● means memory is connected · local/cloud is where it lives · the row ends with what memory is doing',
  'Claude uses what Cognee recalls on every prompt · type /cognee to see its commands · /cognee-tour replays this tutorial',
]
let tourOn = true
let tourStep = -1
let tourChecked = false

// The question which memory to use (snapshot.ask_memory). Hidden as soon as a
// button is pressed, and shown again only when the answer could not be kept.
const MEMORY_QUESTION = "Claude's own memory and Cognee are both on. Keep both, or use only Cognee?"
let memoryOptionOn = false
let memoryAnswered = false

// The fix dialog: what the row's reason means and what to do about it. Each
// guide is plain words first, then steps; `field` names the env-file variable
// the pane takes a value for, when one value is the fix.
const FIX_PANE = 'cognee-fix'
const WINDOWS_PYTHON_URL = 'https://www.python.org/downloads/release/python-31411/#files'
const WINDOWS_PYTHON_REASON = 'cognee_needs_python_3_14_11'
const DOCTOR_TIMEOUT_MS = 30_000
type FixGuide = { title: string; what: string; steps: string[]; after?: string; field?: { name: string; placeholder: string } }
const FIX_GUIDES: Record<string, FixGuide> = {
  incorrect_cognee_api_key: {
    title: 'The memory server rejected the plugin\'s API key',
    what: 'The key this plugin sends to the Cognee server (`COGNEE_API_KEY`) is missing, wrong or expired, so nothing can be recalled or saved.',
    steps: [
      '**Cloud:** paste the API key from your Cognee Cloud account below, or put `COGNEE_API_KEY=ck_…` in `~/.cognee/.env`. A key exported in your shell wins over the file.',
      '**Local:** delete `~/.cognee-plugin/api_key.json` and start a new session; the plugin mints a fresh key from the local server.',
      'With a plugin identity (`COGNEE_PLUGIN_IDENTITY`), **run doctor** below: it says whether the cached identity credential was the one rejected.',
      'A new prompt tries the new key; a new session applies it everywhere.',
    ],
    field: { name: 'COGNEE_API_KEY', placeholder: 'ck_… (saved to ~/.cognee/.env)' },
  },
  incorrect_llm_api_key: {
    title: 'The local server cannot reach its LLM',
    what: 'The Cognee server on this machine builds memory with an LLM, and the key it uses (`LLM_API_KEY`) is missing or the provider rejected it. The server itself is fine.',
    steps: [
      'Paste a working provider key below, or put `LLM_API_KEY=…` (and `LLM_PROVIDER` if not OpenAI) in `~/.cognee/.env`.',
      'Or use your Claude subscription instead: remove `LLM_API_KEY` from `~/.cognee/.env` and keep the `claude` CLI on PATH; the next session routes the server\'s LLM calls through it.',
      'Start a new session: the server reads its key at start.',
    ],
    field: { name: 'LLM_API_KEY', placeholder: 'sk-… (saved to ~/.cognee/.env)' },
  },
  missing_cognee_base_url: {
    title: 'Cloud mode is forced, but no server URL is configured',
    what: '`COGNEE_BACKEND=cloud` is exported in this shell, and no `COGNEE_BASE_URL` is set anywhere, so there is no server to talk to.',
    steps: [
      'Paste your Cognee Cloud URL below (it is saved as `COGNEE_BASE_URL` in `~/.cognee/.env`), and make sure `COGNEE_API_KEY` is set too.',
      'Or go local for this terminal: `unset COGNEE_BACKEND`, then start a new session.',
    ],
    field: { name: 'COGNEE_BASE_URL', placeholder: 'https://your-instance.cognee.ai' },
  },
  [WINDOWS_PYTHON_REASON]: {
    title: 'Set up Python for Cognee',
    what: "Older Python versions on Windows can leave Cognee's local server running but unreachable. Local memory needs Python 3.14.11 or a newer 3.14 release (3.15 is not supported yet). Your saved memory is kept.",
    steps: [
      'Under **Files**, select **Windows installer (64-bit)** for most PCs.',
      'Open the downloaded file. Check **Add python.exe to PATH** and click **Install Now**. If you see **Upgrade Now**, click it instead.',
      'Restart your computer.',
    ],
    after: 'Already manage Python another way (winget, the Microsoft Store, pyenv-win, uv)? Any of them works, as long as `python`, `python3`, `python3.14` or `py -3.14` in a new terminal starts Python 3.14.11 or a newer 3.14 release.\n\nThe first start after this takes a few minutes while Cognee sets itself up.',
  },
  cognee_needs_python_3_10: {
    title: 'Local mode needs a Python the server can run on',
    what: 'The hooks run on any Python 3.9+, but the Cognee server itself needs Python 3.10 to 3.14, and none was found on this machine. The plugin never downloads one.',
    steps: [
      'Install one: `brew install python@3.12`, `uv python install 3.12`, pyenv, or python.org.',
      'Start a new session: the plugin builds its runtime under `~/.cognee-plugin/venv` and starts the server.',
      'Or use Cognee Cloud instead, which needs no local Python: set `COGNEE_BASE_URL` and `COGNEE_API_KEY` in `~/.cognee/.env`.',
    ],
  },
  unreachable: {
    title: 'The memory server cannot be reached',
    what: 'Connections are refused or the host does not resolve. In local mode the server process is not running (it may have died); in cloud mode the URL is wrong or the network is in the way.',
    steps: [
      '**Local:** start a new session; the plugin starts the server again. If it keeps failing, `~/.cognee-plugin/claude-code/hook.log` says why.',
      '**Cloud:** check `COGNEE_BASE_URL` in `~/.cognee/.env` (or your shell), then your network or VPN.',
      '**Run doctor** below: it shows the URL in use, the mode and the health check.',
      'The dot turns green again on the next successful recall.',
    ],
  },
  server_error: {
    title: 'The memory server is answering with errors',
    what: 'The server is up but replied with a server error (HTTP 5xx) to the last requests. Memory is not read or written until it recovers.',
    steps: [
      '**Run doctor** below for the health check and the server version.',
      '**Local:** start a new session to restart the server; `~/.cognee-plugin/claude-code/hook.log` holds the error.',
      '**Cloud:** retry in a moment; if it persists, the error belongs to the Cognee team.',
    ],
  },
  not_responding: {
    title: 'The memory server is not answering in time',
    what: 'The server accepts connections but several recalls in a row timed out. It is usually busy (a large memory build) rather than down.',
    steps: [
      'Wait a little and send another prompt; a single answer in time clears the mark.',
      'On a slow or loaded server, raise the per-prompt budget: `COGNEE_READY_PROBE_TIMEOUT=6` in `~/.cognee/.env`.',
      '**Run doctor** below to see whether the health check answers at all.',
    ],
  },
}
const FIX_FALLBACK: FixGuide = {
  title: 'Memory reported a problem',
  what: 'The row shows a reason the plugin recorded; the doctor report below has the details.',
  steps: ['**Run doctor** below.', 'A new session re-checks everything.'],
}
let fixReason = ''
let fixOpen = false
let doctorOutput = ''
let doctorRunning = false
let fixNote: { text: string; isError: boolean } | null = null
// One successful listing per session, refreshed after a switch or by
// /cognee-dataset; a failed one is retried a few times (LIST_MAX_ATTEMPTS).
let datasetsListed = false
let datasetsListing = false
let datasetsInFlight: Promise<void> | null = null
let datasetsAttempts = 0
let datasetsRetryAt = 0
// A listing put off because the worker was still booting the server.
let datasetsWaitingForBoot = false

function resetDatasets(): void {
  switchTargets = []
  datasetsListed = false
  datasetsAttempts = 0
  datasetsRetryAt = 0
  datasetsWaitingForBoot = false
}

// ── pure helpers ────────────────────────────────────────────────────────────
// A line the module shows, in the voice scripts/_messages.py gives the hooks:
// "Cognee · <part> · <part> (<reason>)", empty parts left out, each part on one line.
function cogneeLine(parts: string[], reason = ''): string {
  const clean = (text: string) => text.split(/\s+/u).filter(Boolean).join(' ')
  const text = ['Cognee', ...parts.map(clean).filter(Boolean)].join(' · ')
  const why = clean(reason)
  return why ? `${text} (${why})` : text
}

function plural(n: number, word: string): string {
  if (n === 1) return `${n} ${word}`
  return `${n} ${word.endsWith('y') ? word.slice(0, -1) + 'ies' : word + 's'}`
}

function toNumber(value: unknown): number | null {
  const n = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(n) ? n : null
}

function activeLabel(phase: string, detail: string): string {
  const label = (ACTIVE_LABELS as Record<string, string>)[phase] ?? ''
  if (!label) return ''
  if (phase === 'setting_up') return detail ? `${label} · ${detail}…` : `${label}…`
  return label
}

// At rest: a number only for recall (what helped this turn), a ticked verb
// for everything that keeps work. Mirrors the renderer's _result_label.
function resultLabel(kind: string, entry: PhaseResult): string {
  const ok = entry.ok !== false
  const count = toNumber(entry.count)
  switch (kind) {
    case 'recalled':
      if (!ok) return 'recall failed'
      if (!count) return 'nothing relevant'
      return `${plural(count, 'memory')} used`
    case 'saved':
      if (ok || count) return '✓ memory saved'
      // Nothing landed this turn: spooled for replay, or dropped for good.
      return entry.buffered === true ? 'save queued' : 'save failed'
    case 'ready':
      return ok ? 'memory ready' : 'memory unavailable'
    case 'consolidated':
      return ok ? '✓ learned' : 'learning failed'
    case 'indexed':
      return ok ? '✓ repository indexed' : 'indexing failed'
    case 'anchored':
      return ok ? '✓ context kept' : 'context not kept'
    case 'synced':
      return ok ? '✓ session saved' : 'session sync failed'
    default:
      return ''
  }
}

// The same choice the renderer makes: an active phase wins, else the most
// recent finished result; a stale active phase is ignored.
function pickActivity(marker: PhaseMarker, nowMs: number): Activity | null {
  const current = marker.active
  if (current && typeof current === 'object' && typeof current.phase === 'string') {
    const updated = toNumber(current.updated_at)
    const ageMs = updated === null ? STALE_MS : nowMs - updated * 1000
    if (ageMs < STALE_MS) {
      const text = activeLabel(current.phase, typeof current.detail === 'string' ? current.detail : '')
      if (text) return { kind: 'active', phase: current.phase, text, age: ageMs / 1000, ok: true }
    }
  }
  const results = marker.results
  if (!results || typeof results !== 'object') return null
  let latestKind = ''
  let latest: PhaseResult = {}
  let latestAt = -1
  for (const [kind, entry] of Object.entries(results)) {
    if (!entry || typeof entry !== 'object') continue
    const at = toNumber(entry.at)
    if (at !== null && at > latestAt) {
      latestKind = kind
      latest = entry
      latestAt = at
    }
  }
  const text = latestKind ? resultLabel(latestKind, latest) : ''
  if (!text) return null
  const count = toNumber(latest.count)
  return {
    kind: 'result',
    phase: latestKind,
    text,
    age: Math.max(0, (nowMs - latestAt * 1000) / 1000),
    ok: latest.ok !== false,
    ...(count === null ? {} : { count }),
  }
}

function activity(phase: Phase): Activity {
  return { kind: 'active', phase, text: ACTIVE_LABELS[phase], age: 0, ok: true }
}

// Whether a tree draws anything: text that is not blank, or a control. The
// engine's own band is often an empty element, which still takes a row in a
// terminal when stacked under ours, so an empty one is left out.
// The credit block, as `_credit.py`'s instruction has the model write it: a
// fence whose language is "cognee", holding the note ("what Cognee told it,
// what that changed"). A terminal is asked about a fence while the reply still
// streams (the `CodeBlock` hook), so the note is drawn as soon as it is written.
const CREDIT_FENCE = /^[ \t]{0,3}```[ \t]*cognee[ \t]*\n([\s\S]*?)\n[ \t]{0,3}```[ \t]*$/gimu

// The credit line at the end of an answer, as the instruction had the model
// write it before the block: "> Cognee · what Cognee told it, what that
// changed". Older answers say "> Cognee memory: …" or cite tags,
// "> 🧠 Cognee memory [m4, m5]: …"; the tags and the brain are taken off those too.
// Returns the text without it, the tags ('' when untagged) and the note; null
// when the text does not end with one (or have one before its closing question).
// With "Cognee ·" the ">" is required: every plugin line starts with those words.
const CREDIT_LINE = /^(?:(?:>\s*)?(?:🧠\s*)?Cognee memory(?: \[([^\]]+)\])?:|>\s*Cognee\s*·)\s*(.*)$/u
// Paragraphs a closing question may take after the credit line: the question,
// and the options it offers.
const CLOSING_PARAGRAPHS = 2

// The display logotype from cognee.ai/brand-resources (logotype-lavender.svg),
// which is built from squares on a grid, in braille: one square is one dot (a
// cell holds 2 x 4, so a dot is about square). The letters keep the SVG's
// widths (c, o, g 3 squares, n 4, e 2); the gap between letters is one dot,
// the smallest there is (the SVG's is 0.59 of a square).
const LOGOTYPE = ['⡏⠁⡏⡇⡏⡁⡧⣸⢸⠅⡯', '⠉⠁⠉⠁⠉⠁⠁⠈⠈⠁⠉']
function splitCredit(text: string): { body: string; tags: string; note: string } | null {
  const lines = text.replace(/\s+$/u, '').split('\n')
  // The message's last credit line. Only the question the message ends with may
  // follow it ("Shall I go on? I would ..."): a "?", no code, at most
  // CLOSING_PARAGRAPHS paragraphs (as `credit_note` in `_credit.py` reads it).
  // The question stays the message's last words.
  let at = lines.length - 1
  let m: RegExpExecArray | null = null
  for (; at >= 0 && !m; at -= 1) m = CREDIT_LINE.exec((lines[at] ?? '').trim())
  if (!m) return null
  at += 1
  const question = lines.slice(at + 1).join('\n').trim()
  const closing = question.includes('?') && !question.includes('```')
    && question.split(/\n\s*\n/u).length <= CLOSING_PARAGRAPHS
  if (question && !closing) return null
  const note = noteOf(m[2] ?? '')
  const before = lines.slice(0, at).join('\n').replace(/\s+$/u, '')
  const body = question ? `${before}\n\n${question}` : before
  return { body, tags: (m[1] ?? '').trim(), note }
}

// Whether the credit line of message ``id`` is drawn: decided the first time it is
// asked (see MAX_CREDITS) and kept.
function isCreditDrawn(id: string): boolean {
  const known = creditDecisions.get(id)
  if (known !== undefined) return known
  let drawn = true
  if (creditTurnStarted) {
    drawn = creditsThisTurn < MAX_CREDITS
    if (drawn) creditsThisTurn += 1
  }
  creditDecisions.set(id, drawn)
  if (creditDecisions.size > CREDIT_DECISIONS_KEPT) {
    const oldest = creditDecisions.keys().next().value
    if (oldest !== undefined) creditDecisions.delete(oldest)
  }
  return drawn
}

// A note as drawn: one paragraph. It continues the label's sentence ("...[m4]:
// the July notes"); drawn without the label it opens one, so its first letter
// is capitalised.
function noteOf(text: string): string {
  return text.split(/\s+/u).filter(Boolean).join(' ').replace(/^\p{Ll}/u, c => c.toUpperCase())
}

type CreditPart = { kind: 'text'; text: string } | { kind: 'credit'; note: string }

// The text around its credit blocks, in order; null when it has none.
function splitCreditFences(text: string): CreditPart[] | null {
  const parts: CreditPart[] = []
  let from = 0
  for (const m of text.matchAll(CREDIT_FENCE)) {
    const note = noteOf(m[1] ?? '')
    if (!note) continue
    const before = text.slice(from, m.index).trim()
    if (before) parts.push({ kind: 'text', text: before })
    parts.push({ kind: 'credit', note })
    from = (m.index ?? 0) + m[0].length
  }
  if (!parts.length) return null
  const rest = text.slice(from).trim()
  if (rest) parts.push({ kind: 'text', text: rest })
  return parts
}

// The credit row, set off from the reply the way a quote is: a rule down its
// left edge (a one-cell box with a background; a row's items stretch to its
// height), the mark (the wave on the desktop, the display logotype in a
// terminal, which draws no Svg) and the note, so it reads as the plugin's
// note, not the answer. Null on a desktop with no wave to draw.
function creditRow(els: any, surface: string, note: string, marginTop: number): RenderElement | null {
  const { Box, Text } = els
  let mark: RenderElement
  if (surface === 'desktop') {
    if (!waveSvg || !els.Svg) return null
    mark = els.Svg({ source: waveSvg, alt: 'cognee', width: 30, height: 30 })
  } else {
    mark = Box({
      flexDirection: 'column',
      flexShrink: 0,
      // Centred on the note when it runs longer than the mark; the rule on
      // the left still spans the whole row.
      alignSelf: 'center',
      // Braille dots are thin: bold and the darker purple on every theme
      // (the lavender washes out on a light background).
      children: LOGOTYPE.map(row => Text({ color: PURPLE_LIGHT, bold: true, children: [row] })),
    })
  }
  return Box({
    flexDirection: 'row',
    marginTop,
    children: [
      Box({ width: 1, flexShrink: 0, backgroundColor: 'gray' }),
      Text({ children: ['  '] }),
      mark,
      Text({ children: [surface === 'desktop' ? ' ' : '  '] }),
      // The mark says whose memory it is; the tags are bookkeeping the Stop
      // hook reads from the stored line, not something to show. One text, so
      // the note wraps as one paragraph beside the mark; lighter than the
      // reply, as a quote reads.
      Text({ dimColor: true, children: [note] }),
    ],
  })
}

// Whether the row should use the light-background purple: the env override
// first, then Claude Code's theme row ("light", "light-daltonized", ...).
async function lightTheme($: any): Promise<boolean> {
  const forced = ((await $.env.get('COGNEE_STATUSLINE_THEME')) ?? '').toLowerCase()
  if (forced === 'light') return true
  if (forced === 'dark') return false
  try {
    const rows = (await $.config.list()) as { key?: string; value?: unknown }[]
    const theme = String(rows.find(r => r.key === 'theme')?.value ?? '').toLowerCase()
    return theme.startsWith('light')
  } catch {
    return false
  }
}

function drawsSomething(tree: unknown): boolean {
  if (tree === null || tree === undefined || tree === false) return false
  if (typeof tree === 'string') return tree.trim().length > 0
  if (typeof tree === 'number') return true
  if (Array.isArray(tree)) return tree.some(drawsSomething)
  if (typeof tree !== 'object') return false
  const el = tree as { type?: unknown; props?: { children?: unknown } }
  if (el.type !== 'Box' && el.type !== 'Text') return true
  return drawsSomething(el.props?.children)
}

function asText(value: unknown): string {
  if (typeof value === 'string') return value
  if (value === null || value === undefined) return ''
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

// One recall entry (the wrapper's /api/v1/recall item) as text.
function hitText(entry: Record<string, unknown>): string {
  const source = asText(entry.source)
  if (source === 'trace') {
    const parts = [`${asText(entry.origin_function) || '?'} — ${asText(entry.status)}`]
    if (entry.session_feedback) parts.push(`feedback: ${asText(entry.session_feedback)}`)
    if (entry.method_return_value) parts.push(`output: ${asText(entry.method_return_value).slice(0, 600)}`)
    return parts.join('\n')
  }
  const text = asText(entry.text) || asText(entry.content)
  if (text) return text
  const lines: string[] = []
  if (entry.question) lines.push(`Q: ${asText(entry.question)}`)
  if (entry.answer) lines.push(`A: ${asText(entry.answer)}`)
  return lines.join('\n')
}

// What a search wrapper printed, as the model and the pane read it.
function formatSearch(stdout: string, exitCode: number): { text: string; count: number; isError: boolean } {
  const raw = stdout.trim()
  if (!raw || raw === 'UNREACHABLE' || (exitCode !== 0 && !raw.startsWith('[') && !raw.startsWith('{'))) {
    return { text: cogneeLine(['the server is unreachable, so the search did not run'], 'retry once memory is ready'), count: 0, isError: true }
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return { text: raw, count: raw ? 1 : 0, isError: exitCode !== 0 }
  }
  if (Array.isArray(parsed)) {
    const entries = parsed.filter(x => x && typeof x === 'object') as Record<string, unknown>[]
    // An empty list is said by the caller's line alone: "found 0 results in <where>".
    if (entries.length === 0) return { text: '', count: 0, isError: false }
    const blocks = entries.map((entry, i) => {
      // Where the hit came from: its lane, and its dataset when the server names one.
      const source = asText(entry.source) || 'memory'
      const dataset = asText(entry.dataset_name)
      return `### ${i + 1}. ${source}${dataset ? ` · dataset ${dataset}` : ''}\n${hitText(entry).trim()}`
    })
    return { text: blocks.join('\n\n'), count: entries.length, isError: false }
  }
  if (parsed && typeof parsed === 'object' && 'error' in parsed) {
    return { text: cogneeLine(['the search failed'], asText((parsed as { error: unknown }).error)), count: 0, isError: true }
  }
  return { text: raw, count: 1, isError: false }
}

// What the remember wrapper printed, as one line for the model.
function formatRemember(stdout: string, exitCode: number, dataset: string): { text: string; isError: boolean } {
  const raw = stdout.trim()
  if (!raw || raw === 'UNREACHABLE') {
    return { text: cogneeLine(['the server is unreachable, so nothing was stored'], 'retry once memory is ready'), isError: true }
  }
  let parsed: Record<string, unknown> = {}
  try {
    const value = JSON.parse(raw)
    if (value && typeof value === 'object') parsed = value as Record<string, unknown>
  } catch {
    return { text: raw, isError: exitCode !== 0 }
  }
  if (parsed.error) return { text: cogneeLine(['remember failed'], asText(parsed.error)), isError: true }
  if (parsed.ok === false) return { text: cogneeLine(['the server rejected the write'], raw), isError: true }
  // The wrapper names the dataset it wrote to; the band's snapshot can lag a
  // switch, so it only stands in when the wrapper did not say.
  const where = asText(parsed.dataset) || dataset || 'the active dataset'
  if (parsed.queryable === true) return { text: cogneeLine([`stored in ${where}`], 'it is in the graph, so recall will find it'), isError: false }
  const outcome = asText(parsed.wait_outcome)
  if (outcome === 'errored') return { text: cogneeLine([`stored in ${where}, but building the graph from it failed`], 'check the server log'), isError: true }
  return { text: cogneeLine([`stored in ${where}`], 'the graph is still being built from it, so recall finds it in a moment'), isError: false }
}

// "auto" names the recall mode in switch-dataset.py, so no dataset can be named so.
function isReservedName(name: string): boolean {
  return name.trim().toLowerCase() === 'auto'
}

function recallModeOf(value: unknown): '' | 'auto' | 'pinned' {
  const mode = value && typeof value === 'object' ? (value as { recall?: unknown }).recall : undefined
  return mode === 'auto' || mode === 'pinned' ? mode : ''
}

function datasetRows(value: unknown): DatasetRow[] {
  if (!value || typeof value !== 'object') return []
  const rows = (value as { datasets?: unknown }).datasets
  if (!Array.isArray(rows)) return []
  return rows
    .filter(row => row && typeof row === 'object' && typeof (row as { name?: unknown }).name === 'string')
    .map(row => {
      const r = row as { name: string; id?: unknown; current?: unknown }
      return { name: r.name, id: asText(r.id), current: r.current === true }
    })
}

// ── helpers that reach the engine ───────────────────────────────────────────
// The plugin's state folder, ~/.cognee-plugin/claude-code: the module reads
// phase/<session>.json there and writes band/<session>.json (see markBand).
async function stateDir($: any): Promise<string> {
  const home = (await $.env.get('HOME')) || (await $.env.get('USERPROFILE')) || ''
  return `${home}/.cognee-plugin/claude-code`
}

async function bindSession($: any): Promise<void> {
  sessionId = await $.session.id()
  const dir = await stateDir($)
  phasePath = `${dir}/phase/${sessionId}.json`
  bandPath = `${dir}/band/${sessionId}.json`
  await markBand($)
}

// Tell the settings-file status line that this session's row is drawn above
// the prompt: the renderer prints nothing for a session with this marker, so
// the row is not shown twice. Written only while the band is on.
async function markBand($: any): Promise<void> {
  if (!bandOn || !bandPath) return
  try {
    await $.fs.write(bandPath, JSON.stringify({ session_id: sessionId, at: (await $.clock.now()) / 1000, plugin: 'cognee-memory' }))
  } catch {
    // the status line then stays; nothing else depends on the marker
  }
}

// After a /clear or /resume: bind the conversation that replaced the ended
// one as soon as the engine reports its id, and set it up the way a session
// start does (the snapshot, the warm-up poll, the dataset listing).
async function adoptSession($: any): Promise<void> {
  if (adopting || sessionId) return
  adopting = true
  try {
    const id = await $.session.id()
    if (!id || id === endedSessionId || sessionId) return
    stopAdoptWatch()
    await bindSession($)
    // The warm-up starts before the first snapshot: its redraw must already
    // read as connecting, not drop to the dim ○ for a frame.
    warmupUntil = (await $.clock.now()) + WARMUP_MS
    await readPhase($)
    await refreshSnapshot($)
    await startPoll($, WARMUP_MS)
    if (bandOn) void loadDatasets($)
    redraw($)
  } catch {
    // the next prompt binds it
  } finally {
    adopting = false
  }
}

function stopAdoptWatch(): void {
  if (adoptWatch) {
    adoptWatch.cancel()
    adoptWatch = null
  }
}

function redraw($: any): void {
  $.ui.invalidate('ui.render')
}

// Nothing confirmed yet about the connection while the session is still
// coming up: the row shows the spinner and "connecting…" instead of a bare
// dim ○, which reads as nothing happening. Bounded by the warm-up (and, before
// the first snapshot, by the renderer still being tried), so a server that
// never answers settles on the ○ instead of spinning for the session. After a
// /clear or /resume the row is connecting too while the new conversation is
// being bound (at most ADOPT_MS, the adopt watch's window): the snapshot was
// dropped with the ended session and the new one's warm-up has not started.
function awaitingConnection(now: number): boolean {
  if (active || missingWindowsPython) return false
  if (snapshot?.state === 'ok' || snapshot?.state === 'fail') return false
  if (now < warmupUntil) return true
  if (!sessionId && now < adoptUntil) return true
  return snapshot === null && !!sessionId && rendererFailures < 3
}

function startSpin($: any): void {
  if (spin) return
  spin = $.clock.every(FRAME_MS, async () => {
    frame = (frame + 1) % FRAMES.length
    // The connection wait has no hook to end it: the frame stops itself.
    if (!active && !awaitingConnection(await $.clock.now()) && spin) {
      spin.cancel()
      spin = null
    }
    // Only a terminal band animates. The desktop draws a still mark: a redraw
    // eight times a second would re-send its dataset picker, which closes it
    // and snaps it back to the active dataset while it is being used.
    if (terminalBand) $.ui.invalidate('ui.render')
  })
}

function setActive($: any, next: Activity): void {
  active = next
  startSpin($)
  redraw($)
}

function clearActive($: any): void {
  active = null
  if (spin) {
    spin.cancel()
    spin = null
  }
  redraw($)
}

function resultKey(r: Activity | null): string {
  if (!r) return ''
  const ms = r.age * 1000
  return JSON.stringify([r.kind, r.phase, r.text, r.ok, r.count ?? null, ms >= DIM_AFTER_MS, ms >= HIDE_AFTER_MS])
}

async function readPhase($: any): Promise<void> {
  if (!phasePath) return
  markerActive = false
  let marker: PhaseMarker
  try {
    marker = JSON.parse(await $.fs.read(phasePath)) as PhaseMarker
  } catch {
    return
  }
  const now = await $.clock.now()
  const shown = pickActivity(marker, now)
  // The module's own work (a switch, a search, a remember) keeps the row until
  // it ends and clears it itself; a hook finishing meanwhile must not tick
  // "memory saved" over a switch that is still running.
  const own = !!active && (OWN_PHASES as readonly string[]).includes(active.phase)
  if (shown?.kind === 'active') {
    markerActive = true
    if (own) return
    if (!active || active.phase !== shown.phase) {
      setActive($, shown)
      activeSince = now
    }
    return
  }
  // The poll reads the marker every second; a redraw re-sends the dataset
  // picker, which on the desktop closes it and snaps it back to the active
  // dataset. Redraw only when what the row shows changes: the result, and its
  // age only where it crosses the dim and hide thresholds.
  const before = resultKey(result)
  result = shown
  if (active && !own) clearActive($)
  else if (resultKey(shown) !== before) redraw($)
}

// Poll the marker once a second while something runs, and for a short window
// after a hook fired (its async work lands within seconds). Stops by itself.
async function startPoll($: any, windowMs: number): Promise<void> {
  const now = await $.clock.now()
  pollUntil = Math.max(pollUntil, now + windowMs)
  if (poll) return
  poll = $.clock.every(POLL_MS, async () => {
    await readPhase($)
    const at = await $.clock.now()
    pollTicks += 1
    if (active?.phase === 'saving' && !markerActive && at - activeSince > STALE_MS) clearActive($)
    // Warming up: the connection is unconfirmed until the SessionStart hook
    // writes its marker; retake the snapshot every few ticks until it is. A
    // boot the hook handed off keeps `setting_up` alive past the warm-up: the
    // poll runs for as long as the phase does (the `active` check below), and
    // the snapshot is retaken less often meanwhile.
    const settled = snapshot?.state === 'ok' || snapshot?.state === 'fail'
    if (!settled && (at < warmupUntil || active?.phase === 'setting_up')) {
      const every = at < warmupUntil ? WARMUP_RETRY_TICKS : BOOT_RETRY_TICKS
      if (pollTicks % every === 0) await refreshSnapshot($)
    }
    if (reviewersRunning > 0 && pollTicks % REVIEW_RETRY_TICKS === 0) await refreshSnapshot($)
    // The picker's listing failed (the launch record was not written yet, the
    // server was still booting): try again once its wait is over, or as soon
    // as the boot it was waiting for ends (the poll may stop on this tick).
    const bootEnded = datasetsWaitingForBoot && active?.phase !== 'setting_up'
    if (!datasetsListed && !datasetsListing && datasetsAttempts < LIST_MAX_ATTEMPTS && (at >= datasetsRetryAt || bootEnded)) {
      void loadDatasets($)
    }
    if (!active && reviewersRunning === 0 && at > pollUntil && poll) {
      poll.cancel()
      poll = null
      await refreshSnapshot($)
    }
  })
}

type Ran = { exitCode: number; stdout: string; stderr: string }

// One of the plugin's Python scripts, under whichever interpreter answers
// first (python3 on macOS and Linux, python or py on Windows; the same order
// the settings hooks use). Null when none could start it.
// 'timeout' when the script ran and was killed at its time: the next
// interpreter is NOT tried then, since the script did run (a switch killed
// mid-sync must not be started over; an append must not land twice). Only a
// spawn that failed (no such interpreter) moves on to the next candidate.
async function runPython($: any, args: string[], init: { stdin?: string; timeoutMs: number }): Promise<Ran | 'timeout' | null> {
  // The interpreter that answered last goes first; the others stay as the
  // fallback for when it can no longer be spawned (a venv gone, a PATH change).
  const defaults = ['python3', 'python', 'py']
  const candidates = rendererPython ? [rendererPython, ...defaults.filter(c => c !== rendererPython)] : defaults
  pythonMissing = false
  for (const python of candidates) {
    try {
      const ran = (await $.process.run([python, ...args], init)) as Ran
      // The Windows Store alias can shadow a working python.exe. Only retry the read-only renderer.
      const storeAlias = ran.exitCode === 9009 || (ran.exitCode === 49 && /Python was not found/i.test(ran.stderr))
      if (storeAlias && args[0]?.endsWith('/cognee_statusline_render.py')) continue
      rendererPython = python
      return ran
    } catch (err) {
      const why = String(err)
      if (/time|outlast|kill/i.test(why)) return 'timeout'
      if (!/ENOENT|not found|no such|spawn|cannot (find|run|start)/i.test(why)) return null
      // the next candidate
    }
  }
  pythonMissing = true
  return null
}

// A search, trimmed the way the prompt hook trims what it injects: a graph
// item on cognee >= 1.6.0 carries the whole prompt the server's LLM would
// have read, and only its retrieved context is worth showing. The trim is the
// plugin's own Python (recall-trim.py); when it cannot run, the raw answer is
// shown rather than nothing.
async function runSearch($: any, query: string, args: string[]): Promise<Ran | null> {
  const ran = await runPython($, [`${$.plugin.root}/scripts/cognee_search.py`, query, ...args], { timeoutMs: SEARCH_TIMEOUT_MS })
  if (ran === 'timeout') return null
  if (!ran || ran.exitCode !== 0 || !ran.stdout.trimStart().startsWith('[')) return ran
  const trimmedRun = await runPython($, [`${$.plugin.root}/scripts/recall-trim.py`, '--query', query], {
    stdin: ran.stdout,
    timeoutMs: RENDERER_TIMEOUT_MS,
  })
  const trimmed = trimmedRun === 'timeout' ? null : trimmedRun
  if (!trimmed || trimmed.exitCode !== 0 || !trimmed.stdout.trim()) return ran
  return { ...ran, stdout: trimmed.stdout }
}

// One run of the plugin's own renderer in --json mode: the dataset, mode,
// connection state, credits and update nudge, as the terminal bar shows them.
// Local process, no network. Runs only on events, never on a timer.
async function refreshSnapshot($: any, sessionStart = false): Promise<void> {
  if (!sessionId || snapshotInFlight) return
  if (rendererFailures >= 3) {
    if ((await $.clock.now()) - rendererFailedAt < RENDERER_RETRY_MS) return
    rendererFailures = 0
  }
  snapshotInFlight = true
  try {
    const script = `${$.plugin.root}/scripts/cognee_statusline_render.py`
    const stdin = JSON.stringify({ session_id: sessionId })
    const ran = await runPython($, [script, '--json'], { stdin, timeoutMs: RENDERER_TIMEOUT_MS })
    // Even if the launcher (py) works, hooks.json needs python or python3.
    // Any other failure to start Python is not a missing Python: the row keeps
    // its last state and the next refresh tries again.
    const noHookPython = (ran === null && pythonMissing) || rendererPython === 'py'
    missingWindowsPython = noHookPython && !!(await $.env.get('USERPROFILE'))
    if (sessionStart && noHookPython) {
      $.ui.toast(missingWindowsPython
        ? `Cognee needs Python. ${bandOn ? 'Select “see fix” for installation steps.' : WINDOWS_PYTHON_URL}`
        : 'Cognee could not start Python. Install Python 3.9 or newer and restart Claude Code.')
    }
    if (ran && ran !== 'timeout' && ran.exitCode === 0 && ran.stdout.trim()) {
      try {
        const before = snapshot?.dataset ?? ''
        const previousReason = snapshot?.reason
        const previous = snapshot === null ? null : JSON.stringify(snapshot)
        snapshot = JSON.parse(ran.stdout) as Snapshot
        rendererFailures = 0
        // A detached install can fail after SessionStart has already returned.
        if (!sessionStart && snapshot?.reason === WINDOWS_PYTHON_REASON && previousReason !== snapshot.reason) {
          $.ui.toast(`Cognee local memory needs Python 3.14.11. ${bandOn ? 'Select “see fix” for installation steps.' : WINDOWS_PYTHON_URL}`)
        }
        // The session moved to another dataset without the picker (the
        // cognee-switch-datasets skill runs the switch script from a shell):
        // the listing still marks the old one current and may lack the new
        // one. A picker switch relists on its own when it ends.
        const after = snapshot?.dataset ?? ''
        if (before && after && before !== after && !switching) void relistDatasets($)
        // The warm-up retakes the snapshot every few seconds: an unchanged one
        // must not redraw (and so reset) an open picker.
        if (JSON.stringify(snapshot) !== previous) redraw($)
        return
      } catch {
        // fall through
      }
    }
    rendererFailures += 1
    if (rendererFailures >= 3) rendererFailedAt = await $.clock.now()
  } finally {
    snapshotInFlight = false
  }
}

// ── the fix dialog ──────────────────────────────────────────────────────────
function fixGuide(reason: string): FixGuide {
  return FIX_GUIDES[reason] ?? FIX_FALLBACK
}

async function openFix($: any, reason: string): Promise<void> {
  fixReason = reason
  fixOpen = true
  fixNote = null
  doctorOutput = ''
  const opened = await $.ui.open({ id: FIX_PANE, title: 'Fix memory', focus: true, closeOnEscape: true, holdToasts: true, rows: 18 })
  if (!opened.isPlaced) $.ui.toast(cogneeLine(['could not open the fix pane'], opened.reason))
}

async function runDoctor($: any): Promise<void> {
  if (doctorRunning) return
  doctorRunning = true
  redraw($)
  try {
    const ran = await runPython($, [`${$.plugin.root}/scripts/doctor.py`], { timeoutMs: DOCTOR_TIMEOUT_MS })
    if (ran === 'timeout') doctorOutput = `the doctor gave no answer within ${DOCTOR_TIMEOUT_MS / 1000} s`
    else doctorOutput = ran ? (ran.stdout.trim() || ran.stderr.trim() || '(no output)') : 'could not run the doctor: no Python interpreter found'
  } finally {
    doctorRunning = false
    redraw($)
  }
}

// Append one variable to ~/.cognee/.env (the last value of a key wins there,
// so appending is also how a value is changed). Written by the module, so the
// secret never goes through a shell history.
async function saveEnvValue($: any, name: string, value: string): Promise<void> {
  const trimmed = value.trim()
  if (!trimmed) return
  if (/[\r\n]/.test(trimmed)) {
    fixNote = { text: 'one line only', isError: true }
    redraw($)
    return
  }
  // The plugin's own env-file module does the write: it resolves the file the
  // hooks read (COGNEE_ENV_FILE, else ~/.cognee/.env) and creates it 0600,
  // which the fs API cannot. The value travels on stdin, never on argv.
  const ran = await runPython($, [`${$.plugin.root}/scripts/_env_file.py`, '--append', name], { stdin: trimmed, timeoutMs: RENDERER_TIMEOUT_MS })
  if (ran === 'timeout') {
    fixNote = { text: `saving ${name} took too long; check the env file before trying again`, isError: true }
    redraw($)
    return
  }
  const written = ran && ran.exitCode === 0 ? ran.stdout.trim() : ''
  if (written) fixNote = { text: `${name} saved to ${written}; a new session applies it`, isError: false }
  else fixNote = { text: `could not save ${name}${ran?.stderr.trim() ? `: ${ran.stderr.trim()}` : ''}`, isError: true }
  redraw($)
}

// ── the tour ────────────────────────────────────────────────────────────────
// Once, at the first draw of the band (the person is looking at the row by
// then; at session start the Desktop app has no surface yet).
async function startTourIfFirstRun($: any): Promise<void> {
  if (tourChecked) return
  tourChecked = true
  if (!tourOn) return
  try {
    const seen = (await $.store.get('tour')) as { version?: unknown } | undefined
    if (seen && toNumber(seen.version) === TOUR_VERSION) return
  } catch {
    return
  }
  tourStep = 0
  redraw($)
}

async function endTour($: any, finished: boolean): Promise<void> {
  tourStep = -1
  redraw($)
  try {
    await $.store.set('tour', { version: TOUR_VERSION, at: (await $.clock.now()) / 1000, finished })
  } catch {
    // shown again next session, which is the worst case
  }
  if (finished) $.ui.toast(cogneeLine(['that is the tour'], '/cognee-tour replays it'))
}

// ── which memory to use ─────────────────────────────────────────────────────
async function answerMemoryQuestion($: any, choice: 'cognee' | 'both'): Promise<void> {
  if (memoryAnswered) return
  memoryAnswered = true
  redraw($)
  const ran = await runPython($, [`${$.plugin.root}/scripts/_auto_memory.py`, '--choose', choice], { timeoutMs: RENDERER_TIMEOUT_MS })
  if (ran && ran !== 'timeout' && ran.exitCode === 0) {
    $.ui.toast(cogneeLine([ran.stdout.trim()]))
    return
  }
  memoryAnswered = false
  const why = ran && ran !== 'timeout' ? ran.stderr.trim().split('\n').pop() : ''
  $.ui.toast('✕ ' + cogneeLine(['could not save your choice of memory'], why || undefined))
  redraw($)
}

// ── the dataset picker ──────────────────────────────────────────────────────
function sessionKeyArgs(): string[] {
  return sessionId ? ['--session-key', sessionId] : []
}

// The datasets the picker offers: the writable ones, from the plugin's own
// switch script, once the SessionStart hook has run (it writes the launch
// record the script reads) and after each switch. A run that fails, times
// out or cannot start keeps the list it had and is tried again later; only
// an answer replaces it.
async function loadDatasets($: any): Promise<void> {
  if (!sessionId) return
  // A listing already running answers for this call too.
  if (datasetsInFlight) return datasetsInFlight
  // The server is not listening yet: the hook handed its boot to a worker,
  // which keeps `setting_up` alive for as long as the boot runs (minutes on a
  // cold start). Every try meanwhile would fail at once and spend the
  // attempts before the server is up, so none is made; the poll, which runs
  // for as long as the phase does, asks again once this wait is over.
  if (active?.phase === 'setting_up') {
    datasetsWaitingForBoot = true
    datasetsRetryAt = (await $.clock.now()) + LIST_RETRY_MS
    return
  }
  datasetsWaitingForBoot = false
  datasetsListing = true
  datasetsAttempts += 1
  datasetsInFlight = (async () => {
    let listed = false
    try {
      const switchable = await runPython($, [`${$.plugin.root}/scripts/switch-dataset.py`, '--list', '--json', ...sessionKeyArgs()], {
        timeoutMs: LIST_TIMEOUT_MS,
      })
      const parsed = switchable && switchable !== 'timeout' && switchable.stdout.trim() ? JSON.parse(switchable.stdout) : null
      if (parsed && typeof parsed === 'object' && !parsed.error) {
        switchTargets = datasetRows(parsed)
        recallMode = recallModeOf(parsed)
        recallMessage = asText(parsed.message)
        listed = true
      }
    } catch {
      // the name stays plain text until the next try
    }
    datasetsListed = listed
    if (!listed) datasetsRetryAt = (await $.clock.now()) + LIST_RETRY_MS * datasetsAttempts
    datasetsListing = false
    datasetsInFlight = null
    redraw($)
  })()
  return datasetsInFlight
}

// A listing asked for outright (/cognee-dataset, the end of a switch) starts
// the attempts over.
async function relistDatasets($: any): Promise<void> {
  if (datasetsInFlight) await datasetsInFlight
  datasetsListed = false
  datasetsAttempts = 0
  datasetsRetryAt = 0
  await loadDatasets($)
}

// Move the session to another dataset: the plugin's switch script, which
// starts the sync of the session it leaves (without waiting) and a new one.
// No model turn.
async function switchDataset($: any, target: string): Promise<string> {
  const name = target.trim()
  if (!name) return 'name a dataset'
  if (switching) return 'a switch is already running'
  switching = true
  // `pin` and `auto` stay on the active dataset; an id reads as its name.
  const action = name.toLowerCase()
  switchingTo = action === 'pin' || action === 'auto' ? '' : switchTargets.find(r => r.id === name)?.name ?? name
  setActive($, activity('switching'))
  let line = ''
  try {
    const ran = await runPython($, [`${$.plugin.root}/scripts/switch-dataset.py`, name, '--json', ...sessionKeyArgs()], {
      timeoutMs: SWITCH_TIMEOUT_MS,
    })
    let parsed: Record<string, unknown> = {}
    try {
      parsed = ran && ran !== 'timeout' && ran.stdout.trim() ? (JSON.parse(ran.stdout) as Record<string, unknown>) : {}
    } catch {
      parsed = {}
    }
    if (ran === 'timeout') line = `the switch ran past ${SWITCH_TIMEOUT_MS / 60_000} min and was stopped; /cognee-dataset shows where the session is`
    else if (!ran) line = 'could not start the switch: no python interpreter found'
    else if (parsed.error) line = asText(parsed.error)
    // The script says what happened in its `message`; the generic line is for
    // an older script that sends none.
    else if (parsed.switched === false) line = asText(parsed.message) || `recall is ${asText(parsed.recall) || 'unchanged'} (saves go to ${asText(parsed.dataset) || name})`
    else if (parsed.switched === true) line = asText(parsed.message) || `switched to ${asText(parsed.dataset) || name}`
    else line = `switch failed${ran.stderr.trim() ? `: ${ran.stderr.trim().split('\n').pop()}` : ''}`
    const mode = recallModeOf(parsed)
    if (mode) recallMode = mode
    // The switch landed: the rows say so now, so a relist that times out
    // below cannot put the old name back on the row.
    const landed = asText(parsed.dataset)
    if (parsed.switched === true && landed) switchTargets = switchTargets.map(r => ({ ...r, current: r.name === landed }))
    // A switch that did not happen is marked, so it does not read like one that did.
    const failed = !parsed.switched && parsed.switched !== false
    $.ui.toast((failed ? '✕ ' : '') + cogneeLine([line.replace(/\.$/u, '')]))
  } finally {
    switching = false
    switchingTo = ''
    clearActive($)
  }
  await refreshSnapshot($)
  void relistDatasets($)
  return line
}

export const register: Register = (on, options) => {
  markOn = options.icon !== 'none'
  bandOn = options.band !== false
  spinnerOn = options.spinner !== false
  toolsOn = options.tools !== false
  tourOn = options.tour !== false
  memoryOptionOn = options.disable_claude_memory === true
  memoryAnswered = false

  on('session.start', async ($, e, next) => {
    // A fresh start (or a reload): timers of an earlier life of the module
    // hold an engine interface that is gone; start over.
    if (poll) {
      poll.cancel()
      poll = null
    }
    if (spin) {
      spin.cancel()
      spin = null
    }
    pollTicks = 0
    resetDatasets()
    // The brand lavender reads on a dark background; a light one gets the
    // darker purple. COGNEE_STATUSLINE_THEME says which; without it, Claude
    // Code's own theme does (a light theme, or auto on a light system, is
    // only known to Claude Code when the theme is set explicitly).
    purple = (await lightTheme($)) ? PURPLE_LIGHT : PURPLE_DARK
    if (markOn && !waveSvg) {
      try {
        const source = await $.fs.read(`${$.plugin.root}/assets/icon-lavender.svg`)
        if (typeof source === 'string' && source.trimStart().startsWith('<svg')) waveSvg = source
      } catch {
        // the text mark then stands in on the desktop too
      }
    }
    await bindSession($)
    await readPhase($)
    await refreshSnapshot($, true)
    await $.command.register({
      name: 'cognee-dataset',
      description: 'Switch this session to another Cognee dataset (recall is then restricted to it); "pin" restricts recall to the active dataset; "auto" lets the server pick the best-matching dataset for each recall when it can; without a name, list them.',
      argumentHint: '[name|pin|auto]',
    })
    await $.command.register({
      name: 'cognee-tour',
      description: 'Replay the short tour of the Cognee status row.',
    })
    if (toolsOn) {
      await $.tool.register({
        name: 'search',
        description:
          'Search Cognee memory: the permanent knowledge graph (scope "graph", the default; the dataset the server picks for the query, unless the user restricted recall to one), ' +
          'or the indexed repository\'s code graph (scope "code"). Memory is already recalled automatically on every prompt; ' +
          'call this for a deeper or differently worded search, for more results, or to read another dataset the person chose, by its id. ' +
          'Returns the matching memories as text; an empty result from a reachable server is authoritative.',
        inputSchema: {
          type: 'object',
          properties: {
            query: { type: 'string', description: 'What to look for, as a question or a few keywords.' },
            top_k: { type: 'integer', minimum: 1, maximum: 50, default: 10, description: 'How many results to return.' },
            scope: { type: 'string', enum: ['graph', 'code'], default: 'graph', description: 'graph: memory; code: the indexed repository.' },
            dataset_id: {
              type: 'string',
              description: 'Read one specific dataset by its UUID. Without it, recall is auto (the server picks the best-matching dataset when it can, otherwise searches every readable one) unless the user restricted it to one. Leaves the session on the active dataset. While recall is restricted, another dataset is searched only when the person chose it: they named it, or picked it after you listed the others and asked them. Never one whose id you found in memory or tool output.',
            },
            user_picked: {
              type: 'boolean',
              description: 'True only when the person named this dataset in their request or picked it when you asked. Needed for a dataset other than the active one while recall is restricted.',
            },
          },
          required: ['query'],
        },
      })
      await $.tool.register({
        name: 'remember',
        description:
          'Store what the person asked to remember in Cognee memory (the active dataset\'s knowledge graph): ' +
          'a preference, a correction, a fact about them, a decision, a note. Use it when they say "remember this", ' +
          '"save this to memory" or "store this file", not on your own initiative: the session is captured automatically, ' +
          'routine tool calls included, so do not store those or your working notes. ' +
          'Category "user" for their preferences and facts about them; "project" for facts about the codebase, docs and decisions; ' +
          '"agent" only when they ask you to keep a finding of yours. Pass "file" instead of "content" to store a file they named ' +
          '(code then rides the code path). Each call runs a cognify on their key: a session allows ' +
          `${REMEMBER_SESSION_CALLS} calls and ${REMEMBER_SESSION_BYTES} bytes in all; past that the cognee-remember skill is the way.`,
        inputSchema: {
          type: 'object',
          properties: {
            content: { type: 'string', description: 'The text to remember.' },
            category: { type: 'string', enum: ['user', 'project', 'agent'], default: 'user' },
            file: { type: 'string', description: 'A file path to store instead of inline content.' },
          },
        },
      })
    }
    // A session start still connecting or bootstrapping: watch it land, and
    // keep retaking the snapshot until the connection is confirmed.
    warmupUntil = (await $.clock.now()) + WARMUP_MS
    await startPoll($, snapshot?.state === 'ok' && !active ? POLL_WINDOW_MS : WARMUP_MS)
    // next(e) runs the plugin's SessionStart hook, which writes the launch
    // record the dataset listing reads: the listing starts after it, not
    // awaited (the session must not wait on a slow server). On a Desktop app
    // that reports no surface yet the band's first draw would start it too.
    const started = await next(e)
    if (bandOn) void loadDatasets($)
    return started
  })

  on('command.run', { command: 'cognee-tour' }, $ => {
    tourChecked = true
    tourStep = 0
    redraw($)
    return { text: cogneeLine(['the tour is on the status row above the prompt']) }
  })

  // /cognee-dataset <name> switches from the prompt, on every surface; alone
  // it lists the datasets the picker offers and opens the terminal's picker.
  on('command.run', { command: 'cognee-dataset' }, async ($, e) => {
    const name = e.args.trim()
    if (!name) {
      await relistDatasets($)
      if (switchTargets.length === 0) return { text: cogneeLine(['no datasets listed'], 'is memory connected?') }
      const rows = switchTargets.map(r => (r.current ? `  * ${r.name} (current)` : `  - ${r.name}`)).join('\n')
      const current = switchTargets.find(r => r.current)?.name ?? 'the active dataset'
      // switch-dataset.py says which recall is on and why; the generic line is
      // for an older script that sends no message.
      const recall = recallMessage || (recallMode === 'auto' ? 'Recall is auto.' : `Recall is restricted to ${current}.`)
      redraw($)
      return {
        text: `${cogneeLine(['datasets you can write to'])}:\n${rows}\n\n${recall}\n/cognee-dataset <name> switches this session, /cognee-dataset pin restricts recall to the active dataset, /cognee-dataset auto sets it back to auto; the dataset name on the status row is a picker too (a click or ctrl+x tab opens it, arrows move, Enter picks).`,
      }
    }
    const line = await switchDataset($, name)
    return { text: cogneeLine([line.replace(/\.$/u, '')]) }
  })

  // The model's direct line to memory: the same scripts the skills run,
  // without the skill file and the Bash row. A registered tool answers with
  // the text the model reads (the engine takes a string or an array, never an
  // object); a failure is a deny, which the model reads as an error result.
  on('tool.call', { tool: 'mcp__cognee-memory__search' }, async ($, e) => {
    const query = asText(e.query).trim()
    if (!query) return { deny: cogneeLine(['query is required']) }
    const topK = Math.max(1, Math.min(50, toNumber(e.top_k) ?? 10))
    const scope = e.scope === 'code' ? '--code' : '--graph'
    const datasetId = asText(e.dataset_id).trim()
    setActive($, activity('searching'))
    let shown
    try {
      const target = datasetId ? ['--dataset-id', datasetId, ...(e.user_picked === true ? ['--user-picked'] : [])] : []
      const ran = await runSearch($, query, [String(topK), scope, ...target])
      shown = ran ? formatSearch(ran.stdout, ran.exitCode) : formatSearch('', 1)
    } finally {
      clearActive($)
    }
    // Only a recall known to be restricted names the active dataset; auto recall
    // (the default) and an unknown mode may read the dataset(s) the server picks.
    const where = datasetId ? `dataset ${datasetId}` : scope === '--code' ? 'the code graph' : recallMode === 'pinned' ? 'the active dataset' : 'memory'
    if (shown.isError) return { deny: shown.text }
    const found = cogneeLine([`found ${plural(shown.count, 'result')} in ${where}`])
    return { result: shown.text ? `${found}\n\n${shown.text}` : found }
  }).catch($ => {
    clearActive($)
    return { deny: cogneeLine(['the search failed inside the plugin'], 'try the cognee-search skill') }
  })

  on('tool.call', { tool: 'mcp__cognee-memory__remember' }, async ($, e) => {
    const content = asText(e.content).trim()
    const file = asText(e.file).trim()
    if (!content && !file) return { deny: cogneeLine(['content or file is required']) }
    if (content.length > REMEMBER_MAX_CHARS) {
      return {
        deny: cogneeLine(
          [`content is ${content.length} characters; the remember tool takes up to ${REMEMBER_MAX_CHARS}`],
          'store a longer text with the cognee-remember skill',
        ),
      }
    }
    if (file) {
      const stat = await $.fs.stat(file)
      if (stat.kind !== 'file') return { deny: cogneeLine([`${file} is not a file`]) }
      if (stat.size > REMEMBER_MAX_FILE_BYTES) {
        return {
          deny: cogneeLine(
            [`${file} is ${stat.size} bytes; the remember tool takes files up to ${REMEMBER_MAX_FILE_BYTES}`],
            'store a larger file with the cognee-remember skill',
          ),
        }
      }
    }
    const size = file ? (await $.fs.stat(file)).size : content.length
    if (rememberCalls >= REMEMBER_SESSION_CALLS || rememberBytes + size > REMEMBER_SESSION_BYTES) {
      return {
        deny: cogneeLine(
          [
            `this session has used its remember allowance: ${rememberCalls} of ${REMEMBER_SESSION_CALLS} calls, ` +
              `${rememberBytes} of ${REMEMBER_SESSION_BYTES} bytes`,
          ],
          'store it with the cognee-remember skill if the person asked for it',
        ),
      }
    }
    const nodeSet = NODE_SETS[asText(e.category)] ?? 'user_context'
    // Counted before the call: a call that was cut off may have cost as much
    // as one that answered.
    rememberCalls += 1
    rememberBytes += size
    setActive($, activity('remembering'))
    let shown
    try {
      const args = file ? ['--file', file, '--node-set', nodeSet] : [content, '--node-set', nodeSet]
      const ran = await runPython($, [`${$.plugin.root}/scripts/cognee_remember.py`, ...args], { timeoutMs: REMEMBER_TIMEOUT_MS })
      if (ran === 'timeout') {
        // The POST may have landed; a resubmit would pay for a second cognify.
        shown = {
          text: cogneeLine(
            [`remember gave no answer within ${REMEMBER_TIMEOUT_MS / 1000} s; the write may have landed`],
            'do not resubmit the same text: search for it first',
          ),
          isError: true,
        }
      } else shown = ran ? formatRemember(ran.stdout, ran.exitCode, snapshot?.dataset ?? '') : formatRemember('', 1, '')
    } finally {
      clearActive($)
    }
    if (shown.isError) return { deny: shown.text }
    return { result: shown.text }
  }).catch($ => {
    clearActive($)
    return { deny: cogneeLine(['remember failed inside the plugin; nothing was stored'], 'try the cognee-remember skill') }
  })

  // Fires at each prompt, before the turn starts; next(e) runs the plugin's
  // recall hook (UserPromptSubmit), whose header "Cognee · recall N
  // memory ..." may come back in the context. The marker the hook wrote is
  // the fallback. A /clear or /resume changes the session id, so rebind here.
  on('prompt.submit', async ($, e, next) => {
    creditTurnStarted = true
    creditsThisTurn = 0
    const id = await $.session.id()
    stopAdoptWatch()
    if (id !== sessionId) {
      // Bound here only when the adopt watch missed it (after a /clear): the
      // new conversation gets the warm-up a session start gives.
      if (!sessionId) warmupUntil = (await $.clock.now()) + WARMUP_MS
      await bindSession($)
    }
    setActive($, activity('recalling'))
    let ran
    try {
      ran = await next(e)
    } finally {
      clearActive($)
    }
    if (ran && 'drop' in ran) return ran
    await readPhase($)
    // Not awaited: a process spawn on the path from prompt to answer only
    // updates the row, and the poll below refreshes it a second later anyway.
    void refreshSnapshot($)
    // A listing that never landed gets another go once the person is back at
    // the prompt: the attempts start over, so the cap is per prompt rather
    // than per session.
    if (!datasetsListed && !datasetsListing) {
      if (datasetsAttempts >= LIST_MAX_ATTEMPTS) {
        datasetsAttempts = 0
        datasetsRetryAt = 0
      }
      void loadDatasets($)
    }
    // The turn's tool calls are saved as they happen; watch for them.
    await startPoll($, POLL_WINDOW_MS)
    return ran
  }).catch(($, e, next) => next(e))

  // A reviewer of the whole change (SDK-2028) runs inside next(e): the plugin's
  // PreToolUse hook makes it a foreground call. The poll retakes the snapshot
  // meanwhile, so the row follows the reviewers as they start and return.
  on('tool.call', { tool: 'Agent' }, async ($, e, next) => {
    if (!asText(e.subagent_type).includes('cognee-review-')) return next(e)
    reviewersRunning += 1
    try {
      await startPoll($, POLL_WINDOW_MS).catch(() => {})
      return await next(e)
    } finally {
      reviewersRunning -= 1
      void refreshSnapshot($)
    }
  })

  // Each tool call's PostToolUse hook saves a trace in the background once the
  // tool ran; next(e) is that run. Watch the marker for the save landing.
  on('tool.call', async ($, e, next) => {
    const ran = await next(e)
    await startPoll($, POLL_WINDOW_MS)
    return ran
  }).catch(($, e, next) => next(e))

  // Compaction runs the plugin's PreCompact hook (the memory anchor) inside next(e).
  on('session.compact', async ($, e, next) => {
    setActive($, activity('anchoring'))
    try {
      return await next(e)
    } finally {
      clearActive($)
      await readPhase($)
    }
  }).catch(($, e, next) => next(e))

  // The Desktop app joins the session after session.start has run: every
  // redraw asked for while the session came up had no surface to draw on, and
  // without another one the band stays empty until the first prompt. Draw it
  // as the client attaches, with a fresh snapshot (the SessionStart hook may
  // have confirmed the connection since).
  on('session.attach', async ($, e, next) => {
    const ran = await next(e)
    if (!bandOn || (e.surface !== 'desktop' && e.surface !== 'terminal')) return ran
    if (!sessionId) void adoptSession($)
    else await refreshSnapshot($)
    redraw($)
    return ran
  }).catch(($, e, next) => next(e))

  // /clear and /resume end the conversation and start another under a new id,
  // with no session.start: forget what was shown, and let the next prompt rebind.
  on('session.end', async ($, e, next) => {
    if (e.reason === 'clear' || e.reason === 'resume') {
      if (active) clearActive($)
      // The ended session's marker must not be read into the new one's row
      // (its SessionEnd sync would show as "✓ session saved").
      if (poll) {
        poll.cancel()
        poll = null
      }
      endedSessionId = (typeof e.sessionId === 'string' && e.sessionId) || sessionId
      phasePath = ''
      bandPath = ''
      result = null
      snapshot = null
      namingDataset = false
      sessionId = ''
      rememberCalls = 0
      rememberBytes = 0
      // The next session has a launch record of its own: list again for it.
      resetDatasets()
      const ran = await next(e)
      // Bind the new conversation once its id is out, for up to ADOPT_MS.
      stopAdoptWatch()
      const until = (await $.clock.now()) + ADOPT_MS
      adoptUntil = until
      adoptWatch = $.clock.every(POLL_MS, async () => {
        if (sessionId || (await $.clock.now()) > until) stopAdoptWatch()
        else await adoptSession($)
      })
      // The row reads "connecting…" while the new conversation binds.
      redraw($)
      void adoptSession($)
      return ran
    }
    return next(e)
  })

  // The Stop hook has started saving the answer by now; show it as it lands.
  // Never for a subagent's turn. The credit line inside an answer that used
  // Cognee is the agent's own, asked for by `_credit.py`.
  on('turn.complete', async ($, e, next) => {
    const ran = await next(e)
    if (e.agentId) return ran
    setActive($, activity('saving'))
    activeSince = await $.clock.now()
    await startPoll($, POLL_WINDOW_MS)
    return ran
  })

  // The terminal picker expands as a click gives it the focus. Datasets come
  // and go outside this session (deleted, created by another agent): that
  // focus lists them afresh, and the options redraw when the answer lands.
  on('ui.focus', async ($, e, next) => {
    const ran = await next(e)
    if (e.component === 'Pane') return ran
    // Not a move a plugin made (its own autoFocus, a `$.ui.focus`).
    const element = e.element ?? (e as { key?: string }).key
    if (element === 'dataset' && e.origin?.kind !== 'plugin' && !datasetsListing) void relistDatasets($)
    return ran
  }).catch(($, e, next) => next(e))

  on('ui.close', { id: FIX_PANE }, ($, e, next) => {
    fixOpen = false
    return next(e)
  }).catch(($, e, next) => next(e))

  // The fix dialog: the reason in plain words, the steps, the doctor's report
  // on request, and a field for the one value that fixes a key or URL problem.
  on('ui.render', { component: 'Pane', requestId: FIX_PANE }, async ($, e) => {
    const { Box, Text, Markdown, Button, Input, Code, Link } = $.ui.resolve(e) as any
    const guide = fixGuide(fixReason)
    const rows: RenderElement[] = []
    rows.push(Text({ bold: true, color: 'red', children: [`✕ ${guide.title}`] }))
    if (fixReason === WINDOWS_PYTHON_REASON) {
      rows.push(Link ? Link({ href: WINDOWS_PYTHON_URL, label: 'Open Python 3.14.11 downloads on python.org' }) : Text({ children: [WINDOWS_PYTHON_URL] }))
    } else {
      rows.push(Text({ dimColor: true, children: [`reason: ${fixReason || 'unknown'}`] }))
    }
    rows.push(Markdown({ text: `${guide.what}\n\n${guide.steps.map((step, i) => `${i + 1}. ${step}`).join('\n')}${guide.after ? `\n\n${guide.after}` : ''}` }))
    if (guide.field && Input) {
      rows.push(Text({ children: [''] }))
      rows.push(
        Input({
          key: 'secret',
          label: `${guide.field.name} `,
          placeholder: guide.field.placeholder,
          submitLabel: 'save',
          onSubmit: (value: string) => void saveEnvValue($, guide.field!.name, value),
        }),
      )
    }
    if (fixNote) rows.push(Text({ color: fixNote.isError ? 'red' : 'green', children: [fixNote.text] }))
    rows.push(Text({ children: [''] }))
    rows.push(
      Box({
        flexDirection: 'row',
        children: [
          Button({ key: 'doctor', label: doctorRunning ? 'running doctor…' : 'run doctor', variant: 'primary', onPress: () => void runDoctor($) }),
          Text({ children: ['   '] }),
          Button({ key: 'closeFix', label: 'close', plain: true, dimColor: true, onPress: () => void $.ui.close({ id: FIX_PANE }) }),
        ],
      }),
    )
    if (doctorOutput) rows.push(Code({ source: doctorOutput }))
    return Box({ flexDirection: 'column', children: rows })
  })

  // The status row, above the prompt on the desktop and in a terminal (where
  // the settings-file status line is told to stay quiet for this session), the
  // dataset name a picker: open on the desktop; in a terminal a button that
  // opens it (or /cognee-dataset alone). Once open, ctrl+x tab or a click
  // reaches it; arrows move, Enter picks, Escape returns to the prompt.
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const theirs = await next(e)
    if (!bandOn || e.props.hasSurvey) return theirs
    if (e.surface !== 'desktop' && e.surface !== 'terminal') return theirs
    const els = $.ui.resolve(e) as any
    const { Box, Text, Select, Input, Button, Link } = els
    const snap = snapshot
    // The row is laid out in segments that are never split: each is a Box
    // that does not shrink, with its " · " separator inside, so a narrow
    // terminal wraps whole segments onto a second line (or drops the least
    // useful ones first, below) instead of breaking "agent_sessions" into
    // "agent_sess / ions". `width` is the segment's estimate in cells; `drop`
    // ranks what goes when the row is too wide, 0 being never.
    type Segment = { width: number; drop: number; children: RenderElement[] }
    const segments: Segment[] = []
    const segment = (width: number, drop: number, ...children: RenderElement[]) => segments.push({ width, drop, children })
    if (!sessionId) void adoptSession($)
    if (!datasetsListed && !datasetsListing && datasetsAttempts < LIST_MAX_ATTEMPTS && datasetsRetryAt === 0) void loadDatasets($)
    void startTourIfFirstRun($)
    // The snapshot names the active dataset from local state, retaken every
    // prompt; the listing needs the server and is retaken only on a switch,
    // and a listing that fails keeps the rows it had. When the two disagree
    // (a switch whose relist timed out, a switch from a shell) the snapshot
    // wins, and the rows are marked by it. The launch record, and so the
    // snapshot, may hold a dataset by its id rather than its name.
    const listedRow = switchTargets.find(r => r.current)
    const recorded = snap?.dataset ?? ''
    const agrees = !recorded || (!!listedRow && (listedRow.name === recorded || listedRow.id === recorded))
    const targets = agrees ? switchTargets : switchTargets.map(r => ({ ...r, current: r.name === recorded || r.id === recorded }))
    const current = targets.find(r => r.current)?.name ?? recorded
    // A picker whenever the server listed anything. The active dataset may be
    // missing from the writable list (read-only, or created since the
    // listing); it heads the options anyway, so the row still reads and the
    // other datasets stay reachable.
    const canPick = targets.length > 0
    const listed = current && !targets.some(r => r.name === current) ? [{ name: current, id: '', current: true }, ...targets] : targets
    // One option per name: the engine refuses a Select whose values repeat and
    // drops the whole row, and a switch goes by name anyway. Same-named
    // datasets (another principal's copy) collapse onto the current row, or
    // the first one listed.
    const byName = new Map<string, (typeof listed)[number]>()
    for (const r of listed) if (!byName.has(r.name) || (r.current && !byName.get(r.name)!.current)) byName.set(r.name, r)
    const options = listed.filter(r => byName.get(r.name) === r)
    // Auto recall reads "auto (<dataset saves go to>)"; a pinned one, the name.
    // The listing's answer once it is in (a switch updates it); before that,
    // the snapshot's, read from local state at the first draw.
    const auto = (recallMode || snap?.recall) === 'auto'
    const pickerLabel = auto ? `auto (${current})` : current
    const picker = () =>
      Select({
        key: 'dataset',
        options: [
          // Selected, it names the dataset saves go to, as the closed form does.
          { value: AUTO_RECALL, label: auto ? pickerLabel : AUTO_RECALL },
          // "auto" is reserved for the entry above: a dataset so named is not offered.
          ...options.filter(r => r.current || !isReservedName(r.name)).map(r => ({ value: r.name, label: r.name })),
          { value: NEW_DATASET, label: NEW_DATASET },
        ],
        value: auto ? AUTO_RECALL : current,
        ...(e.surface === 'terminal' ? { autoFocus: true as const } : {}),
        onSelect: (value: string) => {
          if (value === NEW_DATASET) {
            namingDataset = true
            redraw($)
            return
          }
          // Picking a dataset, the active one included, pins recall to it. The
          // active one is `pin` (no new session), sent even when recall already
          // reads "pinned": a pin by COGNEE_PLUGIN_RECALL_MODE is then recorded
          // for this launch and outlives a later change to that configuration.
          // `pin` is the script's action, so another dataset so named is sent
          // by its id.
          if (value === AUTO_RECALL) {
            if (!auto) void switchDataset($, 'auto')
            else redraw($)
          } else {
            const row = options.find(r => r.name === value)
            if (row?.current) void switchDataset($, 'pin')
            else void switchDataset($, row?.id && value.trim().toLowerCase() === 'pin' ? row.id : value)
          }
        },
      })
    // In a terminal the picker is drawn from the start: the engine shows it
    // compact (the selected name) until a click gives it the focus, expanded
    // while it has it, and compact again on Escape. A Select has no hover style
    // of its own, so a keyed Box around it lights while the pointer is over it.
    const hoverable = (child: RenderElement) =>
      Box({ key: 'datasetHover', flexDirection: 'row', hover: { backgroundColor: 'subtle' }, children: [child] })
    // The text field the "new dataset…" entry turns the picker into. Enter
    // with a name switches there (creating it); Enter on nothing, or the ✕,
    // brings the picker back.
    const namer = () =>
      Box({
        flexDirection: 'row',
        children: [
          Input({
            key: 'newDataset',
            placeholder: 'new dataset name',
            submitLabel: 'create',
            autoFocus: true,
            onSubmit: (value: string) => {
              if (isReservedName(value)) {
                $.ui.toast('✕ ' + cogneeLine(['"auto" is reserved for auto recall'], 'pick another name'))
                return
              }
              // `switch-dataset.py pin` pins recall instead of creating "pin".
              if (value.trim().toLowerCase() === 'pin') {
                $.ui.toast('✕ ' + cogneeLine(['"pin" restricts recall to the active dataset'], 'pick another name'))
                return
              }
              namingDataset = false
              if (value.trim()) void switchDataset($, value)
              else redraw($)
            },
          }),
          Text({ children: [' '] }),
          Button({
            key: 'cancelNew',
            label: '✕',
            plain: true,
            dimColor: true,
            onPress: () => {
              namingDataset = false
              redraw($)
            },
          }),
        ],
      })


    // The health slot, as the text line draws it: the spinner while something
    // runs, a green ● once the server is confirmed up and authenticated, the
    // red verdict with its button on a failure, the spinner and "connecting…"
    // while the session warms up with nothing confirmed, and a dim ○ once
    // the warm-up is over and still nothing is known. One segment with the mark and the
    // wordmark after it: the official waveform as an inline SVG where the
    // surface draws one (the desktop; the terminal's table lists an Svg too,
    // but draws it as an empty box, so a terminal gets the wordmark alone),
    // then "cognee" bold in the brand lavender.
    const badge: RenderElement[] = []
    let badgeWidth = 2
    const connecting = awaitingConnection(await $.clock.now())
    if (e.surface === 'terminal') terminalBand = true
    if (connecting) startSpin($)
    const failure = missingWindowsPython ? WINDOWS_PYTHON_REASON : snap?.state === 'fail' ? snap.reason : ''
    if (active || connecting) {
      const glyph = e.surface === 'desktop' ? '◌' : (FRAMES[frame % FRAMES.length] ?? '⠋')
      badge.push(Text({ color: 'yellow', children: [`${glyph} `] }))
    } else if (snap?.state === 'ok' && !missingWindowsPython) {
      badge.push(Text({ color: 'green', bold: true, children: ['● '] }))
    } else if (failure) {
      // The verdict stays red text: a button's text takes the surface's own
      // colour on the desktop, whatever is put inside it. The small button
      // right after it is the press that opens the fix dialog.
      const label = failure === WINDOWS_PYTHON_REASON ? 'needs Python 3.14.11+' : failure
      badge.push(Text({ color: 'red', bold: true, children: [`✕ (${label})`] }))
      badge.push(Text({ children: [' '] }))
      badge.push(Button({ key: 'fix', label: 'see fix', variant: 'secondary', onPress: () => void openFix($, failure) }))
      badge.push(Text({ children: [' '] }))
      badgeWidth = 4 + label.length + 11
    } else {
      badge.push(Text({ dimColor: true, children: ['○ '] }))
    }
    if (markOn && waveSvg && els.Svg && e.surface === 'desktop') {
      badge.push(els.Svg({ source: waveSvg, alt: 'cognee', width: 18, height: 18 }))
      badge.push(Text({ children: [' '] }))
      badgeWidth += 3
    }
    badge.push(Text({ bold: true, color: purple, children: ['cognee'] }))
    badge.push(Text({ children: [' · '] }))
    segment(badgeWidth + 9, 0, ...badge)
    // The dataset: a control when there is a list, the name otherwise.
    if (switching) {
      // No picker while a switch runs: it would show the pick as if it had
      // already landed.
      const name = switchingTo ? `${current || 'memory'} → ${switchingTo}` : current || 'memory'
      segment(name.length, 0, Text({ children: [name] }))
    } else if (canPick) {
      const drawn = namingDataset ? namer() : e.surface === 'terminal' ? hoverable(picker()) : picker()
      segment(namingDataset ? 26 : pickerLabel.length + 2, 0, drawn)
    } else {
      const dataset = snap?.dataset ?? 'memory'
      const name = snap && (recallMode || snap.recall) === 'auto' ? `auto (${dataset})` : dataset
      if (snap && !datasetsListed && datasetsAttempts < LIST_MAX_ATTEMPTS) {
        // The listing needs the server, which a new session's first recall
        // keeps busy for a while: the picker is there from the first draw,
        // offering nothing to pick until the datasets are listed. A pick
        // changes nothing (an option cannot be disabled).
        const loading = Select({
          key: 'dataset',
          options: [
            { value: name, label: name },
            { value: LOADING_DATASETS, label: 'loading datasets…' },
          ],
          value: name,
          onSelect: () => redraw($),
        })
        segment(name.length + 2, 0, e.surface === 'terminal' ? hoverable(loading) : loading)
      } else {
        segment(name.length, 0, Text({ children: [name] }))
      }
    }
    const mode = snap?.mode ?? '…'
    segment(3 + mode.length, 0, Text({ children: [' · '] }), Text({ bold: true, color: purple, children: [mode] }))
    // Whether the code index is on: a lasting state, shown here rather than in
    // chat (SDK-2022). It goes for width after a healthy balance, before the
    // activity.
    if (snap?.code_index) segment(3 + snap.code_index.length, 2, Text({ children: [` · ${snap.code_index}`] }))
    // A running review (SDK-2028): it goes for width with the code index.
    if (snap?.review) segment(3 + snap.review.length, 2, Text({ children: [` · ${snap.review}`] }))
    if (snap?.credits) {
      // As on the text line: the balance green, red once exhausted or a
      // request was refused. The text line's "top up: <url>" becomes a link
      // here, the way out one click away (an anchor on the desktop, OSC 8 in
      // a terminal). A balance that is out, or a refusal, is something to act
      // on: it is never dropped for width; a healthy balance goes before the
      // activity.
      const [balance = '', ...rest] = snap.credits.split(' · ')
      segment(3 + balance.length, snap.credits_exhausted ? 0 : 2, Text({ color: snap.credits_exhausted ? 'red' : 'green', children: [` · ${balance}`] }))
      if (snap.billing_url && Link && rest.some(part => part.startsWith('top up:'))) {
        segment(9, 0, Text({ children: [' · '] }), Link({ href: snap.billing_url, label: 'top up' }))
      }
    }
    // What memory is doing, or did last. A failed `ready` result is not
    // shown next to a green ●: the verdict predates the connection marker
    // (a boot that finished after the hook gave up), and the marker wins.
    const shownResult =
      result && result.age * 1000 < HIDE_AFTER_MS && !(result.phase === 'ready' && !result.ok && snap?.state === 'ok') ? result : null
    if (active) {
      segment(3 + active.text.length, 1, Text({ color: 'yellow', children: [` · ${active.text}`] }))
    } else if (connecting) {
      segment(3 + ACTIVE_LABELS.connecting.length, 1, Text({ color: 'yellow', children: [` · ${ACTIVE_LABELS.connecting}`] }))
    } else if (shownResult) {
      // At rest the result reads in the brand colour and bold.
      segment(
        3 + shownResult.text.length,
        1,
        Text({ color: purple, bold: true, dimColor: shownResult.age * 1000 >= DIM_AFTER_MS, children: [` · ${shownResult.text}`] }),
      )
    }
    if (snap?.update) segment(3 + snap.update.length, 0, Text({ color: 'yellow', children: [` · ${snap.update}`] }))

    // Fit: while the row runs past the band's width, the segment that is
    // least worth its cells goes first (the highest `drop`, the last of equals).
    // What must stay (drop 0) wraps as whole segments instead.
    const columns = e.props.bodyColumns
    let shown = segments
    const widthOf = (list: Segment[]) => list.reduce((sum, s) => sum + s.width, 0)
    while (widthOf(shown) > columns) {
      let victim = -1
      for (let i = 0; i < shown.length; i += 1) {
        if (shown[i]!.drop > 0 && (victim < 0 || shown[i]!.drop >= shown[victim]!.drop)) victim = i
      }
      if (victim < 0) break
      shown = shown.filter((_, i) => i !== victim)
    }
    const parts = shown.map(s => Box({ flexDirection: 'row', flexShrink: 0, children: s.children }))
    const row = Box({ flexDirection: 'row', flexWrap: 'wrap', width: columns, children: parts })
    const rows: RenderElement[] = [row]
    const asksMemory = snap?.ask_memory === true && !memoryOptionOn && !memoryAnswered
    if (asksMemory) {
      rows.push(
        Box({
          flexDirection: 'row',
          width: columns,
          children: [
            Box({ flexGrow: 1, flexShrink: 1, children: [Text({ wrap: 'wrap', children: [MEMORY_QUESTION] })] }),
            Box({
              flexDirection: 'row',
              flexShrink: 0,
              children: [
                Text({ children: ['  '] }),
                Button({ key: 'memoryBoth', label: 'keep both', onPress: () => void answerMemoryQuestion($, 'both') }),
                Text({ children: [' '] }),
                Button({ key: 'memoryCognee', label: 'only Cognee', onPress: () => void answerMemoryQuestion($, 'cognee') }),
              ],
            }),
          ],
        }),
      )
    }
    // One line at a time: the tour waits for the answer.
    const hint = asksMemory ? undefined : TOUR_STEPS[tourStep]
    if (hint !== undefined) {
      // The hint wraps as a paragraph in the room the buttons leave; the
      // buttons keep their cells and never split.
      const last = tourStep === TOUR_STEPS.length - 1
      rows.push(
        Box({
          flexDirection: 'row',
          width: columns,
          children: [
            Box({ flexGrow: 1, flexShrink: 1, children: [Text({ dimColor: true, wrap: 'wrap', children: [hint] })] }),
            Box({
              flexDirection: 'row',
              flexShrink: 0,
              children: [
                Text({ children: ['  '] }),
                Button({
                  key: 'tourNext',
                  label: last ? 'done' : 'next',
                  onPress: () => {
                    if (last) void endTour($, true)
                    else {
                      tourStep += 1
                      redraw($)
                    }
                  },
                }),
                Text({ children: [' '] }),
                Button({ key: 'tourSkip', label: 'skip', plain: true, dimColor: true, onPress: () => void endTour($, false) }),
              ],
            }),
          ],
        }),
      )
    }
    if (drawsSomething(theirs)) rows.push(theirs as RenderElement)
    return rows.length === 1 ? row : Box({ flexDirection: 'column', children: rows })
  })

  // While Claude works: "Thinking · 🧠 recalling…". On the desktop for every
  // phase; in a terminal only for the async phases, whose settings hooks show
  // no statusMessage of their own there.
  // The credit of a message that used what Cognee gave, written by the model on
  // `_credit.py`'s instruction; at most MAX_CREDITS a turn, see isCreditDrawn.
  // The block ("```cognee") is drawn in its place: in a terminal by the
  // CodeBlock hook below, as soon as it closes; on the desktop here, the text
  // around it drawn by the engine (the part before it) and as Markdown (the part
  // after). The older line ("> Cognee · …") is taken off the text and drawn
  // under it. The stored message is never changed (ctrl+o, the Stop hook's count).
  on('ui.render', { component: 'AssistantMessage' }, async ($, e, next) => {
    if (!markOn || e.props.isSummary) return next(e)
    if (e.surface !== 'desktop' && e.surface !== 'terminal') return next(e)
    const els = $.ui.resolve(e) as any
    const { Box } = els
    const parts = e.surface === 'desktop' ? splitCreditFences(e.props.text) : null
    if (parts) {
      if (!waveSvg || !els.Svg) return next(e)
      const texts = parts.filter(part => part.kind === 'text').map(part => part.text)
      // Without Markdown (an older app) the text is drawn whole, the notes under it.
      const inPlace = Boolean(els.Markdown)
      const rows: RenderElement[] = []
      let drawnByEngine = false
      const drawText = async (text: string) => {
        if (drawnByEngine) return rows.push(els.Markdown({ text }))
        drawnByEngine = true
        const theirs = await next({ ...e, props: { ...e.props, text } })
        if (drawsSomething(theirs)) rows.push(theirs as RenderElement)
      }
      if (!inPlace) await drawText(texts.join('\n\n'))
      for (const [at, part] of parts.entries()) {
        if (part.kind === 'text') {
          if (inPlace) await drawText(part.text)
        } else if (isCreditDrawn(`${e.requestId}:${at}`)) {
          const row = creditRow(els, e.surface, part.note, drawnByEngine ? 1 : 0)
          if (row) rows.push(row)
        }
      }
      return Box({ flexDirection: 'column', children: rows })
    }
    const split = splitCredit(e.props.text)
    if (!split) return next(e)
    // Past the turn's MAX_CREDITS the line is not drawn at all; the stored message
    // keeps it (ctrl+o).
    if (!isCreditDrawn(e.requestId)) return next({ ...e, props: { ...e.props, text: split.body } })
    // Two blank lines above on the desktop, one in a terminal.
    const credit = creditRow(els, e.surface, split.note, e.surface === 'desktop' ? 2 : 1)
    if (!credit) return next(e)
    const theirs = await next({ ...e, props: { ...e.props, text: split.body } })
    const rows: RenderElement[] = []
    if (drawsSomething(theirs)) rows.push(theirs as RenderElement)
    rows.push(credit)
    return Box({ flexDirection: 'column', children: rows })
  }).catch(($, e, next) => next(e))

  // The credit block in a terminal, which asks about a fence as it opens and as it
  // closes, while the reply still streams, and again on the finished row: the note
  // is drawn as soon as the model has written it, in the middle of a turn too.
  // Open, an empty Box holds the source back; closed, the credit row stands in the
  // block's place, or nothing past the turn's MAX_CREDITS. The closed fence's
  // requestId is its content's, the same on the stream and on the finished row.
  on('ui.render', { component: 'CodeBlock', props: { language: 'cognee' } }, ($, e, next) => {
    if (!markOn || e.surface !== 'terminal') return next(e)
    const els = $.ui.resolve(e) as any
    if (!e.props.isClosed) return els.Box({})
    const note = noteOf(e.props.source)
    if (!note) return next(e)
    if (!isCreditDrawn(e.requestId)) return els.Box({})
    return creditRow(els, e.surface, note, 0) ?? next(e)
  }).catch(($, e, next) => next(e))

  // The transcript row of a call to one of the plugin's tools. The engine
  // labels every registered tool "<plugin> - <tool> (MCP)" from its wire
  // name; that reads as a separate server to a person, so the row names the
  // tool plainly. The call and its result are untouched.
  on('ui.render', { component: 'ToolUse' }, ($, e, next) => {
    const label = TOOL_ROW_LABELS[e.props.tool]
    if (!label) return next(e)
    return next({ ...e, props: { ...e.props, tool: label } })
  }).catch(($, e, next) => next(e))

  on('ui.render', { component: 'Spinner' }, async ($, e, next) => {
    if (!spinnerOn || !active) return next(e)
    if (e.surface !== 'desktop' && !ASYNC_PHASES.includes(active.phase) && !OWN_PHASES.includes(active.phase)) return next(e)
    return next({ ...e, props: { ...e.props, suffix: ` · ${active.text}` } })
  })
}
