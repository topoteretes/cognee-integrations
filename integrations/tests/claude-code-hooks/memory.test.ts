// Tests for the dataset picker, the /cognee-dataset command and the two tools the model
// calls directly. Every process the module would run (the plugin's own
// scripts) is answered here by argv, so nothing touches a server or a file.
import { expect, mock, test } from 'claude-code/testing'

const SESSION = 's1'
const HOME = '/home/tester'
const PLUGIN = 'cognee-memory'

const SNAPSHOT = {
  enabled: true,
  state: 'ok',
  reason: '',
  dataset: 'agent_sessions',
  mode: 'local',
  credits: '',
  update: '',
  text: 'cognee · agent_sessions · local',
}

const SWITCH_LIST = {
  current: 'agent_sessions',
  session_id: 'cognee-1',
  datasets: [
    { name: 'agent_sessions', id: 'a1', writable: true, current: true },
    { name: 'demo', id: 'd2', writable: true, current: false },
  ],
  hidden_readonly: 0,
  filtered: true,
}

const HITS = [
  { source: 'graph', text: 'Project tempo replicates with raft.' },
  { source: 'graph', text: 'The cache was kept after the migration.' },
]

const BAND = {
  component: 'AbovePrompt' as const,
  props: {
    hasSurvey: false,
    isWorking: false,
    maxRows: 4,
    bodyColumns: 120,
    scroll: { offset: 0, bodyRows: 4 },
    view: {},
  },
}

type Call = { argv: readonly string[]; stdin?: string }
type Write = { path: string; text: string }
// The mark the engine's session start leaves among the calls (see wire).
const HOOK_RAN = '<SessionStart hook ran>'

function ok(stdout: string) {
  return { value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
}

// The world beneath the plugin, with every script answered by its name.
function wire(
  on: Parameters<Parameters<typeof test>[1]>[1],
  calls: Call[],
  answers: Partial<Record<string, (argv: readonly string[]) => { value: unknown }>> = {},
  writes: Write[] = [],
  registrations: { tools: string[]; commands: string[] } = { tools: [], commands: [] },
  // The tool labels the engine's own row renderer would receive, in order.
  toolRows: string[] = [],
  // What a read of a file answers; undefined reads as empty.
  readFile: (path: string) => string | undefined = () => undefined,
  // The engine's current session id (a /clear changes it).
  currentId: () => string = () => SESSION,
) {
  const clock = mock.clock(on, { now: 1_700_000_000_000 })
  mock.env(on, { HOME, USERPROFILE: HOME })
  // The engine's own session start, where the settings hooks (SessionStart)
  // run: it leaves a mark among the calls so a test can tell what ran before
  // it and what after.
  on('session.start', ($, e) => {
    calls.push({ argv: [HOOK_RAN] })
    return { cwd: e.cwd }
  })
  on('turn.complete', () => ({ text: '' }))
  on('session.end', ($, e) => ({ sessionId: e.sessionId }))
  on('ui.render', ($, e) => {
    if (e.component === 'ToolUse') toolRows.push(e.props.tool)
    const { Text } = $.ui.resolve(e)
    return Text({ children: [''] })
  })
  on('session.id', () => ({ value: currentId() }))
  // A focus move the engine lets through (the band holds the keys).
  on('ui.focus', () => ({}))
  // No marker and no env file: an empty read (a throw from a bottom hook
  // inside a timer would end the timer in the kit, which no real file does).
  on('fs.read', ($, e) => ({ value: readFile(e.path) ?? '' }))
  // The registrations session start makes; a test that inspects them
  // passes `registrations` and reads it back.
  on('tool.register', ($, e) => {
    registrations.tools.push(e.name)
    return { value: { tool: `mcp__${PLUGIN}__${e.name}` } }
  })
  on('command.register', ($, e) => {
    registrations.commands.push(e.name)
    return { value: { command: e.name } }
  })
  on('fs.write', ($, e) => {
    writes.push({ path: e.path, text: e.text })
    return { value: undefined }
  })
  // The remember tool sizes a file before storing it: a small one by default.
  on('fs.stat', ($, e) => ({ value: { kind: 'file' as const, size: e.path.includes('huge') ? 500_000 : 1_200, mtimeMs: 0, isLink: false } }))
  on('process.run', ($, e) => {
    calls.push({ argv: e.argv, stdin: e.init?.stdin })
    const script = e.argv.find(a => a.includes('/scripts/')) ?? ''
    const name = script.slice(script.lastIndexOf('/') + 1)
    const answer = answers[name]
    if (answer) return answer(e.argv)
    switch (name) {
      case 'cognee_statusline_render.py':
        return ok(JSON.stringify(SNAPSHOT))
      case 'switch-dataset.py':
        if (e.argv.includes('--list')) return ok(JSON.stringify(SWITCH_LIST))
        return ok(JSON.stringify({ switched: true, dataset: e.argv[2], session_id: 'cognee-2', previous: { dataset: 'agent_sessions', synced: true } }))
      case 'cognee_search.py':
        return ok(JSON.stringify(HITS))
      case 'recall-trim.py':
        // The trimmer answers with the list it was given, each text marked.
        return ok(JSON.stringify((JSON.parse(e.init?.stdin ?? '[]') as { text: string }[]).map(h => ({ ...h, text: `${h.text} [trimmed]` }))))
      case 'cognee_remember.py':
        return ok(JSON.stringify({ ok: true, dataset_id: 'a1', queryable: true, wait_outcome: 'completed' }))
      case '_env_file.py':
        return ok(`${HOME}/.cognee/.env\n`)
      default:
        throw new Error(`unexpected process: ${e.argv.join(' ')}`)
    }
  })
  return clock
}

// The plugin's cross-session store, as a map the test can read back.
function fakeStore(on: Parameters<Parameters<typeof test>[1]>[1], entries: Record<string, unknown> = {}) {
  const store = new Map(Object.entries(entries))
  on('store.get', ($, e) => ({ value: store.get(e.key) }))
  on('store.set', ($, e) => {
    store.set(e.key, e.value)
    return { value: undefined }
  })
  return store
}

function argvOf(calls: Call[], script: string): readonly string[] | undefined {
  return calls.find(c => c.argv.some(a => a.endsWith(`/scripts/${script}`)))?.argv
}

// The switch script's calls: every listing, or the one switch among them.
function listCalls(calls: Call[]): Call[] {
  return calls.filter(c => c.argv.some(a => a.endsWith('/scripts/switch-dataset.py')) && c.argv.includes('--list'))
}

function switchArgv(calls: Call[]): readonly string[] | undefined {
  return calls.find(c => c.argv.some(a => a.endsWith('/scripts/switch-dataset.py')) && !c.argv.includes('--list'))?.argv
}

function argsAfter(argv: readonly string[], script: string): string[] {
  const i = argv.findIndex(a => a.endsWith(`/scripts/${script}`))
  return argv.slice(i + 1)
}

// The person's click on the terminal picker: it gives the picker the focus,
// which the engine shows by opening its list.
async function focusPicker(
  $: { ui: { focus: (args: { requestId: string; key: string }) => Promise<unknown> } },
  ui: { find: (q: { type: 'Select'; key: string }) => Promise<unknown> },
) {
  await $.ui.focus({ requestId: 'above-prompt', key: 'dataset' })
  await new Promise(r => setTimeout(r, 20))
  await ui.find({ type: 'Select', key: 'dataset' })
}

// A registered tool answers with the text the model reads; a failure is a
// deny, which reaches the model as an error result.
function resultText(ran: { result?: unknown; deny?: string; text?: string; isError?: unknown }): { text: string; isError: boolean } {
  if (typeof ran.deny === 'string') return { text: ran.deny, isError: true }
  if (ran.isError) return { text: ran.text ?? String(ran.result ?? ''), isError: true }
  return { text: typeof ran.result === 'string' ? ran.result : String(ran.text ?? ''), isError: false }
}

test('session start registers the two tools and the commands', async ($, on) => {
  const calls: Call[] = []
  const registrations = { tools: [] as string[], commands: [] as string[] }
  wire(on, calls, {}, [], registrations)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  expect(registrations.tools).toEqual(['search', 'remember'])
  expect(registrations.commands).toEqual(['cognee-dataset', 'cognee-tour'])
})

test('the tools row can be switched off', { options: { tools: false } }, async ($, on) => {
  const calls: Call[] = []
  const registrations = { tools: [] as string[], commands: [] as string[] }
  wire(on, calls, {}, [], registrations)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  expect(registrations.tools).toEqual([])
})

test('the search tool runs the search script and hands the model the hits as text', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const ran = await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'how does tempo replicate?', top_k: 5 })
  const argv = argvOf(calls, 'cognee_search.py')
  expect(argv).toBeDefined()
  expect(argv![0]).toBe('python3')
  expect(argsAfter(argv!, 'cognee_search.py')).toEqual(['how does tempo replicate?', '5', '--graph'])

  const shown = resultText(ran)
  expect(shown.isError).toBe(false)
  // No recall mode listed: an unknown mode does not claim the active dataset,
  // since the server may have routed the search.
  expect(shown.text).toContain('Cognee · found 2 results in memory')
  // Trimmed the way the prompt hook trims, by the plugin's own script, with the query.
  expect(shown.text).toContain('Project tempo replicates with raft. [trimmed]')
  const trim = argvOf(calls, 'recall-trim.py')
  expect(argsAfter(trim!, 'recall-trim.py')).toEqual(['--query', 'how does tempo replicate?'])
})

