import { useEffect, useState } from 'react'
import { Code } from './highlight'
import { call } from './http'

type Perf = { samples: number[]; warmup_samples: number[]; median: number; mean: number; stdev: number; cv: number; minimum: number; maximum: number; reliable: boolean } | null
type Tests = { passed: number; failed: number; errors: number; skipped?: number; complete: boolean } | null
type Verification = {
  verdict: string; reasons: string[]; speedup: number | null; runtime_reduction_percent: number | null; observed_speedup_band: number[] | null; minimum_speedup: number
  baseline: { id: string; valid: boolean; cache_hit: boolean; performance: Perf; tests: Tests }; candidate: { performance: Perf; tests: Tests }
}
type Change = { path: string; added: number; removed: number; symbols: string[] }
type Candidate = {
  attempt: number; hypothesis_id: string; patch_digest: string; host_verdict: string; reason: string; speedup: number | null; patch: string | null
  changes: Change[]; initial_verification: Verification | null; independently_confirmed: boolean; selected: boolean; downloadable: boolean
}
type Hypothesis = { id: string; observation: string; mechanism: string; risk: string }
type DifferentialMismatch = { case_id: string; kind: string; baseline_summary: string; candidate_summary: string; tags: string[] }
type DifferentialVerdictData = {
  status: string; seed: number; corpus_sha256: string; cases_total: number; cases_compared: number
  mismatches_total: number; mismatches_sample: DifferentialMismatch[]; baseline_repeatable: boolean
  limitations: string[]; reason: string
}
type DifferentialGateData = {
  policy: string; host_verdict: string; effective_verdict: string; export_allowed: boolean
  confirmation_level: string; is_post_hoc_audit: boolean; reason: string
  differential: DifferentialVerdictData | null
}
export type ReportData = {
  repository_id: string; run_id: string
  summary: { repository: string; revision: string; task: string; status: string; host_verdict: string | null; stage: string; independently_verified: boolean; confirmation_level?: 'not_confirmed' | 'test_confirmed' | 'differential_confirmed'; confirmed_speedup: number | null; runtime_reduction_percent: number | null; tests: Tests; total_seconds: number | null; provider: string; model: string; minimum_speedup: number }
  investigation: {
    findings: { bottleneck: string; observations: string[]; hypotheses: Hypothesis[]; uncertainty: string } | null
    hotspots: { name: string; path: string; line: number; total_calls: number; self_seconds: number; cumulative_seconds: number; self_fraction: number }[]
    retrieval: { searches: { query: string; status: string; method: string; hits: number }[]; source_reads: { id: string; path: string; line: number }[]; tool_counts: Record<string, number>; denied: { tool: string; reason: string }[] }
    selections: { hypothesis: string; attempt: number; reason: string }[]
  }
  candidates: Candidate[]; confirmation: Verification | null; differential?: DifferentialGateData | null
  accounting: Record<string, number | string | null | Record<string, number>>
  workflow: { tool_calls: number; denied_operations: number; error_type: string | null; error_message: string | null }
  limitations: string[]; accepted_patch_available: boolean
}

const x = (v?: number | null) => (v == null ? 'n/a' : `${v.toFixed(3)}×`)
const s = (v?: number | null, digits = 4) => (v == null ? 'n/a' : `${v.toFixed(digits)} s`)
const pct = (v?: number | null) => (v == null ? 'n/a' : `${(v * 100).toFixed(2)}%`)
const usd = (v: unknown, digits = 5) => (typeof v === 'number' ? `$${v.toFixed(digits)}` : 'n/a')
const tests = (t: Tests) => (t ? `${t.passed} passed, ${t.failed} failed, ${t.errors} errors${t.skipped ? `, ${t.skipped} skipped` : ''}${t.complete ? '' : ' (incomplete)'}` : 'n/a')
const base = (r: { repository_id: string; run_id: string }) => `/api/v1/studio/repositories/${r.repository_id}/runs/${r.run_id}`

function outcome(summary: ReportData['summary']): { text: string; tone: string } {
  if (summary.independently_verified) return { text: `Accepted and independently confirmed: ${x(summary.confirmed_speedup)} faster`, tone: 'good' }
  if (summary.stage === 'no_candidate') return { text: `No candidate patch was verified (run status: ${summary.status}). No speedup is claimed.`, tone: 'warn' }
  if (summary.stage === 'independent_confirmation') return { text: `Not confirmed: the independent confirmation verdict was ${summary.host_verdict} (run status: ${summary.status}). No speedup is claimed.`, tone: 'bad' }
  return { text: `Not accepted: the best host verdict was ${summary.host_verdict ?? 'none'} (run status: ${summary.status}). No speedup is claimed.`, tone: summary.host_verdict === 'inconclusive' ? 'warn' : 'bad' }
}

