import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import type { Event } from '../api'
import { PACES, STAGES, advance, recordedGaps, revealed, seekToStage, stageStates, stagesOf, tabFor, totalPlayback, waits, START } from './replay'
import { ReplayPage } from './Replay'
import bundled from '../../../demo/evidence-m19/runs/a37e969c8b0b45e09cc0274977a7bc9f.json'

const RUN = 'a37e969c8b0b45e09cc0274977a7bc9f'
// The genuine recorded run, read from the committed evidence bundle.
const record = bundled as any // eslint-disable-line @typescript-eslint/no-explicit-any
const events: Event[] = record.events
const demo = PACES[0]

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

test('the genuine M19 run has 47 events and the demo pace plays it in about a minute', () => {
  expect(events).toHaveLength(47)
  const total = totalPlayback(waits(events, demo))
  expect(total).toBeGreaterThan(55)
  expect(total).toBeLessThan(65)
  // Recorded pace keeps the original timing; the first event has no gap.
  expect(totalPlayback(waits(events, PACES[2]))).toBeCloseTo(recordedGaps(events).reduce((a, b) => a + b, 0), 6)
})

test('events are revealed strictly in recorded order, including events that share a timestamp', () => {
  const w = waits(events, demo)
  let cursor = START
  const seen: number[] = []
  for (let i = 0; i < 4000; i++) {
    cursor = advance(cursor, 0.05, w)
    if (seen.at(-1) !== cursor.revealed) seen.push(cursor.revealed)
    if (cursor.revealed === events.length) break
  }
  expect(seen[0]).toBeGreaterThanOrEqual(0)
  expect(seen.every((n, i) => i === 0 || n > seen[i - 1])).toBe(true)
  expect(cursor.revealed).toBe(47)
  // A huge time step still reveals each event once and never past the end.
  expect(advance(START, 1e6, w).revealed).toBe(47)
  // Shared timestamps (hypothesis_reviews and investigation) keep their recorded order.
  const names = events.map(e => e.event)
  expect(names.indexOf('hypothesis_reviews')).toBeLessThan(names.indexOf('investigation'))
})

test('results unlock only with the recorded event that produced them', () => {
  const at = (name: string) => events.findIndex(e => e.event === name)
  const before = (name: string) => revealed(events, at(name))
  const through = (name: string) => revealed(events, at(name) + 1)
  expect(before('profile').unlocked.profile).toBe(false)
  expect(through('profile').unlocked.profile).toBe(true)
  expect(before('search').unlocked.retrieval).toBe(false)
  expect(before('hypothesis_reviews').unlocked.hypotheses).toBe(false)
  expect(before('candidate_denied').unlocked.patches).toBe(false)
  expect(through('candidate_denied').patches[0].reason).toBe('Malformed patch hunk')
  expect(before('verification').unlocked.verification).toBe(false)
  expect(before('final_verification').finalVerification).toBeNull()
  expect(before('run_completed').completed).toBeNull()
  expect(through('run_completed').completed?.final_speedup).toBeCloseTo(2.1064, 3)
  expect(revealed(events, 0).toolCalls).toBe(0)
  expect(revealed(events, 47).toolCalls).toBe(19)
  expect(revealed(events, 47).modelRequests).toBe(12)
})

test('stage mapping covers every event, and stage navigation seeks to the first event of a stage', () => {
  const stages = stagesOf(events)
  expect(stages).toHaveLength(47)
  expect(new Set(stages)).toEqual(new Set(STAGES.map(s => s.id)))
  expect(stages[events.findIndex(e => e.event === 'candidate_denied')]).toBe('validation')
  expect(stages[events.findIndex(e => e.event === 'final_verification')]).toBe('confirm')
  const seek = seekToStage(stages, 'verify')!
  const states = stageStates(events, stages, seek.revealed)
  expect(states.verify.state).toBe('active')
  expect(states.confirm.state).toBe('pending')
  expect(states.validation.denied).toBe(true)
  expect(seekToStage(stages, 'confirm')!.revealed).toBeGreaterThan(seek.revealed)
  const done = stageStates(events, stages, 47)
  expect(Object.values(done).every(s => s.state === 'done')).toBe(true)
  expect(tabFor(events[events.findIndex(e => e.event === 'search')])).toBe('retrieval')
})

test('an untimed older journal still plays without inventing waits', () => {
  const old = [{ event: 'prepare' }, { event: 'baseline' }, { event: 'run_completed' }] as Event[]
  expect(recordedGaps(old)).toEqual([0, 0, 0])
  expect(totalPlayback(waits(old, demo))).toBeCloseTo(1.8, 6)
})

// ---------- the page, against a stub of the read-only evidence API ----------

