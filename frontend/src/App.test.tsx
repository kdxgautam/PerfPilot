import { afterEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { Charges, Diff, Measurement, Timeline, status } from './App'
import { phases } from './pages/Investigation'
import { LiveRun } from './pages/Overview'
import type { Demonstration, Event, Outcome } from './api'
import { AnnotationPanel, featured } from './demos'
import { describe as describeEvent } from './pages/Investigation'

afterEach(() => vi.unstubAllGlobals())

const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } })

test('inconclusive result is never labeled verified', () => {
  const outcome = { verified: false, candidate_states: ['inconclusive'] } as Outcome
  expect(status(outcome)).toBe('Inconclusive')
  render(<Measurement value={null} title="Independent final confirmation" />)
  expect(screen.getByText(/was not performed/)).toBeTruthy()
})

test('missing usage evidence is never shown as zero charges', () => {
  const loading = render(<Charges />)
  expect(loading.container.textContent).not.toMatch(/\$0\.000/)
  expect(screen.getByText('Loading…')).toBeTruthy()
  loading.unmount()
  const failed = render(<Charges error={new Error('Evidence is unavailable or invalid')} />)
  expect(failed.container.textContent).not.toMatch(/\$0/)
  expect(screen.getByText('Unavailable')).toBeTruthy()
  failed.unmount()
  render(<Charges usage={{ sie: { settled_usd: 0.96895, exposure_usd: 1.0987 }, llm: { settled_usd: 0.66825, exposure_usd: 1.258839 } }} />)
  expect(screen.getByText('$1.637')).toBeTruthy()
  expect(screen.getByText('Exposure $2.358')).toBeTruthy()
})

test('untrusted diff text is escaped and numbered from hunk headers', () => {
  const { container } = render(<Diff patch={'diff --git a/x b/x\n@@ -10,2 +10,2 @@\n-old\n+<script>alert(1)</script>\n same\n'} />)
  expect(container.querySelector('script')).toBeNull()
  const added = screen.getByText('+<script>alert(1)</script>').closest('tr')!
  expect(within(added).getAllByRole('cell')[1].textContent).toBe('10')
  const context = screen.getByText('same').closest('tr')!
  expect(within(context).getAllByRole('cell').map(c => c.textContent).slice(0, 2)).toEqual(['11', '11'])
})

test('events are grouped into the story phases without inventing any', () => {
  const events = [
    { event: 'prepare' }, { event: 'stage_started', stage: 'baseline' }, { event: 'baseline' }, { event: 'profile' },
    { event: 'search' }, { event: 'tool', tool: 'read_source' }, { event: 'investigation' },
    { event: 'tool', tool: 'lookup_symbol' }, { event: 'candidate' }, { event: 'candidate_denied', reason: 'Duplicate candidate patch' },
    { event: 'verification', verdict: 'accepted' }, { event: 'final_verification', verdict: 'accepted' }, { event: 'run_completed' },
  ] as Event[]
  const grouped = Object.fromEntries(phases(events).map(p => [p.id, p.events.map(e => e.event)]))
  expect(grouped).toEqual({
    problem: ['prepare', 'baseline', 'profile'],
    discovery: ['search', 'tool', 'investigation'],
    optimization: ['tool', 'candidate', 'candidate_denied'],
    verification: ['verification', 'final_verification'],
    result: ['run_completed'],
  })
})

test('timeline shows recorded events, expandable details and the host terminal status', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({
    items: [
      { event: 'baseline', at: '2026-12-04T00:00:00Z' },
      { event: 'verification', at: '2026-12-04T00:01:05Z', verdict: 'inconclusive', speedup: 1.0488 },
    ], total: 2, next_offset: null,
  }) })))
  render(<QueryClientProvider client={client()}><MemoryRouter><Timeline runId={'a'.repeat(32)} terminal="duplicate_candidate" verdict="Inconclusive" /></MemoryRouter></QueryClientProvider>)
  await waitFor(() => expect(screen.getByText(/2 recorded events/)).toBeTruthy())
  expect(screen.getByText('Details are not in this journal.')).toBeTruthy()
  expect(screen.getByText('+1:05')).toBeTruthy()
  fireEvent.click(screen.getByText('Host verified the patch'))
  expect(screen.getByText('1.049×')).toBeTruthy()
  expect(screen.getByText('No completion event was recorded in this journal.')).toBeTruthy()
  expect(screen.getByText('Host workflow status: duplicate candidate')).toBeTruthy()
})