export function OptimizationReport({ repositoryId, runId, onClose }: { repositoryId: string; runId: string; onClose: () => void }) {
  const [data, setData] = useState<ReportData | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    setData(null); setError('')
    call<ReportData>(`repositories/${repositoryId}/runs/${runId}/report`).then(setData).catch(e => setError(String(e)))
  }, [repositoryId, runId])
  if (error) return <section className="report" aria-label="Optimization report"><p className="studio-warn" role="alert">{error}</p><button className="ws-btn" onClick={onClose}>Close report</button></section>
  if (!data) return <section className="report" aria-label="Optimization report"><p role="status">Validating run artifacts…</p></section>
  return <ReportView data={data} onClose={onClose} />
}

const verificationLevel = (summary: ReportData['summary']): string => {
  const level = summary.confirmation_level ?? (summary.independently_verified ? 'test_confirmed' : 'not_confirmed')
  if (level === 'differential_confirmed') return 'Differential-confirmed (empirical, not proof)'
  if (level === 'test_confirmed') return 'Test-confirmed (tests only)'
  return 'Not confirmed'
}

export function ReportView({ data, onClose }: { data: ReportData; onClose: () => void }) {
  const { summary, investigation, candidates, confirmation, accounting, differential } = data
  const result = outcome(summary)
  const findings = investigation.findings
  return <section className="report" aria-label="Optimization report">
    <div className="report-head">
      <div>
        <h1>Optimization report: {summary.repository}</h1>
        <p className="muted">Run <code>{data.run_id}</code> · revision <code>{summary.revision}</code> · task {summary.task}</p>
        <p className={`report-verdict ${result.tone}`} role="status">{result.text}</p>
      </div>
      <div className="studio-actions">
        <a className="ws-btn" href={`${base(data)}/report.md`} download>Download engineering report (.md)</a>
        <button className="ws-btn" onClick={onClose}>Close report</button>
      </div>
    </div>

    <h2>Summary</h2>
    <dl className="studio-summary">
      <div><dt>Final host verdict</dt><dd>{summary.host_verdict ?? 'none'} ({summary.stage.replaceAll('_', ' ')})</dd></div>
      <div><dt>Verification level</dt><dd>{verificationLevel(summary)}</dd></div>
      <div><dt>Independently confirmed speedup</dt><dd>{summary.independently_verified ? x(summary.confirmed_speedup) : 'none claimed'}</dd></div>
      <div><dt>Runtime reduction</dt><dd>{summary.runtime_reduction_percent == null ? 'n/a' : `${summary.runtime_reduction_percent.toFixed(2)}%`}</dd></div>
      <div><dt>Correctness tests (confirmation)</dt><dd>{tests(summary.tests)}</dd></div>
      <div><dt>Duration</dt><dd>{summary.total_seconds == null ? 'n/a' : `${summary.total_seconds.toFixed(2)} s`}</dd></div>
      <div><dt>Model</dt><dd>{summary.provider} · {summary.model}</dd></div>
      <div><dt>LLM exposure increase</dt><dd>{usd(accounting.llm_run_increase_usd)} ({String(accounting.model_requests)} model requests; adapter estimate)</dd></div>
      <div><dt>SIE exposure increase</dt><dd>{usd(accounting.sie_run_increase_usd)} · unresolved reservations added: {String(accounting.sie_unresolved_added ?? 'n/a')} ({String(accounting.sie_unresolved_after ?? 'n/a')} cumulative, from earlier runs)</dd></div>
    </dl>
    <p className="muted">{String(accounting.note)}</p>

    <h2>Investigation</h2>
    <h3>Runtime hotspots <span className="report-label">host profile</span></h3>
    {investigation.hotspots.length ? <table><thead><tr><th>Function</th><th>Location</th><th>Calls</th><th>Self</th><th>Cumulative</th><th>Self share</th></tr></thead><tbody>
      {investigation.hotspots.map((h, i) => <tr key={i}><td>{h.name}</td><td><code>{h.path}:{h.line}</code></td><td>{h.total_calls?.toLocaleString()}</td><td>{s(h.self_seconds)}</td><td>{s(h.cumulative_seconds)}</td><td>{pct(h.self_fraction)}</td></tr>)}</tbody></table> : <p className="muted">No profile was recorded.</p>}
    <h3>Superlinked retrieval and source reads <span className="report-label">host journal</span></h3>
    <ul>{investigation.retrieval.searches.map((q, i) => <li key={i}>{q.method} search, {q.hits} hits ({q.status}): <span className="muted">{q.query}</span></li>)}</ul>
    <p>Source read by the agent: {investigation.retrieval.source_reads.map(r => `${r.path}:${r.line}`).join(', ') || 'none'}</p>
    <p className="muted">Tool calls: {Object.entries(investigation.retrieval.tool_counts).map(([k, v]) => `${k} ${v}`).join(' · ')} · denied: {investigation.retrieval.denied.length}</p>
    <h3>Bottleneck and hypotheses <span className="report-label model">model-generated, not authoritative</span></h3>
    {findings ? <>
      <p>{findings.bottleneck}</p>
      {findings.hypotheses.map(h => <div key={h.id} className="candidate"><strong>{h.id}</strong>{investigation.selections.some(sel => sel.hypothesis === h.id) ? <span className="report-label">selected for a candidate</span> : null}
        <p><strong>Evidence:</strong> {h.observation}</p><p><strong>Mechanism:</strong> {h.mechanism}</p>{h.risk && <p><strong>Risk:</strong> {h.risk}</p>}</div>)}
      {findings.uncertainty && <p className="muted"><strong>Stated uncertainty:</strong> {findings.uncertainty}</p>}
    </> : <p className="muted">No investigation findings were recorded.</p>}

    <h2>Code changes</h2>
    {candidates.length === 0 && <p className="muted">No candidate patch was generated.</p>}
    {candidates.map(c => <CandidateCard key={c.patch_digest} data={data} candidate={c} />)}

    <h2>Verification</h2>
    {candidates.filter(c => c.initial_verification).map(c => <MeasurementTable key={c.patch_digest} title={`Initial verification of candidate ${c.attempt}`} v={c.initial_verification!} />)}
    {confirmation ? <MeasurementTable title="Independent confirmation (fresh baseline)" v={confirmation} /> : <p className="muted">No independent confirmation was run.</p>}

    {differential && <section aria-label="Differential verification">
      <h2>Differential verification</h2>
      <p>
        Policy <code>{differential.policy}</code> · effective verdict <strong>{differential.effective_verdict}</strong> · export allowed: {differential.export_allowed ? 'yes' : 'no'}
        {differential.is_post_hoc_audit && <span className="report-label">post-hoc audit</span>}
      </p>
      <p className="muted">{differential.reason}</p>
      {differential.differential && <>
        <dl className="studio-summary">
          <div><dt>Differential status</dt><dd>{differential.differential.status}</dd></div>
          <div><dt>Cases compared</dt><dd>{differential.differential.cases_compared} / {differential.differential.cases_total}</dd></div>
          <div><dt>Mismatches</dt><dd>{differential.differential.mismatches_total}</dd></div>
          <div><dt>Baseline repeatable</dt><dd>{differential.differential.baseline_repeatable ? 'yes' : 'no'}</dd></div>
          <div><dt>Seed</dt><dd><code>{differential.differential.seed}</code></dd></div>
          <div><dt>Corpus sha256</dt><dd><code>{differential.differential.corpus_sha256}</code></dd></div>
        </dl>
        {differential.differential.mismatches_sample.length > 0 && <table>
          <thead><tr><th>Case</th><th>Kind</th><th>Tags</th><th>Baseline</th><th>Candidate</th></tr></thead>
          <tbody>{differential.differential.mismatches_sample.map(m => <tr key={m.case_id}>
            <td><code>{m.case_id}</code></td><td>{m.kind}</td><td>{m.tags.join(', ') || 'none'}</td>
            <td><code>{m.baseline_summary}</code></td><td><code>{m.candidate_summary}</code></td>
          </tr>)}</tbody>
        </table>}
        {differential.differential.limitations.length > 0 && <ul>{differential.differential.limitations.map(lim => <li key={lim}>{lim}</li>)}</ul>}
      </>}
    </section>}

    <h2>Limitations</h2>
    <ul>{data.limitations.map(l => <li key={l}>{l}</li>)}</ul>
  </section>
}