test('the search tool reads another dataset by id and the code graph by scope', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'raft', dataset_id: 'd2' })
  expect(argsAfter(argvOf(calls, 'cognee_search.py')!, 'cognee_search.py')).toEqual(['raft', '10', '--graph', '--dataset-id', 'd2'])

  calls.length = 0
  await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'raft', dataset_id: 'd2', user_picked: true })
  expect(argsAfter(argvOf(calls, 'cognee_search.py')!, 'cognee_search.py')).toEqual(['raft', '10', '--graph', '--dataset-id', 'd2', '--user-picked'])

  calls.length = 0
  const ran = await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'process_payment', scope: 'code' })
  expect(argsAfter(argvOf(calls, 'cognee_search.py')!, 'cognee_search.py')).toEqual(['process_payment', '10', '--code'])
  expect(resultText(ran).text).toContain('in the code graph')
})

test('a restricted recall refuses another dataset the person did not pick, as an error result', async ($, on) => {
  const calls: Call[] = []
  const refusal = 'recall is restricted to agent_sessions, so another dataset is searched only when the person chooses it.'
  wire(on, calls, {
    'cognee_search.py': () => ({ value: { exitCode: 2, stdout: JSON.stringify({ error: refusal }), stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }),
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'raft', dataset_id: 'd2' }))
  expect(shown.isError).toBe(true)
  expect(shown.text).toContain(refusal)
})

test('an unreachable server is an error result, never an empty answer', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, { 'cognee_search.py': () => ({ value: { exitCode: 1, stdout: 'UNREACHABLE\n', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }) })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const ran = await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'anything' })
  const shown = resultText(ran)
  expect(shown.isError).toBe(true)
  expect(shown.text).toContain('unreachable')
})

test('an empty list from a reachable server is authoritative', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, { 'cognee_search.py': () => ok('[]') })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'nothing here' }))
  expect(shown.isError).toBe(false)
  // One line in the plugin's voice, saying where it looked.
  expect(shown.text).toBe('Cognee · found 0 results in memory')
})

test('the remember tool maps the category to its node set and reports the write', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const ran = await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: 'The retry budget lives in the client.', category: 'project' })
  expect(argsAfter(argvOf(calls, 'cognee_remember.py')!, 'cognee_remember.py')).toEqual([
    'The retry budget lives in the client.',
    '--node-set',
    'project_docs',
  ])
  const shown = resultText(ran)
  expect(shown.isError).toBe(false)
  expect(shown.text).toContain('Cognee · stored in agent_sessions')
  expect(shown.text).toContain('recall will find it')
})

test('the remember tool reports the dataset the wrapper wrote to, not a stale band', async ($, on) => {
  const calls: Call[] = []
  // The band still shows agent_sessions; the launch record already moved on.
  wire(on, calls, {
    'cognee_remember.py': () => ok(JSON.stringify({ ok: true, dataset: 'demo', dataset_id: 'a1', queryable: true })),
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: 'note' }))
  expect(shown.text).toContain('Cognee · stored in demo')
})

test('the remember tool stores a file under its real name', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, file: 'src/payments.py', category: 'project' })
  expect(argsAfter(argvOf(calls, 'cognee_remember.py')!, 'cognee_remember.py')).toEqual(['--file', 'src/payments.py', '--node-set', 'project_docs'])
})

test('the remember tool refuses a text past its cap and points at the skill', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: 'x'.repeat(16_001) }))
  expect(shown.isError).toBe(true)
  expect(shown.text).toContain('cognee-remember skill')
  // Nothing ran: no cognify was paid for.
  expect(argvOf(calls, 'cognee_remember.py')).toBeUndefined()
})

test('the remember tool refuses a file past its cap without reading it', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, file: 'data/huge.csv' }))
  expect(shown.isError).toBe(true)
  expect(shown.text).toContain('500000 bytes')
  expect(shown.text).toContain('cognee-remember skill')
  expect(argvOf(calls, 'cognee_remember.py')).toBeUndefined()
})

test('the remember tool has a per-session allowance, with the skill as the way past it', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  // Five calls go through; the sixth is refused before any wrapper runs.
  for (let i = 0; i < 5; i += 1) {
    const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: `note ${i}` }))
    expect(shown.isError).toBe(false)
  }
  expect(calls.filter(c => argvOf([c], 'cognee_remember.py')).length).toBe(5)
  const sixth = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: 'one more' }))
  expect(sixth.isError).toBe(true)
  expect(sixth.text).toContain('allowance')
  expect(sixth.text).toContain('cognee-remember skill')
  expect(calls.filter(c => argvOf([c], 'cognee_remember.py')).length).toBe(5)

  // A /clear starts a fresh allowance.
  await $.session.end({ sessionId: SESSION, reason: 'clear' })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const again = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: 'after clear' }))
  expect(again.isError).toBe(false)
})

test('after a /clear the band binds the new session without waiting for a prompt', async ($, on) => {
  const calls: Call[] = []
  const writes: Write[] = []
  let id = SESSION
  // The ended session's marker holds its SessionEnd sync; the new one has none.
  const synced = JSON.stringify({ results: { synced: { ok: true, at: 1_700_000_000 } } })
  const clock = wire(
    on,
    calls,
    {},
    writes,
    undefined,
    [],
    path => (path.endsWith(`/phase/${SESSION}.json`) ? synced : undefined),
    () => id,
  )
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })

  id = 's2'
  await $.session.end({ sessionId: SESSION, reason: 'clear' })
  await clock.advance(1100)
  expect(writes.some(w => w.path === `${HOME}/.cognee-plugin/claude-code/band/s2.json`)).toBe(true)
  expect(await ui.find({ type: 'Text', text: /session saved/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /local/ })).toBeDefined()
  await ui.unmount()
})

test('the remember allowance counts bytes too', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  // Four texts of 15,000 characters fit under 64,000 bytes; the fifth would not.
  for (let i = 0; i < 4; i += 1) {
    expect(resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: 'x'.repeat(15_000) })).isError).toBe(false)
  }
  const fifth = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: 'x'.repeat(15_000) }))
  expect(fifth.isError).toBe(true)
  expect(fifth.text).toContain('allowance')
  expect(calls.filter(c => argvOf([c], 'cognee_remember.py')).length).toBe(4)
})

test('the transcript row of a plugin tool call is labelled plainly, not as an MCP server', async ($, on) => {
  const calls: Call[] = []
  const seen: string[] = []
  wire(on, calls, {}, [], { tools: [], commands: [] }, seen)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const row = {
    component: 'ToolUse' as const,
    props: { tool_use_id: 'toolu_1', tool: `mcp__${PLUGIN}__remember`, input: { content: 'x' }, isRunning: false, isErrored: false, isInterrupted: false },
  }
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...row })
  await ui.unmount()
  // Drawn once, or again when the dataset listing started at session start
  // lands and redraws: the label is the same each time.
  expect([...new Set(seen)]).toEqual(['Cognee remember'])

  // A call to any other tool is handed on as it came.
  seen.length = 0
  const other = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...row, props: { ...row.props, tool: 'Bash', input: { command: 'ls' } } })
  await other.unmount()
  expect(seen).toEqual(['Bash'])
})

test('a write the server never received is reported as not stored', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, { 'cognee_remember.py': () => ({ value: { exitCode: 1, stdout: 'UNREACHABLE\n', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }) })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: 'x' }))
  expect(shown.isError).toBe(true)
  expect(shown.text).toContain('nothing was stored')
})

test('/cognee-dataset <name> switches from the prompt', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const answer = await $.command.run({ command: 'cognee-dataset', args: 'demo' })
  expect(answer.text).toBe('Cognee · switched to demo')
  expect(argsAfter(switchArgv(calls)!, 'switch-dataset.py')).toEqual(['demo', '--json', '--session-key', SESSION])
  expect(toasts.some(t => t.includes('switched to demo'))).toBe(true)
  // The status row is re-read after a switch.
  expect(argvOf(calls, 'cognee_statusline_render.py')).toBeDefined()
})

test('/cognee-dataset alone lists the datasets the picker offers', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const answer = await $.command.run({ command: 'cognee-dataset', args: '' })
  expect(answer.text).toContain('* agent_sessions (current)')
  expect(answer.text).toContain('- demo')
  expect(argvOf(calls, 'switch-dataset.py')).toContain('--list')
})

test('a switch the script refuses is reported, not hidden', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'switch-dataset.py': argv =>
      argv.includes('--list') ? ok(JSON.stringify(SWITCH_LIST)) : ok(JSON.stringify({ error: 'Selected dataset is not writable', code: 5 })),
  })
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const answer = await $.command.run({ command: 'cognee-dataset', args: 'demo' })
  expect(answer.text).toBe('Cognee · Selected dataset is not writable')
  expect(toasts.some(t => t.includes('✕ Cognee · Selected dataset is not writable'))).toBe(true)
})

