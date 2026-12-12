import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StudioPage, jobStatus } from './Studio'
import { tokenize } from './highlight'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })
// These tests cover the M21-M22.1 workflow, which M23 keeps as Advanced mode.
beforeEach(() => { window.sessionStorage.setItem('perfpilot-studio-mode', 'advanced') })

const caps = (live: boolean, custom: boolean) => ({ profile: live, live, repo_check: custom, index_check: custom, scripted: false })
const REPOS = [
  { id: 'sympy-26063', kind: 'registered', title: 'SymPy: symbolic matrix solving', task: 'sympy__sympy-26063', repository: 'sympy/sympy', revision: '9'.repeat(40), capabilities: caps(true, false), limitations: [], config_error: null },
  { id: 'tabulate', kind: 'custom', title: 'python-tabulate', task: 'tabulate-format', repository: 'astanin/python-tabulate', revision: '3'.repeat(40), config: 'examples/custom/tabulate/perfpilot.toml', config_sha256: 'c'.repeat(64), capabilities: caps(true, true), limitations: [], config_error: null },
  { id: 'sqlparse', kind: 'custom', title: 'sqlparse', task: 'sqlparse-format', repository: 'andialbrecht/sqlparse', revision: '0'.repeat(40), config: 'examples/custom/sqlparse/perfpilot.toml', config_sha256: 'd'.repeat(64), capabilities: caps(true, true), limitations: [], config_error: null },
  { id: 'sympy-26710', kind: 'registered', title: 'SymPy: recorded evaluation task', task: 'sympy__sympy-26710', repository: 'sympy/sympy', revision: '1'.repeat(40), capabilities: caps(false, false), limitations: ['Recorded evaluation only.'], config_error: null },
]
const ID = 'a'.repeat(32)
const LOCAL: object[] = []