function api(overrides: Partial<Record<string, () => Response>> = {}) {
  const json = (v: unknown, status = 200) => new Response(JSON.stringify(v), { status })
  return vi.fn(async (input: string) => {
    const url = new URL(input, 'http://x')
    const path = url.pathname.replace('/api/v1', '')
    const hit = Object.entries(overrides).find(([p]) => path === p)
    if (hit) return hit[1]!()
    const head = Object.fromEntries(Object.entries(record).filter(([k]) => !['events', 'profile', 'retrieval', 'sources', 'candidates'].includes(k)))
    if (path === `/investigations/${RUN}`) return json(head)
    if (path === `/investigations/${RUN}/timeline`) {
      const offset = Number(url.searchParams.get('offset')); const limit = Number(url.searchParams.get('limit'))
      return json({ items: events.slice(offset, offset + limit), total: events.length, next_offset: offset + limit < events.length ? offset + limit : null })
    }
    if (path === `/investigations/${RUN}/profile`) {
      const rows = [...record.profile.functions].sort((a, b) => b.self_seconds - a.self_seconds)
      const names = Object.fromEntries(record.profile.functions.map((f: { identity: { id: string; name: string } }) => [f.identity.id, f.identity.name]))
      const ids = new Set(rows.slice(0, 8).map(f => f.identity.id))
      const edges = record.profile.edges.filter((e: { caller_id: string; callee_id: string }) => ids.has(e.caller_id) || ids.has(e.callee_id)).map((e: { caller_id: string; callee_id: string }) => ({ ...e, caller_name: names[e.caller_id], callee_name: names[e.callee_id] }))
      return json({ items: rows.slice(0, 8), edges, total: rows.length, truncated: false, total_profile_seconds: record.profile.total_profile_seconds, status: 'succeeded' })
    }
    if (path === `/investigations/${RUN}/retrieval`) return json(record.retrieval)
    if (path === `/investigations/${RUN}/candidates`) return json({ items: record.candidates.map((c: Record<string, unknown>) => Object.fromEntries(Object.entries(c).filter(([k]) => !['patch', 'initial', 'final'].includes(k)))) })
    const candidate = new RegExp(`/investigations/${RUN}/candidates/(\\d+)`).exec(path)
    if (candidate) return json(record.candidates[Number(candidate[1]) - 1])
    return json({ detail: 'Not found' }, 404)
  })
}

function renderReplay(run = RUN) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/investigations/${run}/replay`]}>
    <Routes><Route path="/investigations/:runId/replay" element={<ReplayPage />} /></Routes>
  </MemoryRouter></QueryClientProvider>)
}

vi.setConfig({ testTimeout: 60000 })

async function pausedAt(count: number) {
  const clocks = await screen.findByLabelText('Replay clocks')
  const now = () => Number(/(\d+) \/ 47/.exec(clocks.textContent ?? '')?.[1] ?? 0)
  const pause = screen.queryByRole('button', { name: 'Pause replay' })
  if (pause) fireEvent.click(pause)
  while (now() > count) fireEvent.click(screen.getByRole('button', { name: 'Previous event' }))
  while (now() < count) fireEvent.click(screen.getByRole('button', { name: 'Next event' }))
}

test('the replay never shows a result before its recorded event, and always says RECORDED REPLAY', async () => {
  vi.stubGlobal('fetch', api())
  const { container } = renderReplay()
  await screen.findByText('RECORDED REPLAY')
  await pausedAt(5)
  const page = () => container.textContent ?? ''
  expect(page()).toContain('RECORDED REPLAY')
  for (const secret of ['2.160', '2.106', '2.007', '0.06941', 'Malformed patch hunk', 'Independently verified']) expect(page()).not.toContain(secret)
  await pausedAt(30)
  expect(page()).not.toContain('Malformed patch hunk')
  await pausedAt(31)
  expect(page()).toContain('Malformed patch hunk')
  expect(page()).not.toContain('2.160')
  await pausedAt(43)
  expect(page()).not.toContain('2.160')
  await pausedAt(44)
  expect(page()).toContain('2.160')
  await pausedAt(45)
  expect(page()).not.toContain('2.106')
  await pausedAt(46)
  expect(page()).not.toContain('Independently verified')
  expect(page()).not.toContain('0.06941')
  await pausedAt(47)
  expect(page()).toContain('2.106')
  expect(page()).toContain('Independently verified')
  expect(page()).toContain('0.06941')
})

test('pause, restart and speed controls change playback without changing the recorded order', async () => {
  vi.stubGlobal('fetch', api())
  renderReplay()
  await pausedAt(10)
  expect(screen.getByLabelText('Replay clocks').textContent).toContain('10 / 47')
  fireEvent.click(screen.getByRole('button', { name: 'Recorded 4×' }))
  expect(screen.getByRole('button', { name: 'Recorded 4×' }).getAttribute('aria-pressed')).toBe('true')
  expect(screen.getByLabelText('Replay clocks').textContent).toContain('10 / 47')
  fireEvent.click(screen.getByRole('button', { name: 'Skip to the end' }))
  await waitFor(() => expect(screen.getByLabelText('Replay clocks').textContent).toContain('47 / 47'))
  fireEvent.click(screen.getByRole('button', { name: 'Replay again' }))
  await waitFor(() => expect(screen.getByLabelText('Replay clocks').textContent).toMatch(/Events[0-9] \/ 47/))
})

test('missing, empty and malformed evidence show a clear state instead of a blank page', async () => {
  vi.stubGlobal('fetch', api({ [`/investigations/${RUN}/timeline`]: () => new Response(JSON.stringify({ items: [], total: 0, next_offset: null })) }))
  renderReplay()
  expect(await screen.findByText(/no recorded events to replay/)).toBeTruthy()
  vi.unstubAllGlobals()
  vi.stubGlobal('fetch', api({ [`/investigations/${RUN}`]: () => new Response('{}', { status: 503 }) }))
  const second = renderReplay()
  expect(await screen.findByText('Evidence is unavailable or invalid')).toBeTruthy()
  second.unmount()
  vi.stubGlobal('fetch', api())
  renderReplay('f'.repeat(32))
  expect(await screen.findByText('Evidence was not found')).toBeTruthy()
})