test('live run card reports recorded values and separates it from the benchmark', () => {
  const demo = {
    run_id: 'b'.repeat(32), task: 'sympy__sympy-26063', provider: 'openai', model: 'gpt-6.2-sol', recorded_at: '2026-12-06T15:59:58Z',
    duration_seconds: 425.9, verified: true, speedup: 1.92361, final_correctness_passes: 457, baseline_median_seconds: 6.221,
    candidate_median_seconds: 3.234, tool_calls: 24, model_requests: 8, new_embeddings: 0,
    accounting: { total_increase_usd: 0.14699 },
  } as unknown as Demonstration
  render(<MemoryRouter><LiveRun demo={demo} /></MemoryRouter>)
  expect(screen.getByText('1.924×')).toBeTruthy()
  expect(screen.getByText('457')).toBeTruthy()
  expect(screen.getByText('$0.147')).toBeTruthy()
  expect(screen.getByText(/not a fourth benchmark problem/)).toBeTruthy()
  expect(screen.getByText('1.92× faster')).toBeTruthy()
})

test('denial explanations follow the recorded type, with a generic fallback', async () => {
  const { explainDenial } = await import('./pages/Safety')
  expect(explainDenial({ event: 'candidate_denied', reason: 'Duplicate candidate patch' })).toMatch(/repeated one it had already submitted/)
  expect(explainDenial({ event: 'candidate_denied', reason: 'Patch touches source outside the approved snapshot' }))
    .toBe('The host refused the proposed patch before any test ran. Recorded reason: Patch touches source outside the approved snapshot.')
  expect(explainDenial({ event: 'tool_denied', tool: 'read_source', reason: 'Tool is not allowed in this phase' })).toMatch(/read_source tool/)
  expect(explainDenial({ event: 'tool_denied', tool: 'x', reason: 'Unsafe path' })).toBe('The host refused a tool request from the agent (x). Recorded reason: Unsafe path.')
  const generic = explainDenial({ event: 'budget_denied' })
  expect(generic).toBe('The host refused a request during this run.')
  expect(generic).not.toMatch(/duplicate|resubmitted/i)
})

test('shell links to the public repository in a new tab', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) })))
  const { default: App } = await import('./App')
  render(<QueryClientProvider client={client()}><MemoryRouter><App /></MemoryRouter></QueryClientProvider>)
  const links = screen.getAllByRole('link').filter(a => a.getAttribute('href') === 'https://github.com/kdxgautam/PerfPilot')
  expect(links).toHaveLength(2)
  links.forEach(a => { expect(a.getAttribute('target')).toBe('_blank'); expect(a.getAttribute('rel')).toBe('noopener noreferrer') })
})

test('featured live run is chosen by annotation and its caveats stay visible', () => {
  const plain = { run_id: 'b'.repeat(32) } as Demonstration
  const note = {
    title: 'Fully Superlinked-powered live run', headline: 'h', featured: true,
    audit: [{ label: 'Differential diagnostic', result: '307 cases identical' }],
    limitations: ['The elimination hypothesis was not implemented.'],
    related_results: [
      { label: 'Pair M18 run', value: '2.569x', status: 'verified_not_semantically_equivalent', note: 'two differing cases' },
      { label: 'E4', value: '~148x', status: 'unverified', note: 'no speedup claimed' },
    ], evidence: ['docs/milestones/M19.md'],
  } as const
  const star = { run_id: 'a'.repeat(32), annotation: note } as unknown as Demonstration
  expect(featured([star, plain])?.run_id).toBe('a'.repeat(32))
  expect(featured([plain])?.run_id).toBe('b'.repeat(32))
  render(<AnnotationPanel note={note as unknown as Parameters<typeof AnnotationPanel>[0]['note']} />)
  expect(screen.getByText('307 cases identical')).toBeTruthy()
  expect(screen.getByText(/not semantically equivalent/)).toBeTruthy()
  expect(screen.getByText(/Unverified · no speedup claimed/)).toBeTruthy()
  expect(screen.getByText('The elimination hypothesis was not implemented.')).toBeTruthy()
})

test('M19 journal events are described and placed in the discovery phase', () => {
  const events = [
    { event: 'profile' }, { event: 'opportunities', leads: ['upstream_aggregation', 'high_repetition'], partial: false },
    { event: 'tool', tool: 'get_call_context' }, { event: 'hypothesis_reviews', reviewed: ['H1'], flags: {} },
    { event: 'investigation' }, { event: 'hypothesis_selected', hypothesis: 'H1', reason: 'first_supported', attempt: 1 },
    { event: 'candidate' },
  ] as Event[]
  const grouped = Object.fromEntries(phases(events).map(p => [p.id, p.events.map(e => e.event)]))
  expect(grouped.discovery).toEqual(['opportunities', 'tool', 'hypothesis_reviews', 'investigation'])
  expect(grouped.optimization).toEqual(['hypothesis_selected', 'candidate'])
  expect(describeEvent(events[1]).detail).toBe('2 inferred leads: upstream aggregation, high repetition')
  expect(describeEvent(events[5]).detail).toBe('H1 · first supported')
})