function server(calls: { path: string; body?: unknown }[], state = { approved: false }) {
  const reply = (value: object) => ({ ok: true, json: async () => value })
  const job = (kind: string, repository: string, result: object, jobState = 'succeeded', exit = 0) =>
    ({ id: `${kind}-${repository}`, kind, label: kind, state: jobState, mode: 'check', task: null, repository, exit_code: exit, last_seq: 0, result })
  return vi.fn(async (raw: string, init?: RequestInit) => {
    const path = String(raw)
    calls.push({ path, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    const rid = /repositories\/([a-z0-9-]+)\//.exec(path)?.[1] ?? ''
    if (path.endsWith('/health')) return reply({ mode: 'local_operator' })
    if (path.endsWith('/session')) return reply({ csrf: 'csrf' })
    if (path.endsWith('/catalog')) return reply({
      providers: [{ id: 'gemini', label: 'Gemini' }, { id: 'superlinked', label: 'Superlinked' }],
      contracts: [{ id: 'deepseek-v4.1-flash-high', provider: 'superlinked', model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017', reasoning: 'high' }],
      policies: [{ id: 'm18', label: 'M18 default' }, { id: 'm19', label: 'M19' }],
      budgets: { llm_run_usd: { default: 2, max: 10 } }, credentials_present: { superlinked: true, gemini: true },
    })
    if (path.endsWith('/repositories')) return reply({ items: REPOS })
    if (path.endsWith('/studio/local')) return reply({ schema_version: 1, directory: 'repositories/', items: LOCAL })
    if (path.endsWith('/jobs')) return reply({ items: [] })
    if (path.endsWith('/files')) return reply({ files: [
      { role: 'environment', title: 'Dockerfile', language: 'dockerfile', source: `examples/custom/${rid}/Dockerfile`, note: '', available: true, content: `FROM python:3.12-slim\n# ${rid} image\n`, sha256: 'e'.repeat(64) },
      { role: 'workload', title: 'Trusted workload', language: 'python', source: 'w.py', note: '', available: true, content: 'def workload():\n    return "<b>x</b>"\n', sha256: 'f'.repeat(64) },
      { role: 'config', title: 'perfpilot.toml', language: 'toml', source: 'c', note: '', available: true, content: '[task]\nid = "x"\n', sha256: '1'.repeat(64) },
      { role: 'tests', title: 'Correctness test selection', language: 'text', source: 't', note: '', available: true, content: 'tests/test_a.py\n', sha256: '2'.repeat(64) },
    ] })
    if (path.endsWith('/readiness')) return reply({ repository: 'r', revision: 'rev', image_reference: `img/${rid}`, pinned_image_id: 'sha256:' + '5'.repeat(64), local_image_id: 'sha256:' + '5'.repeat(64), image_created: null, image_ready: true, problems: [], commands: [], pinning: 'config image.id' })
    if (path.endsWith('/check')) return reply(job('repo_check', rid, { config_sha256: REPOS.find(r => r.id === rid)?.config_sha256, problems: [], preparation: { verify: true, profile: true, snapshot: true } }))
    if (path.endsWith('/index-check')) return reply(job('index_check', rid, { index_id: '7'.repeat(64), chunks: 120, cache_hits: 120, cache_misses: 0 }))
    if (path.endsWith('/preflight')) return reply({ id: 'pre', kind: 'preflight', label: 'Free live preflight', state: 'refused', mode: 'preflight', task: null, repository: 'tabulate', exit_code: 5, last_seq: 0, result: { approval_request: { authorization_id: ID } } })
    if (path.includes(`/authorizations/${ID}/approve`)) { state.approved = true; return reply({ status: 'approved' }) }
    if (path.includes(`/authorizations/${ID}`)) return reply({
      authorization_id: ID, repository_id: 'tabulate', status: state.approved ? 'approved' : 'pending_operator_approval', consumed: false,
      sha256: 'b'.repeat(64), confirmation_phrase: 'approve aaaaaaaa', task: 'tabulate-format', repository: 'astanin/python-tabulate', revision: '3'.repeat(40),
      provider: 'superlinked', model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017', reasoning: 'high', investigation_policy: 'm19', stale: [],
      retrieval: { index_id: '7'.repeat(64), chunks: 120, expected_new_embeddings: 0 }, identity: { original_image_id: 'sha256:' + '5'.repeat(64), config_sha256: 'c'.repeat(64) },
      limits: { maximum_new_spend_usd: 2.25, llm_run_usd: 2, max_retrieval_reservation_usd: 0.25, max_model_requests: 20, max_searches: 40 },
    })
    if (path.endsWith('/runs')) return reply({ id: 'live', kind: 'run', label: 'Live autonomous run: tabulate-format', state: 'running', mode: 'live', task: 'tabulate-format', repository: 'tabulate', exit_code: null, last_seq: 0, result: null })
    if (/\/jobs\/[a-z0-9-]+$/.test(path)) return reply({ id: path.split('/').pop(), kind: 'x', label: 'x', state: 'succeeded', mode: 'x', task: null, repository: null, exit_code: 0, last_seq: 0, result: null })
    throw new Error(`Unexpected request: ${path}`)
  })
}

function mount() {
  vi.stubGlobal('EventSource', class { close() {} })
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><StudioPage /></QueryClientProvider>)
}
const cont = () => screen.getByRole('button', { name: 'Continue' })

test('guided workflow gates each step on real readiness and binds approval to the repository', async () => {
  const calls: { path: string; body?: unknown }[] = []
  vi.stubGlobal('fetch', server(calls))
  mount()
  await screen.findByRole('radio', { name: /python-tabulate/ })
  expect(cont().hasAttribute('disabled')).toBe(true)
  expect(screen.getByRole('radio', { name: /SymPy: recorded evaluation task/ }).textContent).toContain('recorded evaluation only')
  fireEvent.click(screen.getByRole('radio', { name: /python-tabulate/ }))
  fireEvent.click(cont())
  // Step 2: preparation files with highlighting, rendered as text (no injected markup).
  const docker = await screen.findByLabelText('Dockerfile contents')
  expect(within(docker).getByText('FROM').className).toBe('tok-keyword')
  fireEvent.click(screen.getByRole('tab', { name: 'Trusted workload' }))
  expect(screen.getByLabelText('Trusted workload contents').querySelector('b')).toBeNull()
  fireEvent.click(cont())
  // Step 3: reuse plus a passing repository check are both required.
  await screen.findByRole('button', { name: 'Reuse prepared image' })
  expect(cont().hasAttribute('disabled')).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: 'Reuse prepared image' }))
  expect(cont().hasAttribute('disabled')).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: 'Run repository check' }))
  await waitFor(() => expect(cont().hasAttribute('disabled')).toBe(false))
  fireEvent.click(cont())
  // Step 4: live optimization is blocked until the free index check confirms 0 missing.
  fireEvent.click(await screen.findByRole('button', { name: 'Run free index readiness check' }))
  await screen.findByText(/120 of 120 embeddings cached, 0 missing/)
  fireEvent.click(cont())
  // Step 5: Superlinked DeepSeek V4.1 Flash high is the preselected contract.
  expect((screen.getByLabelText('Model contract') as HTMLSelectElement).value).toBe('deepseek-v4.1-flash-high')
  expect(screen.getByRole('option', { name: /DeepSeek-V4.1-Flash-1017 \(high\)/ })).toBeTruthy()
  fireEvent.click(cont())
  // Step 6: preflight, typed approval and start all carry the repository id.
  fireEvent.click(screen.getByRole('button', { name: 'Run free preflight' }))
  await screen.findByText('$2.25')
  const head = screen.getByRole('region', { name: 'Current job' }).querySelector('.studio-job-head')!.textContent ?? ''
  expect(head).toContain('Awaiting operator approval')
  expect(head).toContain('CLI exit 5: approval required')
  expect(head).toContain(`manifest ${ID}`)
  expect(head).not.toMatch(/refused/)
  const preflight = calls.find(c => c.path.endsWith('/preflight'))
  expect(preflight?.body).toEqual({ config_id: 'tabulate', provider: 'superlinked', policy: 'm19', contract_id: 'deepseek-v4.1-flash-high', llm_run_usd: 2 })
  expect(calls.some(c => c.path.endsWith(`/authorizations/${ID}?repository=tabulate`))).toBe(true)
  expect(screen.getByRole('button', { name: 'Approve this manifest' }).hasAttribute('disabled')).toBe(true)
  fireEvent.change(screen.getByLabelText(/Type approve aaaaaaaa to approve/), { target: { value: 'approve aaaaaaaa' } })
  fireEvent.click(screen.getByRole('button', { name: 'Approve this manifest' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Start approved live run' }))
  await screen.findByText(/Live autonomous run: tabulate-format/)
  expect(calls.find(c => c.path.endsWith('/approve'))?.body).toEqual({ sha256: 'b'.repeat(64), confirm: 'approve aaaaaaaa', repository: 'tabulate' })
  expect(calls.find(c => c.path.endsWith('/runs'))?.body).toEqual({ authorization_id: ID, repository: 'tabulate' })
})

test('changing the configuration after preflight marks the manifest stale', async () => {
  vi.stubGlobal('fetch', server([]))
  mount()
  fireEvent.click(await screen.findByRole('radio', { name: /python-tabulate/ }))
  fireEvent.click(cont()); await screen.findByLabelText('Dockerfile contents'); fireEvent.click(cont())
  fireEvent.click(await screen.findByRole('button', { name: 'Reuse prepared image' }))
  fireEvent.click(screen.getByRole('button', { name: 'Run repository check' }))
  await waitFor(() => expect(cont().hasAttribute('disabled')).toBe(false)); fireEvent.click(cont())
  fireEvent.click(await screen.findByRole('button', { name: 'Run free index readiness check' }))
  await screen.findByText(/0 missing/); fireEvent.click(cont()); fireEvent.click(cont())
  fireEvent.click(screen.getByRole('button', { name: 'Run free preflight' }))
  await screen.findByText('$2.25')
  fireEvent.click(screen.getByRole('button', { name: 'Back' }))
  fireEvent.change(screen.getByLabelText('Investigation policy'), { target: { value: 'm18' } })
  fireEvent.click(cont())
  await screen.findByText(/no longer matches the current selection/)
  expect(screen.queryByRole('button', { name: 'Approve this manifest' })).toBeNull()
})

test('switching repository resets downstream readiness and reloads its own files', async () => {
  const calls: { path: string; body?: unknown }[] = []
  vi.stubGlobal('fetch', server(calls))
  mount()
  fireEvent.click(await screen.findByRole('radio', { name: /python-tabulate/ }))
  fireEvent.click(cont()); await screen.findByLabelText('Dockerfile contents'); fireEvent.click(cont())
  fireEvent.click(await screen.findByRole('button', { name: 'Reuse prepared image' }))
  fireEvent.click(screen.getByRole('button', { name: /1Repository/ }))
  fireEvent.click(screen.getByRole('radio', { name: /sqlparse/ }))
  fireEvent.click(cont())
  await screen.findByText(/sqlparse image/)
  fireEvent.click(cont())
  await screen.findByRole('button', { name: 'Reuse prepared image' })
  expect(cont().hasAttribute('disabled')).toBe(true)
  expect(calls.some(c => c.path.endsWith('/repositories/sqlparse/files'))).toBe(true)
})

test('a recorded-only SymPy task cannot continue past the image step', async () => {
  vi.stubGlobal('fetch', server([]))
  mount()
  fireEvent.click(await screen.findByRole('radio', { name: /SymPy: recorded evaluation task/ }))
  fireEvent.click(cont()); await screen.findByLabelText('Dockerfile contents'); fireEvent.click(cont())
  await screen.findByText('Recorded evaluation only.')
  expect(cont().hasAttribute('disabled')).toBe(true)
})

test('exit 5 is awaiting approval only when a pending manifest exists', () => {
  const base = { id: 'j', kind: 'preflight', label: 'p', mode: 'preflight', task: null, last_seq: 0 }
  expect(jobStatus({ ...base, state: 'refused', exit_code: 5, result: { approval_request: { authorization_id: ID } } }))
    .toEqual({ label: 'Awaiting operator approval', exit: 'CLI exit 5: approval required' })
  expect(jobStatus({ ...base, state: 'refused', exit_code: 5, result: { error: 'Missing credentials for live execution: SUPERLINKED_API_KEY' } }))
    .toEqual({ label: 'refused', exit: 'exit 5' })
  expect(jobStatus({ ...base, state: 'refused', exit_code: 5, result: { result: { approval_request: { authorization_id: ID } } } }).label)
    .toBe('Awaiting operator approval')
  expect(jobStatus({ ...base, state: 'succeeded', exit_code: 0, result: null })).toEqual({ label: 'succeeded', exit: 'exit 0' })
})

test('draft onboarding is labelled as validation, not registration', async () => {
  vi.stubGlobal('fetch', server([]))
  mount()
  fireEvent.click(await screen.findByRole('radio', { name: /Validate a draft configuration/ }))
  expect(screen.getByRole('radio', { name: /Validate a draft configuration/ }).textContent).toContain('does not register')
  fireEvent.click(cont())
  await screen.findByRole('heading', { name: 'Draft configuration validation' })
  expect(screen.getByText(/is not registered and cannot continue/)).toBeTruthy()
  expect(cont().hasAttribute('disabled')).toBe(true)
  expect(screen.queryByText(/Add repository/)).toBeNull()
})

test('highlighter emits text tokens only', () => {
  const tokens = tokenize('x = "<script>" # note', 'python')
  expect(tokens.map(t => t.kind)).toContain('comment')
  expect(tokens.find(t => t.kind === 'string')?.text).toBe('"<script>"')
})

test('the public deployment never probes or offers Studio', async () => {
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (raw: string) => {
    calls.push(String(raw))
    if (String(raw).endsWith('/health')) return { ok: true, json: async () => ({ mode: 'historical_evidence' }) }
    return { ok: false, status: 404, json: async () => ({}) }
  }))
  const { MemoryRouter } = await import('react-router')
  const { default: App } = await import('../App')
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter initialEntries={['/studio']}><App /></MemoryRouter></QueryClientProvider>)
  await screen.findByText(/local operator feature/)
  expect(calls.some(path => path.includes('/health'))).toBe(true)
  expect(calls.filter(path => path.includes('/studio'))).toEqual([])
  expect(screen.queryByRole('link', { name: 'New investigation' })).toBeNull()
})
