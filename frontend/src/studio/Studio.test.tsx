import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StudioPage } from './Studio'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

test('preflight manifest stays reviewable until its typed approval', async () => {
  const id = 'a'.repeat(32)
  let approved = false
  const calls: string[] = []
  const reply = (value: object) => ({ ok: true, json: async () => value })
  vi.stubGlobal('EventSource', class { close() {} })
  vi.stubGlobal('fetch', vi.fn(async (raw: string, init?: RequestInit) => {
    const path = String(raw)
    calls.push(path)
    if (path.endsWith('/health')) return reply({ mode: 'local_operator' })
    if (path.endsWith('/session')) return reply({ csrf: 'csrf' })
    if (path.endsWith('/catalog')) return reply({
      providers: [{ id: 'gemini', label: 'Gemini' }], contracts: [],
      policies: [{ id: 'm18', label: 'M18 default' }],
      budgets: { llm_run_usd: { default: 2, max: 10 } },
    })
    if (path.endsWith('/jobs')) return reply({ items: [] })
    if (path.endsWith('/preflight')) return reply({
      id, kind: 'preflight', label: 'Free live preflight', state: 'refused',
      mode: 'preflight', task: 'sympy__sympy-26063', exit_code: 5, last_seq: 0,
      result: { approval_request: { authorization_id: id } },
    })
    if (path.endsWith(`/authorizations/${id}/approve`)) {
      expect(JSON.parse(String(init?.body))).toEqual({ sha256: 'b'.repeat(64), confirm: 'approve aaaaaaaa' })
      approved = true
      return reply({ status: 'approved' })
    }
    if (path.endsWith(`/authorizations/${id}`)) return reply({
      authorization_id: id, status: approved ? 'approved' : 'pending_operator_approval',
      consumed: false, sha256: 'b'.repeat(64), confirmation_phrase: 'approve aaaaaaaa',
      task: 'sympy__sympy-26063', provider: 'gemini', model: 'gemini', reasoning: 'medium',
      investigation_policy: 'm18', limits: {
        maximum_new_spend_usd: 2.25, llm_run_usd: 2, max_retrieval_reservation_usd: 0.25,
        max_model_requests: 20, max_searches: 40,
      },
    })
    throw new Error(`Unexpected request: ${path}`)
  }))
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><StudioPage /></QueryClientProvider>)
  await screen.findByRole('button', { name: 'Run free preflight' })
  fireEvent.click(screen.getByRole('button', { name: 'Run free preflight' }))
  await screen.findByText('$2.25')
  expect(screen.getByRole('button', { name: 'Approve this manifest' }).hasAttribute('disabled')).toBe(true)
  fireEvent.change(screen.getByLabelText(/Type approve aaaaaaaa to approve/), { target: { value: 'approve aaaaaaaa' } })
  fireEvent.click(screen.getByRole('button', { name: 'Approve this manifest' }))
  await waitFor(() => expect(screen.getByRole('button', { name: 'Start approved live run' })).toBeTruthy())
  expect(calls.some(path => path.endsWith(`/authorizations/${id}/approve`))).toBe(true)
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