test('on the desktop band the dataset name is a picker that switches on pick', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  // The listing started at session start, unawaited; let it land.
  expect(argvOf(calls, 'switch-dataset.py')).toContain('--list')

  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect(picker).toBeDefined()
  expect(picker!.props.value).toBe('agent_sessions')
  expect((picker!.props.options as { value: string }[]).map(o => o.value)).toEqual(['auto (best-matching dataset)', 'agent_sessions', 'demo', '+ new dataset…'])
  // The name is drawn once, as the picker, not again as text.
  expect(await ui.find({ type: 'Text', text: /agent_sessions/ })).toBeUndefined()

  calls.length = 0
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'demo' })
  expect(argsAfter(argvOf(calls, 'switch-dataset.py')!, 'switch-dataset.py')).toEqual(['demo', '--json', '--session-key', SESSION])
  expect(toasts.some(t => t.includes('switched to demo'))).toBe(true)
  await ui.unmount()
})

// While a switch runs the row says where it is going, not a picker already
// showing the pick, and a hook that finishes meanwhile (the turn's save) does
// not tick "memory saved" over it.
test('a running switch reads "<current> → <target>" and keeps its activity until it lands', async ($, on) => {
  const calls: Call[] = []
  let markerText = ''
  let land: () => void = () => {}
  const clock = wire(
    on,
    calls,
    {
      'switch-dataset.py': argv => {
        if (argv.includes('--list')) return ok(JSON.stringify(SWITCH_LIST))
        return new Promise(resolve => {
          land = () => resolve(ok(JSON.stringify({ switched: true, dataset: 'demo', session_id: 'cognee-2', previous: { dataset: 'agent_sessions', sync: 'queued' } })))
        }) as unknown as { value: unknown }
      },
    },
    [],
    undefined,
    undefined,
    path => (path.endsWith(`/phase/${SESSION}.json`) ? markerText : undefined),
  )
  on('ui.toast', () => ({ value: undefined }))
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  expect(await ui.find({ type: 'Select', key: 'dataset' })).toBeDefined()

  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'demo' })
  await new Promise(r => setTimeout(r, 20))
  expect(await ui.find({ type: 'Select', key: 'dataset' })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: 'agent_sessions → demo' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /switching dataset/ })).toBeDefined()

  // The turn's save lands while the switch still runs.
  markerText = JSON.stringify({ session_key: SESSION, active: null, results: { saved: { at: clock.now() / 1000, ok: true, count: 1 } } })
  await clock.advance(1000)
  expect(await ui.find({ type: 'Text', text: /switching dataset/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /memory saved/ })).toBeUndefined()

  land()
  await new Promise(r => setTimeout(r, 20))
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect(picker).toBeDefined()
  expect(picker!.props.value).toBe('agent_sessions')
  expect(await ui.find({ type: 'Text', text: /switching dataset/ })).toBeUndefined()
  await ui.unmount()
})

// The active dataset, picked, is `pin`: recall pinned, no new session. A
// COGNEE_PLUGIN_RECALL_MODE pin reads "pinned" with nothing in the launch
// record; the pick must still reach the switch script, or it would not
// outlive a later change to that configuration.
for (const [initial, closed, autoEntry] of [
  ['auto', 'auto (best-matching dataset)', 'auto (agent_sessions)'],
  ['pinned', 'agent_sessions', 'auto (best-matching dataset)'],
]) {
  test(`with recall ${initial} the picker reads "${closed}", picking the active dataset sends \`pin\`, and auto lifts it`, async ($, on) => {
    const calls: Call[] = []
    let recall = initial
    wire(on, calls, {
      'switch-dataset.py': argv => {
        if (argv.includes('--list')) return ok(JSON.stringify({ ...SWITCH_LIST, recall }))
        if (argv.includes('auto')) {
          recall = 'auto'
          return ok(JSON.stringify({ switched: false, reason: 'recall_auto', dataset: 'agent_sessions', session_id: 'cognee-1', recall, message: 'MSG auto again.' }))
        }
        recall = 'pinned'
        return ok(JSON.stringify({ switched: false, reason: 'recall_restricted', dataset: 'agent_sessions', session_id: 'cognee-1', recall, message: 'MSG pinned.' }))
      },
    })
    const toasts: string[] = []
    on('ui.toast', ($, e) => {
      toasts.push(e.text)
      return { value: undefined }
    })
    await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })

    let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
    let picker = await ui.find({ type: 'Select', key: 'dataset' })
    expect(picker!.props.value).toBe(closed)
    // While recall is auto the open picker shows where saves go, like the terminal's closed form.
    const autoLabel = (pick: typeof picker) =>
      (pick!.props.options as { value: string; label: string }[]).find(o => o.value === 'auto (best-matching dataset)')!.label
    expect(autoLabel(picker)).toBe(autoEntry)

    calls.length = 0
    await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'agent_sessions' })
    expect(argsAfter(switchArgv(calls)!, 'switch-dataset.py')).toEqual(['pin', '--json', '--session-key', SESSION])
    // The toast is the script's own message.
    expect(toasts).toContain('Cognee · MSG pinned')
    await ui.unmount()

    ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
    picker = await ui.find({ type: 'Select', key: 'dataset' })
    expect(picker!.props.value).toBe('agent_sessions')
    expect(autoLabel(picker)).toBe('auto (best-matching dataset)')
    calls.length = 0
    await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'auto (best-matching dataset)' })
    expect(argsAfter(switchArgv(calls)!, 'switch-dataset.py')).toEqual(['auto', '--json', '--session-key', SESSION])
    expect(toasts).toContain('Cognee · MSG auto again')
    await ui.unmount()
  })
}

test('the active dataset owned by someone else is picked as `pin`, another named "pin" by its id', async ($, on) => {
  // The record holds a foreign-owned dataset by its id; picking it by name
  // used to start a full switch. `pin` never names it.
  const calls: Call[] = []
  wire(on, calls, {
    // The renderer reads the record, which holds the dataset by its id.
    'cognee_statusline_render.py': () => ok(JSON.stringify({ ...SNAPSHOT, dataset: 'team-id' })),
    'switch-dataset.py': argv =>
      argv.includes('--list')
        ? ok(
            JSON.stringify({
              ...SWITCH_LIST,
              current: 'team-id',
              recall: 'auto',
              datasets: [
                { name: 'team', id: 'team-id', writable: true, current: true },
                { name: 'pin', id: 'pin-id', writable: true, current: false },
              ],
            }),
          )
        : ok(JSON.stringify({ switched: false, reason: 'recall_restricted', dataset: 'team-id', session_id: 'cognee-1', recall: 'pinned', message: 'MSG pinned.' })),
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })

  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  calls.length = 0
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'team' })
  expect(argsAfter(switchArgv(calls)!, 'switch-dataset.py')).toEqual(['pin', '--json', '--session-key', SESSION])
  calls.length = 0
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'pin' })
  expect(argsAfter(switchArgv(calls)!, 'switch-dataset.py')).toEqual(['pin-id', '--json', '--session-key', SESSION])
  await ui.unmount()
})

for (const [action, reason, recall, message] of [
  ['pin', 'recall_restricted', 'pinned', "Recall is now pinned to 'agent_sessions', the active dataset; saves go there too."],
  ['auto', 'recall_auto', 'auto', "Recall is auto; saves go to 'agent_sessions'."],
]) {
  test(`/cognee-dataset ${action} runs the script's ${action} action and relays its message`, async ($, on) => {
    const calls: Call[] = []
    wire(on, calls, {
      'switch-dataset.py': argv =>
        argv.includes('--list')
          ? ok(JSON.stringify(SWITCH_LIST))
          : ok(JSON.stringify({ switched: false, reason, dataset: 'agent_sessions', session_id: 'cognee-1', recall, message })),
    })
    await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

    const answer = await $.command.run({ command: 'cognee-dataset', args: action })
    expect(answer.text).toBe(`Cognee · ${message.replace(/\.$/u, '')}`)
    expect(argsAfter(switchArgv(calls)!, 'switch-dataset.py')).toEqual([action, '--json', '--session-key', SESSION])
  })
}
test('the search tool names the active dataset only when recall is restricted', async ($, on) => {
  const calls: Call[] = []
  let recall = 'auto'
  wire(on, calls, {
    'switch-dataset.py': argv => {
      if (argv.includes('--list')) return ok(JSON.stringify({ ...SWITCH_LIST, recall }))
      recall = 'pinned'
      return ok(JSON.stringify({ switched: false, reason: 'recall_restricted', dataset: 'agent_sessions', session_id: 'cognee-1', recall }))
    },
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  await $.command.run({ command: 'cognee-dataset', args: '' })

  // Auto recall: the server may have read another dataset.
  let shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'raft' }))
  expect(shown.text).toContain('Cognee · found 2 results in memory')

  await $.command.run({ command: 'cognee-dataset', args: 'agent_sessions' })
  shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'raft' }))
  expect(shown.text).toContain('Cognee · found 2 results in the active dataset')
})

