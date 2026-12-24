import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import { ReportView, type ReportData } from './Report'
import genuine from './fixtures/jmespath-report.json'
import { jobStatus } from './Studio'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })
const base = genuine as unknown as ReportData
const ACCEPTED = 'bb2930a12a552327b3dda198a5544560b0b1fa1a3db85c21c265ee57a29c39c2'
const REJECTED = 'e7ad1c97d830954d581c607112426b6b4a7fbd525c7c5d95680c41447e30156a'

test('the genuine JMESPath report shows the confirmed result, diff and labelled findings', () => {
  render(<ReportView data={base} onClose={() => {}} />)
  expect(screen.getByRole('status').textContent).toBe('Accepted and independently confirmed: 1.129× faster')
  expect(screen.getByText('Test-confirmed (tests only)')).toBeTruthy()
  expect(screen.getByText('11.43%')).toBeTruthy()
  expect(screen.getAllByText('991 passed, 0 failed, 0 errors, 1 skipped').length).toBeGreaterThan(0)
  expect(screen.getByText(/\$0\.05091/)).toBeTruthy()
  expect(screen.getByText(/\$0\.00061/)).toBeTruthy()
  expect(screen.getByText(/model-generated, not authoritative/)).toBeTruthy()
  const accepted = screen.getByRole('article', { name: 'Candidate 2' })
  expect(within(accepted).getByText('Accepted · independently confirmed')).toBeTruthy()
  expect(within(accepted).getByText(ACCEPTED)).toBeTruthy()
  const diff = within(accepted).getByLabelText('Candidate 2 diff')
  expect(diff.textContent).toContain("+        nud_function = nud_handlers.get(left_token['type'], error_nud_token)")
  expect(diff.querySelectorAll('.tok-add').length).toBe(17)
  expect(diff.querySelectorAll('.tok-del').length).toBe(6)
  const download = within(accepted).getByRole('link', { name: 'Download confirmed patch' })
  expect(download.getAttribute('href')).toBe(`/api/v1/studio/repositories/local-jmespath-py-6dda38/runs/92563f0d99044ce48fcf3c013cf3a5f4/patches/${ACCEPTED}.patch`)
  const rejected = screen.getByRole('article', { name: 'Candidate 1' })
  expect(within(rejected).getByText('Rejected: invalid patch')).toBeTruthy()
  expect(within(rejected).getByText(/Malformed patch hunk/)).toBeTruthy()
  expect(within(rejected).queryByRole('link', { name: 'Download confirmed patch' })).toBeNull()
  expect(within(rejected).getByRole('link', { name: /unconfirmed candidate/ }).getAttribute('href')).toContain(REJECTED)
  expect(screen.getByLabelText('Independent confirmation (fresh baseline)').textContent).toMatch(/Baseline \(fresh\)/)
  expect(screen.getAllByText(/0\.2442/).length).toBeGreaterThan(0)
  expect(screen.getByRole('link', { name: /engineering report/ })).toBeTruthy()
})

test('unconfirmed outcomes claim no speedup and offer no confirmed patch', () => {
  const inconclusive: ReportData = {
    ...base,
    summary: { ...base.summary, independently_verified: false, confirmed_speedup: null, runtime_reduction_percent: null, host_verdict: 'inconclusive', stage: 'independent_confirmation', status: 'final_verification_failed' },
    candidates: base.candidates.map(c => ({ ...c, independently_confirmed: false })),
    accepted_patch_available: false,
  }
  render(<ReportView data={inconclusive} onClose={() => {}} />)
  expect(screen.getByRole('status').textContent).toMatch(/Not confirmed: the independent confirmation verdict was inconclusive.*No speedup is claimed/)
  expect(screen.queryByRole('link', { name: 'Download confirmed patch' })).toBeNull()
  expect(screen.getByText('Initially accepted · not confirmed')).toBeTruthy()
  expect(screen.getByText('none claimed')).toBeTruthy()
  cleanup()
  render(<ReportView data={{ ...inconclusive, summary: { ...inconclusive.summary, stage: 'no_candidate', host_verdict: null, status: 'insufficient_evidence' }, candidates: [], confirmation: null }} onClose={() => {}} />)
  expect(screen.getByRole('status').textContent).toMatch(/No candidate patch was verified \(run status: insufficient_evidence\)/)
  expect(screen.getByText('No candidate patch was generated.')).toBeTruthy()
})

