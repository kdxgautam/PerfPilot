import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { OneClick } from './OneClick'
import genuine from './fixtures/jmespath-report.json'

const PID = 'p'.repeat(32).replace(/p/g, 'a')
const RUN = '92563f0d99044ce48fcf3c013cf3a5f4'
const sources: { onmessage: ((m: { data: string; lastEventId: string }) => void) | null }[] = []
beforeEach(() => {
  sources.length = 0
  vi.stubGlobal('EventSource', class { onmessage = null; constructor() { sources.push(this) } close() {} })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function server(final: object) {
  const calls: { path: string; body?: Record<string, unknown> }[] = []
  let polls = 0
  const reply = (v: object) => ({ ok: true, json: async () => v })
  vi.stubGlobal('fetch', vi.fn(async (raw: string, init?: RequestInit) => {
    const path = String(raw).replace('/api/v1/studio/', '')
    calls.push({ path, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    if (path === 'oneclick/repositories') return reply({ items: [{ id: 'local-widget-abc123', source: 'local', name: 'widget', configured: true }, { id: 'tabulate', source: 'builtin', name: 'python-tabulate', configured: true }], defaults: { indexing_usd: 0.5, inference_usd: 2, combined_usd: 2.5, deadline_minutes: 120 } })
    if (path === 'catalog') return reply({ providers: [{ id: 'superlinked', label: 'Superlinked' }], contracts: [{ id: 'deepseek-v4.1-flash-high', provider: 'superlinked', model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017', reasoning: 'high' }], policies: [{ id: 'm19', label: 'M19' }] })
    if (path === 'jobs') return reply({ items: [] })
    if (path === 'oneclick/local-widget-abc123') return reply({ id: 'local-widget-abc123', source: 'local', editable: true, repository: 'acme/widget', revision: '8'.repeat(40), git: { clean: true, problems: [] }, files: { dockerfile: 'FROM python:3.12-slim\n', workload: 'def workload():\n    pass\n', config: '[task]\n' }, artifacts: { config: 'saved', image: { reusable: true, image_id: 'sha256:' + 'a'.repeat(64), reason: 'provenance matches' }, registered: true, derived: { verify: true, profile: true, snapshot: false }, index: 'checked automatically at the start of the run (free)' } })
    if (path === 'oneclick/local-widget-abc123/plan') return reply({ parent_id: PID, plan_sha256: 'b'.repeat(64), confirmation_phrase: 'optimize aaaaaaaa', repository_id: 'local-widget-abc123', source: 'local', task: 'local-widget-abc123', repository: 'acme/widget', revision: '8'.repeat(40), deadline_at: '2026-12-12T20:00:00+00:00', deadline_minutes: 120, policy: 'm19', budget: { indexing_usd: 0.5, inference_usd: 2, combined_usd: 2.5, deadline_minutes: 120 }, model: { provider: 'superlinked', model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017', reasoning: 'high' }, files: { dockerfile_sha256: 'c'.repeat(64), workload_sha256: 'd'.repeat(64), config_sha256: 'e'.repeat(64) }, scopes: { writable: ['widget'], protected: ['tests'], retrieval_roots: ['widget'], tests: ['tests'] }, derived: { purposes: ['verify', 'profile', 'snapshot'] }, image: { reference: 'perfpilot-local/x', pinned_id: 'sha256:' + 'a'.repeat(64) }, build_network: 'default', build: { plan_sha256: 'f'.repeat(64), context_files: 6, context_bytes: 30720, tag: 'perfpilot-local/x', base_images: [{ reference: 'python:3.12-slim', present_locally: true }], network: 'Docker default build network', isolation: 'Classic build API', limits: { timeout_seconds: 1800, memory_bytes: 4 * 1024 ** 3 }, reuse: { reusable: true, reason: 'provenance matches' } } })
    if (path === `oneclick/parents/${PID}/start`) return reply({ id: 'job1', kind: 'oneclick', state: 'running', exit_code: null, repository: 'local-widget-abc123', result: null, last_seq: 0 })
    if (path === 'jobs/job1') { polls += 1; return reply(polls < 2 ? { id: 'job1', kind: 'oneclick', state: 'running', exit_code: null, repository: 'local-widget-abc123', result: null, last_seq: 0 } : final) }
    if (path.endsWith(`/runs/${RUN}/report`)) return reply(genuine)
    throw new Error(`Unexpected ${path}`)
  }))
  return calls
}

async function startRun() {
  render(<OneClick csrf="c" onAdvanced={() => {}} />)
  await screen.findByRole('option', { name: /widget \(repositories\/\)/ })
  fireEvent.change(screen.getByLabelText('Repository'), { target: { value: 'local-widget-abc123' } })
  await screen.findByText(/reuse/)
  expect(screen.getByText(/verify present · profile present · snapshot to prepare/)).toBeTruthy()
  expect((screen.getByLabelText('Combined ceiling (USD)') as HTMLInputElement).value).toBe('2.50')
  fireEvent.click(screen.getByRole('button', { name: 'Review and start optimization' }))
  const dialog = await screen.findByRole('dialog', { name: 'Review optimization plan' })
  expect(dialog.textContent).toContain('combined $2.50')
  expect(dialog.textContent).toContain('120 minutes')
  const approve = screen.getByRole('button', { name: 'Approve and start' })
  expect(approve.hasAttribute('disabled')).toBe(true)
  fireEvent.change(screen.getByLabelText('Confirmation phrase'), { target: { value: 'optimize aaaaaaaa' } })
  fireEvent.click(approve)
  await screen.findByRole('region', { name: 'Optimization progress' })
}

test('one approval starts the run, progress is shown, and the report opens automatically', async () => {
  const calls = server({ id: 'job1', kind: 'oneclick', state: 'succeeded', exit_code: 0, repository: 'local-widget-abc123', last_seq: 2, result: { run_id: RUN, repository_id: 'local-jmespath-py-6dda38', status: 'completed' } })
  await startRun()
  const plan = calls.find(c => c.path.endsWith('/plan'))!
  expect(plan.body).toMatchObject({ provider: 'superlinked', contract_id: 'deepseek-v4.1-flash-high', policy: 'm19', indexing_usd: 0.5, inference_usd: 2, combined_usd: 2.5, deadline_minutes: 120, workload: 'def workload():\n    pass\n' })
  expect(calls.find(c => c.path.endsWith('/start'))!.body).toEqual({ plan_sha256: 'b'.repeat(64), confirm: 'optimize aaaaaaaa' })
  act(() => {
    sources[0].onmessage?.({ lastEventId: '1', data: JSON.stringify({ type: 'event', event: { event: 'parent_stage', stage: 'image', status: 'skipped', reason: 'reused sha256:aaaa' } }) })
    sources[0].onmessage?.({ lastEventId: '2', data: JSON.stringify({ type: 'event', event: { event: 'parent_budget', reserved: { combined_usd: 1.99, indexing_usd: 0, inference_usd: 1.99 }, ceilings: { combined_usd: 2.5 } } }) })
  })
  expect(screen.getByText(/skipped · reused sha256:aaaa/)).toBeTruthy()
  expect(screen.getByText(/reserved \$1\.9900 of \$2\.5000/)).toBeTruthy()
  expect(calls.filter(c => c.path.includes('approve')).length).toBe(0) // no separate child approvals
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Optimization report' })).toBeTruthy(), { timeout: 4000 })
  await screen.findByText('Accepted and independently confirmed: 1.129× faster')
})

test('a blocked run shows the real blocker and the recovery action', async () => {
  server({ id: 'job1', kind: 'oneclick', state: 'refused', exit_code: 5, repository: 'local-widget-abc123', last_seq: 0, result: { status: 'failed', kind: 'identity_mismatch', stage: 'index', error: 'indexing child differs from the approved plan in: config_sha256.', recovery: 'Identity or provenance does not match the approved plan; nothing was approved.' } })
  await startRun()
  await screen.findByText(/Blocked at index:/, {}, { timeout: 4000 })
  expect(screen.getByText(/differs from the approved plan in: config_sha256/)).toBeTruthy()
  expect(screen.getByText(/nothing was approved/)).toBeTruthy()
  expect(screen.queryByRole('heading', { name: 'Optimization report' })).toBeNull()
  expect(screen.getByRole('button', { name: 'Back to environment preparation' })).toBeTruthy()
})

test('Advanced mode stays one click away', async () => {
  server({})
  const onAdvanced = vi.fn()
  render(<OneClick csrf="c" onAdvanced={onAdvanced} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Advanced mode' }))
  expect(onAdvanced).toHaveBeenCalled()
})

test('Generate workload previews an untrusted draft and guards overwriting existing workload', async () => {
  const reply = (v: object) => ({ ok: true, json: async () => v })
  const draftSource = 'def setup():\n    pass\n\ndef workload():\n    return [1, 2, 3]\n'
  vi.stubGlobal('fetch', vi.fn(async (raw: string) => {
    const path = String(raw).replace('/api/v1/studio/', '')
    if (path === 'oneclick/repositories') return reply({ items: [{ id: 'local-widget-abc123', source: 'local', name: 'widget', configured: true }], defaults: { indexing_usd: 0.5, inference_usd: 2, combined_usd: 2.5, deadline_minutes: 120 } })
    if (path === 'catalog') return reply({ providers: [{ id: 'superlinked', label: 'Superlinked' }], contracts: [{ id: 'deepseek-v4.1-flash-high', provider: 'superlinked', model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017', reasoning: 'high' }], policies: [{ id: 'm19', label: 'M19' }] })
    if (path === 'jobs') return reply({ items: [] })
    if (path === 'oneclick/local-widget-abc123') return reply({ id: 'local-widget-abc123', source: 'local', editable: true, repository: 'acme/widget', revision: '8'.repeat(40), git: { clean: true, problems: [] }, files: { dockerfile: 'FROM python:3.12-slim\n', workload: 'def workload():\n    return 99\n', config: '[task]\n' }, artifacts: { config: 'saved', image: { reusable: true, image_id: 'sha256:' + 'a'.repeat(64), reason: 'provenance matches' }, registered: true, derived: null, index: 'checked automatically' } })
    if (path === 'local/local-widget-abc123/workload/generate') return reply({
      schema_version: 1,
      needs_approval: false,
      draft: {
        mode: 'deterministic_adapter',
        adapter_id: 'json_case_suite',
        cost_usd: 0,
        draft_sha256: '1'.repeat(64),
        trusted: false,
        overwrites_existing_workload: true,
        discovery_summary: 'Found 1 JSON benchmark suite.',
        output: {
          workload_source: draftSource,
          selected_apis: ['widget.run'],
          input_provenance: 'upstream JSON benchmark fixture',
          expected_behavior: 'returns results',
          rationale: 'Deterministic json_case_suite adapter preferred.',
          coverage_gaps: ['Calibrate repetitions.'],
        },
      },
    })
    throw new Error(`Unexpected ${path}`)
  }))

  render(<OneClick csrf="c" onAdvanced={() => {}} />)
  await screen.findByRole('option', { name: /widget \(repositories\/\)/ })
  fireEvent.change(screen.getByLabelText('Repository'), { target: { value: 'local-widget-abc123' } })
  const genBtn = await screen.findByRole('button', { name: 'Generate workload' })
  fireEvent.click(genBtn)
  await screen.findByText(/Untrusted draft — review before running/)
  expect(screen.getByText(/Deterministic json_case_suite adapter preferred/)).toBeTruthy()
  const editor = screen.getByLabelText('workload.py editor') as HTMLTextAreaElement
  expect(editor.value).toContain('return 99') // existing workload preserved until confirmed
  fireEvent.click(screen.getByRole('button', { name: 'Replace existing workload with draft' }))
  expect(editor.value).toBe(draftSource)
})

test('Optional workload focus hint is sent and shown in AI approval panel', async () => {
  const reply = (v: object) => ({ ok: true, json: async () => v })
  let postedBody: Record<string, unknown> | null = null
  vi.stubGlobal('fetch', vi.fn(async (raw: string, init?: RequestInit) => {
    const path = String(raw).replace('/api/v1/studio/', '')
    if (path === 'oneclick/repositories') return reply({ items: [{ id: 'local-widget-abc123', source: 'local', name: 'widget', configured: true }], defaults: { indexing_usd: 0.5, inference_usd: 2, combined_usd: 2.5, deadline_minutes: 120 } })
    if (path === 'catalog') return reply({ providers: [{ id: 'superlinked', label: 'Superlinked' }], contracts: [{ id: 'deepseek-v4.1-flash-high', provider: 'superlinked', model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017', reasoning: 'high' }], policies: [{ id: 'm19', label: 'M19' }] })
    if (path === 'jobs') return reply({ items: [] })
    if (path === 'oneclick/local-widget-abc123') return reply({ id: 'local-widget-abc123', source: 'local', editable: true, repository: 'acme/widget', revision: '8'.repeat(40), git: { clean: true, problems: [] }, files: { dockerfile: 'FROM python:3.12-slim\n', workload: 'def workload():\n    return 99\n', config: '[task]\n' }, artifacts: { config: 'saved', image: { reusable: true, image_id: 'sha256:' + 'a'.repeat(64), reason: 'provenance matches' }, registered: true, derived: null, index: 'checked automatically' } })
    if (path === 'local/local-widget-abc123/workload/generate') {
      postedBody = JSON.parse(String(init?.body ?? '{}'))
      return reply({
        schema_version: 1,
        needs_approval: true,
        plan: {
          plan_id: 'a'.repeat(32),
          plan_sha256: 'b'.repeat(64),
          confirmation_phrase: 'generate aaaaaaaa',
          provider: 'superlinked',
          model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017',
          max_usd: 0.15,
          max_requests: 1,
          source_scope: ['widget/parser.py'],
          focus_hint: 'benchmark parse_doc on large input',
          context_sha256: 'c'.repeat(64),
        },
      })
    }
    throw new Error(`Unexpected ${path}`)
  }))

  render(<OneClick csrf="c" onAdvanced={() => {}} />)
  await screen.findByRole('option', { name: /widget \(repositories\/\)/ })
  fireEvent.change(screen.getByLabelText('Repository'), { target: { value: 'local-widget-abc123' } })
  const hintInput = await screen.findByLabelText('Optional workload focus hint')
  fireEvent.change(hintInput, { target: { value: '  benchmark parse_doc on large input  ' } })
  fireEvent.click(screen.getByRole('button', { name: 'Generate workload' }))
  await screen.findByText(/Approval required for bounded AI workload generation/)
  expect(postedBody).toMatchObject({ focus_hint: 'benchmark parse_doc on large input' })
  expect(screen.getByText('Focus hint: benchmark parse_doc on large input')).toBeTruthy()
})

test('Spend banner, $0 workload validation, calibration apply, and AI repair work together', async () => {
  const reply = (v: object) => ({ ok: true, json: async () => v })
  const calibrated = 'REPETITIONS = 40\ndef setup():\n    pass\ndef workload():\n    return 1\n'
  let repairBody: Record<string, unknown> | null = null
  vi.stubGlobal('fetch', vi.fn(async (raw: string, init?: RequestInit) => {
    const path = String(raw).replace('/api/v1/studio/', '')
    if (path === 'oneclick/repositories') return reply({ items: [{ id: 'local-widget-abc123', source: 'local', name: 'widget', configured: true }], defaults: { indexing_usd: 0.5, inference_usd: 2, combined_usd: 2.5, deadline_minutes: 120 } })
    if (path === 'catalog') return reply({
      providers: [{ id: 'superlinked', label: 'Superlinked' }],
      contracts: [{ id: 'deepseek-v4.1-flash-high', provider: 'superlinked', model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017', reasoning: 'high' }],
      policies: [{ id: 'm19', label: 'M19' }],
      spend: { llm_exposure_usd: 3.5, sie_exposure_usd: 1.5, combined_exposure_usd: 5.0, combined_ceiling_usd: 20.0 },
    })
    if (path === 'jobs') return reply({ items: [] })
    if (path === 'oneclick/local-widget-abc123') return reply({ id: 'local-widget-abc123', source: 'local', editable: true, repository: 'acme/widget', revision: '8'.repeat(40), git: { clean: true, problems: [] }, files: { dockerfile: 'FROM python:3.12-slim\n', workload: 'REPETITIONS = 10\ndef setup():\n    pass\ndef workload():\n    return 1\n', config: '[task]\n' }, artifacts: { config: 'saved', image: { reusable: true, image_id: 'sha256:' + 'a'.repeat(64), reason: 'provenance matches' }, registered: true, derived: null, index: 'checked automatically' } })
    if (path === 'local/local-widget-abc123/config') return reply({ saved: true })
    if (path === 'local/local-widget-abc123/workload/validate') return reply({
      schema_version: 1,
      calibrated_workload: calibrated,
      validation: {
        valid: false,
        repair_attempts: 0,
        max_repair_attempts: 2,
        problems: ['container error: TypeError: bad kwarg'],
        smoke: { setup_ok: false, workload_ok: false, baseline_tests_ok: true, median_seconds: 0.25, cv: 0.04, stable: true },
        calibration: { initial_repetitions: 10, calibrated_repetitions: 40, applied: true, reason: 'increased REPETITIONS from 10 to 40 targeting ~1.0 s' },
      },
    })
    if (path === 'local/local-widget-abc123/workload/generate') {
      repairBody = JSON.parse(String(init?.body ?? '{}'))
      return reply({
        schema_version: 1,
        needs_approval: true,
        plan: {
          plan_id: 'a'.repeat(32),
          plan_sha256: 'b'.repeat(64),
          confirmation_phrase: 'generate aaaaaaaa',
          provider: 'superlinked',
          model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017',
          max_usd: 0.15,
          max_requests: 1,
          source_scope: ['widget/__init__.py'],
          repair_problems: ['container error: TypeError: bad kwarg'],
          context_sha256: 'c'.repeat(64),
        },
      })
    }
    throw new Error(`Unexpected ${path}`)
  }))

  render(<OneClick csrf="c" onAdvanced={() => {}} />)
  await screen.findByText('Cumulative spend: $5.00 / $20.00 ($15.00 remaining)')
  fireEvent.change(screen.getByLabelText('Repository'), { target: { value: 'local-widget-abc123' } })
  fireEvent.click(await screen.findByRole('button', { name: 'Validate workload ($0)' }))
  await screen.findByText(/Workload validation failed/)
  expect(screen.getByText(/container error: TypeError: bad kwarg/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Apply calibrated REPETITIONS' }))
  expect((screen.getByLabelText('workload.py editor') as HTMLTextAreaElement).value).toBe(calibrated)
  fireEvent.click(screen.getByRole('button', { name: 'Repair workload with AI' }))
  await screen.findByText(/Approval required for bounded AI workload generation/)
  expect(repairBody).toMatchObject({ prefer_ai: true, repair_problems: ['container error: TypeError: bad kwarg'] })
})

test('Unapproved baseline failures helper updates perfpilot.toml and shows xpass tip', async () => {
  const reply = (v: object) => ({ ok: true, json: async () => v })
  vi.stubGlobal('fetch', vi.fn(async (raw: string) => {
    const path = String(raw).replace('/api/v1/studio/', '')
    if (path === 'oneclick/repositories') return reply({ items: [{ id: 'local-widget-abc123', source: 'local', name: 'widget', configured: true }], defaults: { indexing_usd: 0.5, inference_usd: 2, combined_usd: 2.5, deadline_minutes: 120 } })
    if (path === 'catalog') return reply({ providers: [{ id: 'superlinked', label: 'Superlinked' }], contracts: [{ id: 'deepseek-v4.1-flash-high', provider: 'superlinked', model: 'deepseek-ai/DeepSeek-V4.1-Flash-1017', reasoning: 'high' }], policies: [{ id: 'm19', label: 'M19' }] })
    if (path === 'jobs') return reply({ items: [] })
    if (path === 'oneclick/local-widget-abc123') return reply({ id: 'local-widget-abc123', source: 'local', editable: true, repository: 'acme/widget', revision: '8'.repeat(40), git: { clean: true, problems: [] }, files: { dockerfile: 'FROM python:3.12-slim\n', workload: 'def setup():\n    pass\ndef workload():\n    return 1\n', config: '[task]\nid = "local-widget-abc123"\n\n[correctness]\nselections = [["tests"]]\n' }, artifacts: { config: 'saved', image: { reusable: true, image_id: 'sha256:' + 'a'.repeat(64), reason: 'provenance matches' }, registered: true, derived: null, index: 'checked automatically' } })
    if (path === 'local/local-widget-abc123/config') return reply({ saved: true })
    if (path === 'local/local-widget-abc123/workload/validate') return reply({
      schema_version: 1,
      validation: {
        valid: false,
        repair_attempts: 0,
        max_repair_attempts: 2,
        problems: [
          'Unapproved baseline failure: tests/test_a.py::test_old',
          'Baseline xpass: tests/test_b.py::test_xp',
        ],
      },
    })
    throw new Error(`Unexpected ${path}`)
  }))

  render(<OneClick csrf="c" onAdvanced={() => {}} />)
  await screen.findByRole('option', { name: /widget \(repositories\/\)/ })
  fireEvent.change(screen.getByLabelText('Repository'), { target: { value: 'local-widget-abc123' } })
  fireEvent.click(await screen.findByRole('button', { name: 'Validate workload ($0)' }))
  await screen.findByText(/Tip: narrow/)
  fireEvent.click(screen.getByRole('button', { name: 'Allow baseline failure(s) in perfpilot.toml' }))
  fireEvent.click(screen.getByRole('tab', { name: 'perfpilot.toml' }))
  const cfgEditor = screen.getByLabelText('perfpilot.toml editor') as HTMLTextAreaElement
  expect(cfgEditor.value).toContain('allowed_baseline_failures = ["tests/test_a.py::test_old"]')
})