for (const [listed, said] of [
  [{ recall: 'auto' }, 'Recall is auto.'],
  [
    { recall: 'pinned', reason: 'configured_pin', message: "Recall is pinned to 'agent_sessions', where saves go, because COGNEE_PLUGIN_RECALL_MODE=pinned." },
    "Recall is pinned to 'agent_sessions', where saves go, because COGNEE_PLUGIN_RECALL_MODE=pinned.",
  ],
] as const) {
  test(`/cognee-dataset alone says which recall is on: "${said}"`, async ($, on) => {
    const calls: Call[] = []
    wire(on, calls, {
      'switch-dataset.py': argv => (argv.includes('--list') ? ok(JSON.stringify({ ...SWITCH_LIST, ...listed })) : ok('{}')),
    })
    await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

    const listing = await $.command.run({ command: 'cognee-dataset', args: '' })
    expect(listing.text).toContain(`\n\n${said}\n`)
    expect(listing.text).not.toContain('Recall is restricted to agent_sessions.')
  })
}
test('in a terminal the picker reads "auto (<dataset>)" while recall is auto', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'switch-dataset.py': argv => (argv.includes('--list') ? ok(JSON.stringify({ ...SWITCH_LIST, recall: 'auto' })) : ok('{}')),
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  // The first draw starts the listing; the next one has the mode.
  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  await ui.unmount()

  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  // Drawn compact, the engine shows the selected entry: auto, named after the
  // dataset saves go to.
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect(picker!.props.value).toBe('auto (best-matching dataset)')
  expect((picker!.props.options as { label?: string }[])[0]!.label).toBe('auto (agent_sessions)')
  await ui.unmount()
})

test('same-named datasets are offered once, so the open terminal picker still draws', async ($, on) => {
  const calls: Call[] = []
  // Another principal's copy of the active dataset's name, listed beside it.
  const list = {
    ...SWITCH_LIST,
    recall: 'auto',
    datasets: [
      { name: 'agent_sessions', id: 'a2', writable: true, current: false },
      { name: 'agent_sessions', id: 'a1', writable: true, current: true },
      { name: 'demo', id: 'd2', writable: true, current: false },
    ],
  }
  wire(on, calls, { 'switch-dataset.py': argv => (argv.includes('--list') ? ok(JSON.stringify(list)) : ok('{}')) })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  await ui.unmount()

  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect(picker).toBeDefined()
  expect((picker!.props.options as { value: string }[]).map(o => o.value)).toEqual(['auto (best-matching dataset)', 'agent_sessions', 'demo', '+ new dataset…'])
  await ui.unmount()
})

test('a click that focuses the terminal picker lists the datasets afresh', async ($, on) => {
  const calls: Call[] = []
  let datasets = SWITCH_LIST.datasets
  wire(on, calls, {
    'switch-dataset.py': argv => (argv.includes('--list') ? ok(JSON.stringify({ ...SWITCH_LIST, datasets })) : ok('{}')),
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  await ui.unmount()

  // 'demo' is deleted on the server after the session listed it.
  datasets = SWITCH_LIST.datasets.filter(d => d.name !== 'demo')
  const before = listCalls(calls).length
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  await focusPicker($, ui)
  expect(listCalls(calls).length).toBe(before + 1)
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect((picker!.props.options as { value: string }[]).map(o => o.value)).toEqual(['auto (best-matching dataset)', 'agent_sessions', '+ new dataset…'])
  await ui.unmount()
})

test('an auto that leaves recall restricted keeps the search tool on the active dataset', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'switch-dataset.py': argv =>
      argv.includes('--list')
        ? ok(JSON.stringify({ ...SWITCH_LIST, recall: 'pinned', reason: 'read_dataset_ids' }))
        : ok(
            JSON.stringify({
              switched: false,
              reason: 'recall_auto',
              dataset: 'agent_sessions',
              session_id: 'cognee-1',
              recall: 'pinned',
              recall_reason: 'read_dataset_ids',
              message: "Recall is set to auto for this session, but COGNEE_PLUGIN_READ_DATASET_IDS still restricts it to its datasets; saves go to 'agent_sessions'.",
            }),
          ),
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  await $.command.run({ command: 'cognee-dataset', args: 'auto' })
  // The mode follows the answer, not the action: still restricted.
  const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'raft' }))
  expect(shown.text).toContain('Cognee · found 2 results in the active dataset')
})
test('a switch made outside the picker relists, so the row shows the new dataset', async ($, on) => {
  const calls: Call[] = []
  // The skill's shell switch moved the launch record; the renderer reads it.
  let dataset = 'agent_sessions'
  let listings = 0
  const clock = wire(on, calls, {
    'cognee_statusline_render.py': () => ok(JSON.stringify({ ...SNAPSHOT, dataset })),
    'switch-dataset.py': () => {
      listings += 1
      const current = dataset
      return ok(JSON.stringify({ ...SWITCH_LIST, datasets: [{ name: 'agent_sessions', id: 'a1', writable: true, current: current === 'agent_sessions' }, { name: 'demo', id: 'd2', writable: true, current: current === 'demo' }] }))
    },
  })
  on('prompt.submit', ($, e) => ({ text: e.text }))
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  await $.command.run({ command: 'cognee-dataset', args: '' })
  const first = listings

  dataset = 'demo'
  await $.prompt.submit({ text: 'next' })
  await clock.advance(1100)
  expect(listings).toBeGreaterThan(first)
  const answer = await $.command.run({ command: 'cognee-dataset', args: '' })
  expect(answer.text).toContain('* demo (current)')
})