test('job status is operation specific and keeps exit codes', () => {
  const job = (kind: string, state: string, exit: number | null, result: object | null = null) => ({ id: 'j', kind, label: 'x', state, mode: 'm', task: null, exit_code: exit, last_seq: 0, result })
  expect(jobStatus(job('image_build', 'running', null)).label).toBe('Building Docker image')
  expect(jobStatus(job('image_build', 'succeeded', 0))).toEqual({ label: 'Docker image built', exit: 'exit 0' })
  expect(jobStatus(job('derived_prepare', 'infrastructure', 6)).label).toBe('Derived image preparation failed')
  expect(jobStatus(job('index_run', 'succeeded', 0)).label).toBe('Index ready')
  expect(jobStatus(job('index_check', 'refused', 5, { approval_request: { authorization_id: 'a'.repeat(32) } })).label).toBe('Embeddings missing: indexing request awaiting approval')
  expect(jobStatus(job('run', 'succeeded', 0)).label).toBe('Investigation complete: accepted')
  expect(jobStatus(job('image_build', 'cancelling', null)).label).toBe('Cancelling…')
})

test('differential verification passing and required rejection states render distinctly', () => {
  const passed: ReportData = {
    ...base,
    summary: { ...base.summary, confirmation_level: 'differential_confirmed' },
    differential: {
      policy: 'required',
      host_verdict: 'accepted',
      effective_verdict: 'accepted',
      export_allowed: true,
      confirmation_level: 'differential_confirmed',
      is_post_hoc_audit: false,
      reason: 'Required differential check passed (empirical evidence, not proof of equivalence).',
      differential: {
        status: 'passed',
        seed: 7,
        corpus_sha256: 'abc123def456',
        cases_total: 20,
        cases_compared: 20,
        mismatches_total: 0,
        mismatches_sample: [],
        baseline_repeatable: true,
        limitations: ['Empirical check only, not proof of universal equivalence.'],
        reason: 'All 20 differential cases matched.',
      },
    },
  }
  render(<ReportView data={passed} onClose={() => {}} />)
  expect(screen.getByText('Differential-confirmed (empirical, not proof)')).toBeTruthy()
  const section = screen.getByRole('region', { name: 'Differential verification' })
  expect(within(section).getByText('abc123def456')).toBeTruthy()
  expect(within(section).getByText('7')).toBeTruthy()
  expect(within(section).getByText(/Empirical check only/)).toBeTruthy()
  cleanup()

  const rejected: ReportData = {
    ...base,
    summary: {
      ...base.summary,
      host_verdict: 'differential_rejected',
      confirmation_level: 'not_confirmed',
      independently_verified: false,
      confirmed_speedup: null,
      runtime_reduction_percent: null,
    },
    candidates: base.candidates.map(c => ({ ...c, independently_confirmed: false })),
    accepted_patch_available: false,
    differential: {
      policy: 'required',
      host_verdict: 'accepted',
      effective_verdict: 'differential_rejected',
      export_allowed: false,
      confirmation_level: 'not_confirmed',
      is_post_hoc_audit: true,
      reason: 'Required differential verification failed closed with status semantic_difference.',
      differential: {
        status: 'semantic_difference',
        seed: 0,
        corpus_sha256: 'deadbeef0000',
        cases_total: 20,
        cases_compared: 20,
        mismatches_total: 1,
        mismatches_sample: [
          {
            case_id: 'adv_table_0004',
            kind: 'value_mismatch',
            tags: ['multiline', 'maxcolwidths'],
            baseline_summary: "str: 'a\\nb'",
            candidate_summary: "str: 'ab'",
          },
        ],
        baseline_repeatable: true,
        limitations: ['Empirical check only.'],
        reason: 'Detected 1 semantic mismatch(es).',
      },
    },
  }
  render(<ReportView data={rejected} onClose={() => {}} />)
  expect(screen.getByText('Not confirmed')).toBeTruthy()
  expect(screen.queryByRole('link', { name: 'Download confirmed patch' })).toBeNull()
  const rejSection = screen.getByRole('region', { name: 'Differential verification' })
  expect(within(rejSection).getByText('differential_rejected')).toBeTruthy()
  expect(within(rejSection).getByText('post-hoc audit')).toBeTruthy()
  expect(within(rejSection).getByText('adv_table_0004')).toBeTruthy()
})
