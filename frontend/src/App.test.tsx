import { afterEach, expect, test, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Charges, Diff, Measurement, Timeline, status } from './App'
import type { Outcome } from './api'

afterEach(() => vi.unstubAllGlobals())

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

test('untrusted diff text is escaped', () => {
  const { container } = render(<Diff patch={'diff --git a/x b/x\n+<script>alert(1)</script>\n'} />)
  expect(container.querySelector('script')).toBeNull()
  expect(screen.getByText('+<script>alert(1)</script>')).toBeTruthy()
})

test('historical playback steps through recorded events and host terminal status', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({
    items: [{ event: 'baseline', at: '2026-12-04T00:00:00Z' }, { event: 'verification', verdict: 'inconclusive' }], total: 2,
  }) })))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><Timeline runId={'a'.repeat(32)} terminal="duplicate_candidate" /></QueryClientProvider>)
  await waitFor(() => expect(screen.getByText(/Showing 0 of 2/)).toBeTruthy())
  fireEvent.click(screen.getByRole('button', { name: 'Step forward' }))
  expect(screen.getByText('baseline')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Step forward' }))
  expect(screen.getByText('duplicate candidate')).toBeTruthy()
  expect(screen.getByText(/terminal timestamp unavailable/)).toBeTruthy()
})