function CandidateCard({ data, candidate: c }: { data: ReportData; candidate: Candidate }) {
  const accepted = c.independently_confirmed
  const label = accepted ? 'Accepted · independently confirmed' : c.host_verdict === 'accepted' ? 'Initially accepted · not confirmed' : `Rejected: ${c.host_verdict.replaceAll('_', ' ')}`
  return <article className={`candidate ${accepted ? 'accepted' : 'rejected'}`} aria-label={`Candidate ${c.attempt}`}>
    <h3>Candidate {c.attempt} <span className={`report-verdict ${accepted ? 'good' : c.host_verdict === 'accepted' ? 'warn' : 'bad'}`}>{label}</span>{c.selected && <span className="report-label">selected</span>}</h3>
    <p>Hypothesis {c.hypothesis_id} · host reason: {c.reason || 'n/a'}{c.speedup != null ? ` · initial speedup ${x(c.speedup)}` : ''}</p>
    <p className="file-meta">Patch digest <code>{c.patch_digest}</code></p>
    {c.changes.length > 0 && <ul>{c.changes.map(f => <li key={f.path}><code>{f.path}</code> (+{f.added} −{f.removed}){f.symbols.length ? ` · ${f.symbols.join(', ')}` : ''}</li>)}</ul>}
    {c.patch && <Code text={c.patch} language="diff" label={`Candidate ${c.attempt} diff`} />}
    {c.downloadable && <a className={accepted ? 'ws-btn primary' : 'ws-btn'} href={`${base(data)}/patches/${c.patch_digest}.patch`} download>
      {accepted ? 'Download confirmed patch' : 'Download unconfirmed candidate (review only)'}</a>}
    <p className="muted">PerfPilot never applies patches to your repository.</p>
  </article>
}