test('a switch answered with an error leaves the recall mode as it was', async ($, on) => {
  const calls: Call[] = []
  // Only the first listing answers, so the relisting after the switch cannot
  // set the mode back.
  let listings = 0
  wire(on, calls, {
    'switch-dataset.py': argv =>
      argv.includes('--list')
        ? ok(JSON.stringify(listings++ === 0 ? { ...SWITCH_LIST, recall: 'pinned' } : { error: 'no launch record' }))
        : ok(JSON.stringify({ error: 'Selected dataset is not writable', code: 5 })),
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  await $.command.run({ command: 'cognee-dataset', args: '' })

  const answer = await $.command.run({ command: 'cognee-dataset', args: 'demo' })
  expect(answer.text).toBe('Cognee · Selected dataset is not writable')
  // Still restricted: an error carries no mode, and an unknown one would read "memory".
  const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__search`, query: 'raft' }))
  expect(shown.text).toContain('Cognee · found 2 results in the active dataset')
})

test('"auto" is reserved: a dataset so named is not offered, and the namer refuses it', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'switch-dataset.py': argv =>
      argv.includes('--list')
        ? ok(JSON.stringify({ ...SWITCH_LIST, datasets: [...SWITCH_LIST.datasets, { name: 'Auto', id: 'x3', writable: true, current: false }] }))
        : ok(JSON.stringify({ switched: true, dataset: argv[argv.indexOf('--json') - 1], session_id: 'cognee-2', previous: { synced: true } })),
  })
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })

  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect((picker!.props.options as { value: string }[]).map(o => o.value)).toEqual(['auto (best-matching dataset)', 'agent_sessions', 'demo', '+ new dataset…'])

  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: '+ new dataset…' })
  calls.length = 0
  await $.ui.input({ plugin: PLUGIN, key: 'newDataset', text: ' AUTO ' })
  expect(argvOf(calls, 'switch-dataset.py')).toBeUndefined()
  // A name that was refused is marked, like every notice of something that did not happen.
  expect(toasts.some(t => t.startsWith('✕ Cognee · "auto" is reserved'))).toBe(true)
  // The field stays open for another name.
  expect(await ui.find({ type: 'Input', key: 'newDataset' })).toBeDefined()
  // "pin" is the script's pin action: as a new name it would pin, not create.
  await $.ui.input({ plugin: PLUGIN, key: 'newDataset', text: 'Pin' })
  expect(argvOf(calls, 'switch-dataset.py')).toBeUndefined()
  expect(toasts.some(t => t.startsWith('✕ Cognee · "pin" restricts recall'))).toBe(true)
  expect(await ui.find({ type: 'Input', key: 'newDataset' })).toBeDefined()
  await ui.unmount()
})

test('the picker ends with a "new dataset" entry that turns it into a text field', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })

  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  const values = (picker!.props.options as { value: string }[]).map(o => o.value)
  expect(values).toEqual(['auto (best-matching dataset)', 'agent_sessions', 'demo', '+ new dataset…'])
  expect(await ui.find({ type: 'Input', key: 'newDataset' })).toBeUndefined()

  // Picking it switches nothing: it asks for a name.
  calls.length = 0
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: '+ new dataset…' })
  expect(argvOf(calls, 'switch-dataset.py')).toBeUndefined()
  expect(await ui.find({ type: 'Input', key: 'newDataset' })).toBeDefined()
  expect(await ui.find({ type: 'Select', key: 'dataset' })).toBeUndefined()

  // The name typed is the switch (the script creates a dataset that does not exist).
  await $.ui.input({ plugin: PLUGIN, key: 'newDataset', text: 'fresh-start' })
  expect(argsAfter(argvOf(calls, 'switch-dataset.py')!, 'switch-dataset.py')).toEqual(['fresh-start', '--json', '--session-key', SESSION])
  expect(toasts.some(t => t.includes('switched to fresh-start'))).toBe(true)
  expect(await ui.find({ type: 'Select', key: 'dataset' })).toBeDefined()
  expect(await ui.find({ type: 'Input', key: 'newDataset' })).toBeUndefined()
  await ui.unmount()
})

test('an empty name, or the cancel mark, brings the picker back without a switch', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  await ui.unmount()
  const again = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })

  // In a terminal the picker is drawn from the start, and again after.
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: '+ new dataset…' })
  calls.length = 0
  await $.ui.input({ plugin: PLUGIN, key: 'newDataset', text: '   ' })
  expect(switchArgv(calls)).toBeUndefined()
  expect(await again.find({ type: 'Select', key: 'dataset' })).toBeDefined()

  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: '+ new dataset…' })
  expect(await again.find({ type: 'Input', key: 'newDataset' })).toBeDefined()
  await $.ui.press({ plugin: PLUGIN, key: 'cancelNew' })
  expect(switchArgv(calls)).toBeUndefined()
  expect(await again.find({ type: 'Select', key: 'dataset' })).toBeDefined()
  await again.unmount()
})

test('a name the switch script refuses is reported and the picker is back', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'switch-dataset.py': argv =>
      argv.includes('--list')
        ? ok(JSON.stringify(SWITCH_LIST))
        : ok(JSON.stringify({ error: "invalid dataset name 'my notes': cognee rejects spaces and dots (try 'my_notes')", code: 1 })),
  })
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: '+ new dataset…' })
  await $.ui.input({ plugin: PLUGIN, key: 'newDataset', text: 'my notes' })
  expect(toasts.some(t => t.includes("✕ Cognee · invalid dataset name 'my notes'") && t.includes("try 'my_notes'"))).toBe(true)
  expect(await ui.find({ type: 'Select', key: 'dataset' })).toBeDefined()
  await ui.unmount()
})

test('the row is the whole band when the engine draws nothing of its own, so no blank line', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  const drawn = (await ui.drawn()) as { type?: string; props?: { flexDirection?: string } }
  // The wire's engine band is an empty Text: it is left out, so the tree is
  // our one row, not a column with an empty row under it.
  expect(drawn.props?.flexDirection).toBe('row')
  await ui.unmount()
})

test('the first session on a machine gets the tour under the row, once', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  const store = fakeStore(on)
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: /The dataset name ↑ is a picker/ })).toBeDefined()
  expect(await ui.find({ type: 'Button', key: 'tourNext' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^cognee$/ })).toBeDefined()

  await $.ui.press({ plugin: PLUGIN, key: 'tourNext' })
  expect(await ui.find({ type: 'Text', text: /means memory is connected/ })).toBeDefined()
  await $.ui.press({ plugin: PLUGIN, key: 'tourNext' })
  expect(await ui.find({ type: 'Text', text: /Claude uses what Cognee recalls on every prompt/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /\/cognee-tour replays this tutorial/ })).toBeDefined()
  expect((await ui.find({ type: 'Button', key: 'tourNext' }))!.props.label).toBe('done')
  await $.ui.press({ plugin: PLUGIN, key: 'tourNext' })
  expect(await ui.find({ type: 'Button', key: 'tourNext' })).toBeUndefined()
  expect(toasts.some(t => t.includes('/cognee-tour replays it'))).toBe(true)
  await ui.unmount()

  const seen = store.get('tour') as { version: number; finished: boolean }
  expect(seen.version).toBe(1)
  expect(seen.finished).toBe(true)
})

const ASKING = () => ok(JSON.stringify({ ...SNAPSHOT, mode: 'cloud', ask_memory: true }))

test('cloud mode asks which memory to use before the tour, and "keep both" answers it', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, { 'cognee_statusline_render.py': ASKING, '_auto_memory.py': () => ok('both stay on\n') })
  fakeStore(on)
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: /Keep both, or use only Cognee/ })).toBeDefined()
  expect(await ui.find({ type: 'Button', key: 'tourNext' })).toBeUndefined()
  expect(argvOf(calls, '_auto_memory.py')).toBeUndefined()
  await $.ui.press({ plugin: PLUGIN, key: 'memoryBoth' })
  expect(argvOf(calls, '_auto_memory.py')!.slice(-2)).toEqual(['--choose', 'both'])
  expect(toasts.some(t => t.includes('both stay on'))).toBe(true)
  expect(await ui.find({ type: 'Button', key: 'memoryBoth' })).toBeUndefined()
  expect(await ui.find({ type: 'Button', key: 'tourNext' })).toBeDefined()
  await ui.unmount()
})

test('"only Cognee" that cannot be saved says so and asks again', async ($, on) => {
  const calls: Call[] = []
  const failed = { value: { ...ok('').value, exitCode: 1, stderr: 'settings.json is busy\n' } }
  wire(on, calls, { 'cognee_statusline_render.py': ASKING, '_auto_memory.py': () => failed })
  fakeStore(on)
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  await $.ui.press({ plugin: PLUGIN, key: 'memoryCognee' })
  expect(argvOf(calls, '_auto_memory.py')!.slice(-2)).toEqual(['--choose', 'cognee'])
  expect(toasts.some(t => t.includes('settings.json is busy'))).toBe(true)
  expect(await ui.find({ type: 'Button', key: 'memoryCognee' })).toBeDefined()
  await ui.unmount()
})

test('with the option on the row does not ask', { options: { disable_claude_memory: true } }, async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, { 'cognee_statusline_render.py': ASKING })
  fakeStore(on)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Button', key: 'memoryBoth' })).toBeUndefined()
  await ui.unmount()
})

test('skip ends the tour and it is not shown again', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  const store = fakeStore(on)
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  expect(await ui.find({ type: 'Button', key: 'tourSkip' })).toBeDefined()
  await $.ui.press({ plugin: PLUGIN, key: 'tourSkip' })
  expect(await ui.find({ type: 'Button', key: 'tourSkip' })).toBeUndefined()
  await ui.unmount()
  const seen = store.get('tour') as { version: number; finished: boolean }
  expect(seen.finished).toBe(false)
})

test('a machine that has seen this tour gets no hints', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  fakeStore(on, { tour: { version: 1, at: 1, finished: true } })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Button', key: 'tourNext' })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /^cognee$/ })).toBeDefined()
  await ui.unmount()
})

test('/cognee-tour replays it, and the tour row in /config turns it off', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  fakeStore(on, { tour: { version: 1, at: 1, finished: true } })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const answer = await $.command.run({ command: 'cognee-tour', args: '' })
  expect(answer.text).toContain('tour')
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: /The dataset name ↑ is a picker/ })).toBeDefined()
  await ui.unmount()
})

test('with the tour off a first session gets no hints', { options: { tour: false } }, async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  fakeStore(on)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Button', key: 'tourNext' })).toBeUndefined()
  await ui.unmount()
})

const FAIL_SNAPSHOT = { ...SNAPSHOT, state: 'fail', reason: 'incorrect_cognee_api_key', text: '✕ (incorrect_cognee_api_key) cognee: agent_sessions · local' }
const FIX_PROPS = { title: 'Fix memory', isFocused: true, bodyColumns: 100, placement: 'inline' as const, scroll: { offset: 0, bodyRows: 18 }, view: {} }

test('a red ✕ (reason) on the row has a see-fix button beside it that opens the guide', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, { 'cognee_statusline_render.py': () => ok(JSON.stringify(FAIL_SNAPSHOT)) })
  const opened: string[] = []
  on('ui.open', ($, e) => {
    opened.push(e.id)
    return { value: { isPlaced: true } }
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const band = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  // The verdict stays red text; the small button beside it is the press.
  const verdict = await band.find({ type: 'Text', text: /✕ \(incorrect_cognee_api_key\)/ })
  expect(verdict!.props.color).toBe('red')
  const button = await band.find({ type: 'Button', key: 'fix' })
  expect(button!.props.label).toBe('see fix')
  expect(button!.props.variant).toBe('secondary')
  await $.ui.press({ plugin: PLUGIN, key: 'fix' })
  expect(opened).toEqual(['cognee-fix'])
  await band.unmount()

  for (const surface of ['terminal', 'desktop'] as const) {
    const pane = await $.ui.mount({ plugin: PLUGIN, surface, component: 'Pane', requestId: 'cognee-fix', props: FIX_PROPS })
    expect(await pane.find({ type: 'Text', text: /rejected the plugin's API key/ })).toBeDefined()
    expect(await pane.find({ type: 'Markdown', text: /delete `~\/.cognee-plugin\/api_key.json`/ })).toBeDefined()
    expect(await pane.find({ type: 'Input', key: 'secret' })).toBeDefined()
    expect(await pane.find({ type: 'Button', key: 'doctor' })).toBeDefined()
    await pane.unmount()
  }
})

test('a late Windows Python failure alerts once and offers installation steps', async ($, on) => {
  let failed = false
  const clock = wire(on, [], {
    'cognee_statusline_render.py': () => ok(JSON.stringify(failed
      ? { ...FAIL_SNAPSHOT, reason: 'cognee_needs_python_3_14_11' }
      : { ...SNAPSHOT, state: '' })),
  })
  const alerts: string[] = []
  on('ui.toast', ($, e) => {
    alerts.push(e.text)
    return { value: undefined }
  })
  on('ui.open', () => ({ value: { isPlaced: true } }))
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  expect(alerts).toEqual([])
  failed = true
  for (let i = 0; i < 11; i += 1) await clock.advance(1000)
  expect(alerts.filter(t => t.includes('3.14.11') && t.includes('see fix'))).toHaveLength(1)
  const band = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await band.find({ type: 'Text', text: /needs Python 3\.14\.11\+/ })).toBeDefined()
  await $.ui.press({ plugin: PLUGIN, key: 'fix' })
  await band.unmount()
  for (const surface of ['terminal', 'desktop'] as const) {
    const pane = await $.ui.mount({ plugin: PLUGIN, surface, component: 'Pane', requestId: 'cognee-fix', props: FIX_PROPS })
    const link = await pane.find({ type: 'Link' })
    expect(link!.props.href).toBe('https://www.python.org/downloads/release/python-31411/#files')
    expect(await pane.find({ type: 'Markdown', text: /Windows installer .*64-bit/ })).toBeDefined()
    expect(await pane.find({ type: 'Markdown', text: /Add python.exe to PATH/ })).toBeDefined()
    expect(await pane.find({ type: 'Markdown', text: /Restart your computer/ })).toBeDefined()
    expect(await pane.find({ type: 'Markdown', text: /py -3\.14/ })).toBeDefined()
    expect(await pane.find({ type: 'Markdown', text: /takes a few minutes/ })).toBeDefined()
    expect(await pane.find({ type: 'Markdown', text: /uv python/ })).toBeUndefined()
    await pane.unmount()
  }
})

test('a healthy row has no fix button', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const band = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await band.find({ type: 'Button', key: 'fix' })).toBeUndefined()
  await band.unmount()
})

test('the fix pane runs the doctor and shows its report', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'cognee_statusline_render.py': () => ok(JSON.stringify({ ...FAIL_SNAPSHOT, reason: 'unreachable' })),
    'doctor.py': () => ok('Mode: Local\nServer: http://localhost:8011\nHealth: unreachable\n'),
  })
  on('ui.open', () => ({ value: { isPlaced: true } }))
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const band = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  await $.ui.press({ plugin: PLUGIN, key: 'fix' })
  await band.unmount()

  const pane = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', component: 'Pane', requestId: 'cognee-fix', props: FIX_PROPS })
  expect(await pane.find({ type: 'Text', text: /cannot be reached/ })).toBeDefined()
  // No key field for a reason no single value fixes.
  expect(await pane.find({ type: 'Input', key: 'secret' })).toBeUndefined()
  await $.ui.press({ plugin: PLUGIN, key: 'doctor' })
  expect(argvOf(calls, 'doctor.py')).toBeDefined()
  expect(await pane.find({ type: 'Code', text: /Health: unreachable/ })).toBeDefined()
  await pane.unmount()
})

test('a key pasted into the fix pane is appended to ~/.cognee/.env', async ($, on) => {
  const calls: Call[] = []
  const writes: Write[] = []
  wire(on, calls, { 'cognee_statusline_render.py': () => ok(JSON.stringify(FAIL_SNAPSHOT)) }, writes)
  on('ui.open', () => ({ value: { isPlaced: true } }))
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const band = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  await $.ui.press({ plugin: PLUGIN, key: 'fix' })
  await band.unmount()

  const pane = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', component: 'Pane', requestId: 'cognee-fix', props: FIX_PROPS })
  calls.length = 0
  await $.ui.input({ plugin: PLUGIN, key: 'secret', text: '  ck_live_123  ' })
  // The plugin's env-file module writes it, where the hooks read (COGNEE_ENV_FILE
  // honoured) and owner-only; the value goes on stdin, never on the command line.
  const append = calls.find(c => argvOf([c], '_env_file.py'))
  expect(append).toBeDefined()
  expect(argsAfter(append!.argv, '_env_file.py')).toEqual(['--append', 'COGNEE_API_KEY'])
  expect(append!.stdin).toBe('ck_live_123')
  expect(writes.find(w => w.path.endsWith('/.env'))).toBeUndefined()
  expect(await pane.find({ type: 'Text', text: /COGNEE_API_KEY saved to \/home\/tester\/.cognee\/.env/ })).toBeDefined()
  await pane.unmount()
})

test('a switch that runs past its time is stopped once, not started over under another interpreter', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'switch-dataset.py': argv =>
      argv.includes('--list')
        ? ok(JSON.stringify(SWITCH_LIST))
        : // The engine rejects a call whose child outlasts its time; the kit's bottom refuses it the same way.
          { deny: 'process timed out after 600000 ms' },
  })
  const toasts: string[] = []
  on('ui.toast', ($, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'demo' })
  await ui.unmount()

  // One attempt: the script ran, so no second interpreter is tried.
  const attempts = calls.filter(c => argvOf([c], 'switch-dataset.py') && !c.argv.includes('--list'))
  expect(attempts.length).toBe(1)
  expect(toasts.some(t => t.includes('ran past') && t.includes('stopped'))).toBe(true)
  expect(toasts.some(t => t.includes('no python interpreter'))).toBe(false)
})

test('a missing interpreter still moves on to the next candidate', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'cognee_statusline_render.py': argv => (argv[0] === 'python3' ? { deny: 'spawn python3 ENOENT' } : ok(JSON.stringify(SNAPSHOT))),
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  // The snapshot landed through the second interpreter: the mode is drawn.
  expect(await ui.find({ type: 'Text', text: /local/ })).toBeDefined()
  await ui.unmount()
  const interpreters = calls.filter(c => argvOf([c], 'cognee_statusline_render.py')).map(c => c.argv[0])
  expect(interpreters.slice(0, 2)).toEqual(['python3', 'python'])
})

const STORE_ALIAS = { value: { ...ok('').value, exitCode: 9009, stderr: 'Python was not found; run without arguments to install from the Microsoft Store' } }

test('a Store alias for python3 does not hide a working python on PATH', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'cognee_statusline_render.py': argv => argv[0] === 'python3' ? STORE_ALIAS : ok(JSON.stringify(SNAPSHOT)),
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const interpreters = calls.filter(c => argvOf([c], 'cognee_statusline_render.py')).map(c => c.argv[0])
  expect(interpreters.slice(0, 2)).toEqual(['python3', 'python'])
})

test('Claude Code offers Windows setup even when Python cannot run', async ($, on) => {
  const clock = wire(on, [], {
    'cognee_statusline_render.py': argv => argv[0] === 'py' ? { deny: 'spawn py ENOENT' } : STORE_ALIAS,
  })
  const alerts: string[] = []
  on('ui.toast', ($, e) => {
    alerts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  for (let i = 0; i < 11; i += 1) await clock.advance(1000)
  expect(alerts.filter(t => t.includes('see fix'))).toHaveLength(1)
  const band = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  expect(await band.find({ type: 'Button', key: 'fix' })).toBeDefined()
  await band.unmount()
})

test('a Python that fails to start for another reason is not reported as missing', async ($, on) => {
  // A security tool blocking the process is not a missing interpreter: no Windows setup steps.
  const clock = wire(on, [], {
    'cognee_statusline_render.py': () => ({ deny: 'blocked by an endpoint security policy' }),
  })
  const alerts: string[] = []
  on('ui.toast', ($, e) => {
    alerts.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  for (let i = 0; i < 11; i += 1) await clock.advance(1000)
  expect(alerts.filter(t => t.includes('needs Python'))).toEqual([])
  const band = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await band.find({ type: 'Text', text: /needs Python/ })).toBeUndefined()
  await band.unmount()
})

test('a remember call cut off by its timeout is reported as outcome unknown, never as not stored', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    // The engine rejects a call whose child outlasts its time; the kit's bottom refuses it the same way.
    'cognee_remember.py': () => ({ deny: 'process timed out after 150000 ms' }),
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  const shown = resultText(await $.tool.call({ tool: `mcp__${PLUGIN}__remember`, content: 'keep this' }))
  expect(shown.isError).toBe(true)
  expect(shown.text).toContain('may have landed')
  expect(shown.text).toContain('do not resubmit')
  expect(shown.text).not.toContain('nothing was stored')
})

test('a definitive failure ends the warm-up: the renderer is not retaken every few seconds', async ($, on) => {
  const calls: Call[] = []
  let renders = 0
  const clock = wire(on, calls, {
    'cognee_statusline_render.py': () => {
      renders += 1
      return ok(JSON.stringify(FAIL_SNAPSHOT))
    },
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const after = renders
  for (let i = 0; i < 30; i += 1) await clock.advance(1000)
  expect(renders).toBe(after)
})

test('three renderer failures pause the snapshot for a minute, not for the session', async ($, on) => {
  const calls: Call[] = []
  let renders = 0
  const clock = wire(on, calls, {
    'cognee_statusline_render.py': () => {
      renders += 1
      return { value: { exitCode: 1, stdout: '', stderr: 'boom', isStdoutTruncated: false, isStderrTruncated: false } }
    },
  })
  on('prompt.submit', ($, e) => ({ text: e.text }))
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  // Warm-up retries land the third failure within the first 15 s; then nothing until the minute is up.
  for (let i = 0; i < 20; i += 1) await clock.advance(1000)
  const paused = renders
  expect(paused).toBeGreaterThanOrEqual(3)
  for (let i = 0; i < 20; i += 1) await clock.advance(1000)
  expect(renders).toBe(paused)
  await clock.advance(61_000)
  await $.prompt.submit({ text: 'another prompt after the pause' })
  await clock.advance(1100)
  expect(renders).toBeGreaterThan(paused)
})

test('the row keeps checking after start until the connection marker lands', async ($, on) => {
  const calls: Call[] = []
  let renders = 0
  const clock = wire(on, calls, {
    // The first snapshot comes before the SessionStart hook wrote its marker.
    'cognee_statusline_render.py': () => {
      renders += 1
      return ok(JSON.stringify(renders < 3 ? { ...SNAPSHOT, state: '' } : SNAPSHOT))
    },
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  // Not confirmed yet: the row says it is connecting rather than sitting blank.
  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: /connecting…/ })).toBeDefined()
  await ui.unmount()

  // Ten seconds on, the snapshot was retaken and the marker is there.
  for (let i = 0; i < 11; i += 1) await clock.advance(1000)
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: /●/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /○/ })).toBeUndefined()
  await ui.unmount()
  expect(renders).toBeGreaterThanOrEqual(3)
})

test('credits read green on the row, red once exhausted', async ($, on) => {
  const calls: Call[] = []
  let exhausted = false
  wire(on, calls, {
    'cognee_statusline_render.py': () =>
      ok(JSON.stringify({ ...SNAPSHOT, mode: 'cloud', credits: exhausted ? 'credits: -$0.40' : 'credits: $4,990.93', credits_exhausted: exhausted })),
  })
  on('prompt.submit', ($, e) => ({ text: e.text }))
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })

  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  const balance = await ui.find({ type: 'Text', text: /credits: \$4,990.93/ })
  expect(balance!.props.color).toBe('green')
  await ui.unmount()

  exhausted = true
  await $.prompt.submit({ text: 'another prompt refreshes the snapshot' })
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  expect((await ui.find({ type: 'Text', text: /credits: -\$0.40/ }))!.props.color).toBe('red')
  await ui.unmount()
})

test('the row says whether the code index is on, and drops it when the row is too narrow', async ($, on) => {
  const calls: Call[] = []
  let index = 'not indexed'
  wire(on, calls, {
    'cognee_statusline_render.py': () => ok(JSON.stringify({ ...SNAPSHOT, code_index: index })),
  })
  on('prompt.submit', ($, e) => ({ text: e.text }))
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: / · not indexed$/ })).toBeDefined()
  await ui.unmount()

  index = 'code index on'
  await $.prompt.submit({ text: 'another prompt refreshes the snapshot' })
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: / · code index on$/ })).toBeDefined()
  await ui.unmount()

  // Too narrow for everything: the index goes, the wordmark and the mode stay.
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND, props: { ...BAND.props, bodyColumns: 30 } })
  expect(await ui.find({ type: 'Text', text: /code index/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /^cognee$/ })).toBeDefined()
  await ui.unmount()

  index = ''
  await $.prompt.submit({ text: 'outside a repository' })
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: /code index|not indexed/ })).toBeUndefined()
  await ui.unmount()
})

test('the row says which reviewer is working and which has returned, while a review runs', async ($, on) => {
  const calls: Call[] = []
  let review = 'review: behaviour working, cross-system returned'
  wire(on, calls, {
    'cognee_statusline_render.py': () => ok(JSON.stringify({ ...SNAPSHOT, code_index: 'code index on', review })),
  })
  on('prompt.submit', ($, e) => ({ text: e.text }))
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: / · review: behaviour working, cross-system returned$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: / · code index on$/ })).toBeDefined()
  await ui.unmount()

  // Too narrow for everything: the review goes with the code index.
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND, props: { ...BAND.props, bodyColumns: 30 } })
  expect(await ui.find({ type: 'Text', text: /review:/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /^cognee$/ })).toBeDefined()
  await ui.unmount()

  review = ''
  await $.prompt.submit({ text: 'the review is over' })
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: /review:/ })).toBeUndefined()
  await ui.unmount()
})

test('out of credits, the row links to billing where the text line prints the URL', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'cognee_statusline_render.py': () =>
      ok(
        JSON.stringify({
          ...SNAPSHOT,
          mode: 'cloud',
          credits: 'credits: -$0.40 · top up: https://platform.cognee.ai/billing',
          credits_exhausted: true,
          billing_url: 'https://platform.cognee.ai/billing',
        }),
      ),
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  for (const surface of ['desktop', 'terminal'] as const) {
    const ui = await $.ui.mount({ plugin: PLUGIN, surface, ...BAND })
    const link = await ui.find({ type: 'Link' })
    expect(link).toBeDefined()
    expect(link!.props.href).toBe('https://platform.cognee.ai/billing')
    expect(link!.props.label).toBe('top up')
    // The URL itself is not repeated as text beside the link.
    expect(await ui.find({ type: 'Text', text: /platform.cognee.ai/ })).toBeUndefined()
    await ui.unmount()
  }
})

test('a session that reports no surface at start (the Desktop app) has its list when the band is first drawn', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: null, isInteractive: true })
  expect(argvOf(calls, 'switch-dataset.py')).toContain('--list')

  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  expect(await ui.find({ type: 'Select', key: 'dataset' })).toBeDefined()
  await ui.unmount()
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  await ui.unmount()
  // Drawn again, the band does not list again.
  expect(listCalls(calls).length).toBe(1)
})

test('in a terminal the band is the whole status row, the dataset name a picker', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  // The first draw starts the listing (which lands before the mount settles).
  expect(await ui.find({ type: 'Text', text: /^cognee$/ })).toBeDefined()
  await ui.unmount()
  expect(argvOf(calls, 'switch-dataset.py')).toContain('--list')

  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  // The picker from the start: the engine shows it compact until a click
  // gives it the focus. It sits in a keyed Box, the scope of its hover
  // highlight (a Select has none of its own).
  expect(await ui.find({ type: 'Button', key: 'dataset' })).toBeUndefined()
  expect((await ui.find({ type: 'Box', key: 'datasetHover' }))?.children[0]?.props.key).toBe('dataset')
  expect(await ui.find({ type: 'Text', text: /local/ })).toBeDefined()

  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect(picker).toBeDefined()
  expect(picker!.props.value).toBe('agent_sessions')
  expect(picker!.props.autoFocus).toBe(true)

  calls.length = 0
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'demo' })
  expect(argsAfter(argvOf(calls, 'switch-dataset.py')!, 'switch-dataset.py')).toEqual(['demo', '--json', '--session-key', SESSION])
  await ui.unmount()
})

test('a terminal session is marked so the settings status line stays quiet for it', async ($, on) => {
  const calls: Call[] = []
  const writes: Write[] = []
  wire(on, calls, {}, writes)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const marker = writes.find(w => w.path === `${HOME}/.cognee-plugin/claude-code/band/${SESSION}.json`)
  expect(marker).toBeDefined()
  expect(JSON.parse(marker!.text).session_id).toBe(SESSION)
})

test('with the band off no session is marked: the settings status line stays', { options: { band: false } }, async ($, on) => {
  const calls: Call[] = []
  const writes: Write[] = []
  wire(on, calls, {}, writes)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  expect(writes).toEqual([])
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: /cognee/ })).toBeUndefined()
  await ui.unmount()
})

test('the listing starts once the SessionStart hook has run, which writes the record it reads', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const hookAt = calls.findIndex(c => c.argv[0] === HOOK_RAN)
  const listAt = calls.findIndex(c => c.argv.some(a => a.endsWith('/scripts/switch-dataset.py')))
  expect(hookAt).toBeGreaterThanOrEqual(0)
  expect(listAt).toBeGreaterThan(hookAt)
  expect(listCalls(calls).length).toBe(1)
})

test('the picker is there before the datasets are listed, offering only a loading entry', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, { 'switch-dataset.py': () => ok(JSON.stringify({ error: 'no launch record found', code: 2 })) })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })

  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  expect(await ui.find({ type: 'Text', text: /^cognee$/ })).toBeDefined()
  const picker = (await ui.find({ type: 'Select', key: 'dataset' })) as any
  expect(picker).toBeDefined()
  expect(picker.props.value).toBe('agent_sessions')
  expect(picker.props.options.map((o: { label: string }) => o.label)).toEqual(['agent_sessions', 'loading datasets…'])
  // Picking either entry switches nothing.
  const before = calls.filter(c => c.argv.some(a => a.endsWith('/scripts/switch-dataset.py'))).length
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'loading datasets…' })
  await $.ui.select({ plugin: PLUGIN, key: 'dataset', value: 'agent_sessions' })
  expect(calls.filter(c => c.argv.some(a => a.endsWith('/scripts/switch-dataset.py'))).length).toBe(before)
  await ui.unmount()
})

test('a listing that finds no launch record yet is tried again, and the picker appears', async ($, on) => {
  const calls: Call[] = []
  let answers = 0
  const clock = wire(on, calls, {
    'switch-dataset.py': () => {
      answers += 1
      // The record is there from the second try on.
      return answers < 2 ? ok(JSON.stringify({ error: 'no launch record found (not_found)', code: 2 })) : ok(JSON.stringify(SWITCH_LIST))
    },
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  expect(listCalls(calls).length).toBe(1)

  const labels = async (ui: any) =>
    ((await ui.find({ type: 'Select', key: 'dataset' })) as any)?.props.options.map((o: { label: string }) => o.label) ?? []
  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await labels(ui)).toContain('loading datasets…')
  await ui.unmount()
  // The first retry comes five seconds after the failure, on the poll.
  for (let i = 0; i < 7; i += 1) await clock.advance(1000)
  expect(listCalls(calls).length).toBe(2)
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await labels(ui)).not.toContain('loading datasets…')
  expect((await labels(ui)).length).toBeGreaterThan(2)
  await ui.unmount()
  // Listed: no more tries.
  for (let i = 0; i < 30; i += 1) await clock.advance(1000)
  expect(listCalls(calls).length).toBe(2)
})

test('a listing that keeps failing stops after its attempts, until the next prompt or /cognee-dataset', async ($, on) => {
  const calls: Call[] = []
  const clock = wire(on, calls, { 'switch-dataset.py': () => ok(JSON.stringify({ error: 'GET /api/v1/datasets failed (HTTP 503)', code: 1 })) })
  on('prompt.submit', ($, e) => ({ text: e.text }))
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  // The wait grows: 5 s, 10 s, 15 s, 20 s. Four tries fit the poll's window
  // after session start (at 0, 5, 15 and 30 s); the fifth comes at the prompt.
  for (let i = 0; i < 120; i += 1) await clock.advance(1000)
  expect(listCalls(calls).length).toBe(4)
  await $.prompt.submit({ text: 'hello' })
  for (let i = 0; i < 120; i += 1) await clock.advance(1000)
  expect(listCalls(calls).length).toBe(5)
  // The attempts are spent: the next prompt starts them over (four more in
  // its window, as after session start), and /cognee-dataset does too.
  await $.prompt.submit({ text: 'again' })
  for (let i = 0; i < 120; i += 1) await clock.advance(1000)
  expect(listCalls(calls).length).toBe(9)
  const answer = await $.command.run({ command: 'cognee-dataset', args: '' })
  expect(answer.text).toContain('no datasets listed')
  expect(listCalls(calls).length).toBe(10)
})

test('a listing waits for a boot the hook handed to its worker instead of spending its attempts on it', async ($, on) => {
  const calls: Call[] = []
  let up = false
  let markerText = ''
  const clock = wire(
    on,
    calls,
    { 'switch-dataset.py': () => (up ? ok(JSON.stringify(SWITCH_LIST)) : ok(JSON.stringify({ error: 'GET /api/v1/datasets failed (connection refused)', code: 1 }))) },
    [],
    undefined,
    undefined,
    path => (path.endsWith(`/phase/${SESSION}.json`) ? markerText : undefined),
  )
  const began = clock.now() / 1000
  // What the worker's heartbeat does: the phase stays fresh while it boots.
  const touch = () => {
    markerText = JSON.stringify({
      session_key: SESSION,
      active: { phase: 'setting_up', detail: 'starting memory server', started_at: began, updated_at: clock.now() / 1000 },
      results: {},
    })
  }
  touch()
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  // Four minutes of boot, well past where five tries would have run out: no
  // listing is run against a server that is not listening.
  for (let s = 1; s <= 240; s += 1) {
    await clock.advance(1000)
    if (s % 15 === 0) touch()
  }
  expect(listCalls(calls).length).toBe(0)
  // The worker registered the session and ended the phase: the poll tick
  // that sees the phase end lists at once (it is also the poll's last tick),
  // and the picker appears.
  up = true
  markerText = JSON.stringify({ session_key: SESSION, active: null, results: { ready: { at: clock.now() / 1000, ok: true } } })
  await clock.advance(1000)
  expect(listCalls(calls).length).toBe(1)
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Select', key: 'dataset' })).toBeDefined()
  await ui.unmount()
})

test('a listing that times out keeps the list the row had', async ($, on) => {
  const calls: Call[] = []
  let slow = false
  let dataset = 'agent_sessions'
  wire(on, calls, {
    'cognee_statusline_render.py': () => ok(JSON.stringify({ ...SNAPSHOT, dataset })),
    'switch-dataset.py': argv => {
      if (!argv.includes('--list')) {
        dataset = 'demo'
        return ok(JSON.stringify({ switched: true, dataset: 'demo', session_id: 'c2', previous: { dataset: 'agent_sessions', synced: true } }))
      }
      if (slow) throw new Error('process timed out after 45000ms')
      return ok(JSON.stringify(SWITCH_LIST))
    },
  })
  on('ui.toast', () => ({ value: undefined }))
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  expect(await ui.find({ type: 'Select', key: 'dataset' })).toBeDefined()
  await ui.unmount()

  // The listing after the switch runs past its time: the picker stays, and
  // it names the dataset the switch landed on, not the one the stale rows
  // still mark current.
  slow = true
  await $.command.run({ command: 'cognee-dataset', args: 'demo' })
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect(picker).toBeDefined()
  expect((picker!.props.options as { value: string }[]).map(o => o.value)).toContain('demo')
  expect(picker!.props.value).toBe('demo')
  await ui.unmount()
})

test('a switch from a shell whose relist fails still shows the new dataset on the row', async ($, on) => {
  const calls: Call[] = []
  // The skill's shell switch moved the launch record; the renderer reads it,
  // but the server's listing times out from then on.
  let dataset = 'agent_sessions'
  let slow = false
  wire(on, calls, {
    'cognee_statusline_render.py': () => ok(JSON.stringify({ ...SNAPSHOT, dataset })),
    'switch-dataset.py': () => {
      if (slow) throw new Error('process timed out after 45000ms')
      return ok(JSON.stringify(SWITCH_LIST))
    },
  })
  on('prompt.submit', ($, e) => ({ text: e.text }))
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  await $.command.run({ command: 'cognee-dataset', args: '' })

  dataset = 'demo'
  slow = true
  await $.prompt.submit({ text: 'next' })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect(picker).toBeDefined()
  expect(picker!.props.value).toBe('demo')
  await ui.unmount()
})

test('the active dataset heads the picker when the writable list lacks it', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls, {
    'switch-dataset.py': () =>
      ok(JSON.stringify({ ...SWITCH_LIST, current: 'agent_sessions', datasets: [{ name: 'demo', id: 'd2', writable: true, current: false }] })),
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'desktop', ...BAND })
  const picker = await ui.find({ type: 'Select', key: 'dataset' })
  expect(picker).toBeDefined()
  expect(picker!.props.value).toBe('agent_sessions')
  expect((picker!.props.options as { value: string }[]).map(o => o.value)).toEqual(['auto (best-matching dataset)', 'agent_sessions', 'demo', '+ new dataset…'])
  await ui.unmount()
})

test('a narrow band drops the balance, then the activity, and never splits a segment', async ($, on) => {
  const calls: Call[] = []
  let exhausted = false
  wire(on, calls, {
    'cognee_statusline_render.py': () =>
      ok(JSON.stringify({ ...SNAPSHOT, credits: 'credits: $9.76', credits_exhausted: exhausted, update: '' })),
  })
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

  // Wide: everything. "● cognee " + "agent_sessions ▾" + " · local" is 33 cells.
  let ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Text', text: /credits: \$9.76/ })).toBeDefined()
  await ui.unmount()

  // 45 cells: the balance goes too; the badge, the dataset and the mode stay.
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND, props: { ...BAND.props, bodyColumns: 45 } })
  expect(await ui.find({ type: 'Text', text: /credits/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /^cognee$/ })).toBeDefined()
  expect(await ui.find({ type: 'Select', key: 'dataset' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /local/ })).toBeDefined()
  await ui.unmount()

  // An exhausted balance is something to act on: it stays at any width.
  exhausted = true
  await $.prompt.submit({ text: 'x' }).catch(() => undefined)
  await $.command.run({ command: 'cognee-dataset', args: 'demo' })
  ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND, props: { ...BAND.props, bodyColumns: 45 } })
  const balance = await ui.find({ type: 'Text', text: /credits: \$9.76/ })
  expect(balance).toBeDefined()
  expect(balance!.props.color).toBe('red')
  await ui.unmount()
})

test('the row wraps by whole segments: each segment is a box that does not shrink', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND })
  const row = await ui.find({ type: 'Box', text: /cognee/ })
  expect(row).toBeDefined()
  expect(row!.props.flexWrap).toBe('wrap')
  const children = row!.children as { type: string; props: { flexShrink?: number } }[]
  expect(children.length).toBeGreaterThanOrEqual(3)
  for (const child of children) {
    expect(child.type).toBe('Box')
    expect(child.props.flexShrink).toBe(0)
  }
  await ui.unmount()
})

test('the tour hint wraps as a paragraph beside buttons that keep their cells', async ($, on) => {
  const calls: Call[] = []
  wire(on, calls)
  fakeStore(on)
  await $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ plugin: PLUGIN, surface: 'terminal', ...BAND, props: { ...BAND.props, bodyColumns: 60 } })
  const hint = await ui.find({ type: 'Text', text: /The dataset name ↑ is a picker/ })
  expect(hint).toBeDefined()
  expect(hint!.props.wrap).toBe('wrap')
  expect(await ui.find({ type: 'Button', key: 'tourNext' })).toBeDefined()
  expect(await ui.find({ type: 'Button', key: 'tourSkip' })).toBeDefined()
  await ui.unmount()
})