function PerfCells({ p }: { p: Perf }) {
  if (!p) return <td colSpan={4}>n/a</td>
  return <><td>{s(p.median)}</td><td>{pct(p.cv)}</td><td className="samples">{p.samples.map(v => v.toFixed(4)).join(', ')}</td><td className="samples">{p.warmup_samples.map(v => v.toFixed(4)).join(', ')}</td></>
}

function MeasurementTable({ title, v }: { title: string; v: Verification }) {
  const band = v.observed_speedup_band
  return <div aria-label={title}>
    <h3>{title}</h3>
    <p>Host verdict <strong>{v.verdict}</strong> · speedup {x(v.speedup)} · observed band {band ? `${band[0].toFixed(3)}×–${band[1].toFixed(3)}×` : 'n/a'} (minimum {v.minimum_speedup}×) · {v.reasons.join('; ')}</p>
    <table><thead><tr><th /><th>Median</th><th>CV</th><th>Timing samples (s)</th><th>Warmups (s)</th><th>Tests</th></tr></thead><tbody>
      <tr><th>Baseline{v.baseline.cache_hit ? ' (cached)' : ' (fresh)'}</th><PerfCells p={v.baseline.performance} /><td>{tests(v.baseline.tests)}</td></tr>
      <tr><th>Candidate</th><PerfCells p={v.candidate.performance} /><td>{tests(v.candidate.tests)}</td></tr>
    </tbody></table>
  </div>
}

export type HistoryItem = { repository_id: string; title: string; repository: string; run_id: string; status: string; final_verdict: string | null; final_speedup: number | null; attempts: number; model: string; total_seconds: number | null; completed_at: number }

export function InvestigationHistory({ onOpen, refreshKey }: { onOpen: (repo: string, run: string) => void; refreshKey: string }) {
  const [items, setItems] = useState<HistoryItem[] | null>(null)
  useEffect(() => { call<{ items: HistoryItem[] }>('investigations').then(d => setItems(d.items)).catch(() => setItems([])) }, [refreshKey])
  return <details className="history" open={!!items?.length}>
    <summary>Completed local investigations ({items?.length ?? '…'})</summary>
    {items && items.length === 0 ? <p className="muted">No completed custom-repository investigations yet.</p> : items && <table><thead><tr><th>Repository</th><th>Run</th><th>Outcome</th><th>Attempts</th><th>Finished</th><th /></tr></thead><tbody>
      {items.map(r => <tr key={r.run_id}><td>{r.title}<br /><span className="muted">{r.repository}</span></td><td><code>{r.run_id.slice(0, 8)}</code></td>
        <td>{r.status}{r.final_verdict ? ` · ${r.final_verdict}` : ''}{r.final_verdict === 'accepted' && r.final_speedup ? ` · ${r.final_speedup.toFixed(3)}×` : ''}</td><td>{r.attempts}</td>
        <td>{new Date(r.completed_at * 1000).toLocaleString()}</td><td><button className="ws-btn" onClick={() => onOpen(r.repository_id, r.run_id)}>Open report</button></td></tr>)}</tbody></table>}
  </details>
}
