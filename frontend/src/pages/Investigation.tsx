import { useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import * as Tabs from '@radix-ui/react-tabs'
import { ChevronRight, FileCode2, Play, UserCheck } from 'lucide-react'
import {
  useCandidate, useCandidates, useProfile, useRun, useRunRetrieval, useSource, useTimeline,
  type CandidateSummary, type Event, type Investigation, type Verification,
} from '../api'
import { count, environment, fmt, offset, provider, seconds, short, status, times, verdictStatus, words, type Status } from '../format'
import { AnnotationPanel, ReviewTable } from '../demos'
import { PIPELINE, STORIES, type PhaseId } from '../stories'
import { BandChart, BeforeAfter, Disclosure, QueryState, SampleStrip, StatusPill } from '../ui'

// ---------- Timeline ----------

const TOOL_LABELS: Record<string, string> = {
  read_source: 'Read source code', get_call_context: 'Inspected callers and callees', get_profile: 'Queried the profile',
  lookup_symbol: 'Looked up a symbol', search_code: 'Searched the code',
}

type Described = { title: string; detail?: string; meta: [string, string][] }

export function describe(event: Event): Described {
  const meta: [string, string][] = []
  const add = (label: string, value: unknown) => { if (value !== undefined && value !== null && value !== '') meta.push([label, String(value)]) }
  switch (event.event) {
    case 'prepare': return { title: 'Prepared the isolated environment', meta }
    case 'baseline':
      add('Tests passed', event.tests_passed); add('Median', event.median_seconds != null ? seconds(event.median_seconds) : undefined)
      add('Variation (CV)', event.cv != null ? `${fmt(event.cv * 100)}%` : undefined); add('Valid', event.valid)
      return { title: 'Measured the original code', detail: meta.length ? meta.slice(0, 2).map(([k, v]) => `${k}: ${v}`).join(' · ') : 'Details are not in this journal.', meta }
    case 'profile':
      add('Status', event.status)
      return { title: 'Profiled the workload', detail: event.hotspots?.slice(0, 3).map(h => `${h.name} ${seconds(h.self_seconds)}`).join(' · '), meta }
    case 'search':
      add('Method', event.method); add('Results', event.hits); add('Status', event.status)
      return { title: 'Searched the code with SIE', detail: event.query, meta }
    case 'tool': {
      const result = event.result || {}
      const detail = result.path ? `${result.path}:${result.line ?? ''}` : event.query || undefined
      Object.entries(result).filter(([k]) => k !== 'path' && k !== 'line').forEach(([k, v]) => add(words(k), v))
      add('Response bytes', event.response_bytes)
      return { title: TOOL_LABELS[event.tool || ''] || words(event.tool || 'tool call'), detail, meta }
    }
    case 'model_response':
      add('Purpose', event.phase); add('Requests so far', event.requests); add('Seconds', event.elapsed_seconds)
      Object.entries(event.tokens || {}).forEach(([k, v]) => add(`${words(k)} tokens`, count(v)))
      return { title: 'Model responded', detail: event.response_type ? words(event.response_type) : undefined, meta }
    case 'investigation': return { title: 'Recorded a diagnosis', detail: event.hypotheses?.length ? `Hypotheses: ${event.hypotheses.join(', ')}` : undefined, meta }
    case 'candidate': return { title: 'Proposed a patch', detail: event.hypothesis ? `For hypothesis ${event.hypothesis}` : undefined, meta }
    case 'candidate_validated': add('Digest', event.patch_digest?.slice(0, 16)); return { title: 'Host checked the patch format', detail: event.paths?.join(', '), meta }
    case 'candidate_denied':
    case 'tool_denied': return { title: 'Host denied the request', detail: event.reason, meta }
    case 'verification':
    case 'final_verification':
      add('Speedup', event.speedup != null ? times(event.speedup, 3) : undefined); add('Tests passed', event.tests_passed); add('Tests failed', event.tests_failed)
      add('Observed range', event.observed_speedup_band ? event.observed_speedup_band.map(v => times(v, 3)).join(' – ') : undefined)
      return { title: event.event === 'verification' ? 'Host verified the patch' : 'Host confirmed again from a fresh baseline', detail: [event.verdict ? `Verdict: ${words(event.verdict)}` : null, ...meta.slice(0, 2).map(([k, v]) => `${k.toLowerCase()} ${v}`)].filter(Boolean).join(' · ') || undefined, meta }
    case 'opportunities':
      add('Partial profile', event.partial); add('Caller-context search', event.caller_query)
      return { title: 'Host analyzed caller chains in the profile', detail: event.leads?.length ? `${event.leads.length} inferred leads: ${[...new Set(event.leads)].map(words).join(', ')}` : 'No leads', meta }
    case 'hypothesis_reviews':
      return { title: 'Agent reviewed its own hypotheses (advisory)', detail: `${event.reviewed?.length ?? 0} reviewed · host flags: ${Object.values(event.flags ?? {}).flat().length || 'none'}`, meta }
    case 'hypothesis_selected':
      add('Attempt', event.attempt)
      return { title: 'Host selected a hypothesis for the next patch', detail: event.hypothesis ? `${event.hypothesis} · ${words(event.reason ?? '')}` : words(event.reason ?? ''), meta }
    case 'run_completed':
      add('Final speedup', event.final_speedup != null ? times(event.final_speedup, 3) : undefined); add('Seconds', event.total_seconds)
      return { title: 'Run completed', detail: event.status ? `Status: ${words(event.status)}` : undefined, meta }
    default: return { title: words(event.event), detail: event.reason, meta }
  }
}

/** Assign each recorded event to a story phase. Structural stage markers are omitted. */
export function phases(events: Event[]): { id: PhaseId; events: Event[] }[] {
  const groups: Record<PhaseId, Event[]> = { problem: [], discovery: [], optimization: [], verification: [], result: [] }
  let diagnosed = false
  for (const event of events) {
    const kind = event.event
    if (kind === 'stage_started' || kind === 'model_termination_claim') continue
    if (kind === 'investigation') diagnosed = true
    if (['prepare', 'baseline', 'profile', 'profile_failed'].includes(kind)) groups.problem.push(event)
    else if (kind === 'opportunities' || kind === 'hypothesis_reviews') groups.discovery.push(event)
    else if (['verification', 'final_verification'].includes(kind)) groups.verification.push(event)
    else if (kind === 'run_completed') groups.result.push(event)
    else if (kind === 'search' || kind === 'investigation' || (!diagnosed && (kind === 'tool' || kind === 'model_response'))) groups.discovery.push(event)
    else groups.optimization.push(event)
  }
  return PIPELINE.map(step => ({ id: step.id, events: groups[step.id] }))
}

/** Consecutive tool calls collapse into one expandable group. */
function grouped(events: Event[]) {
  const out: (Event | Event[])[] = []
  for (const event of events) {
    const last = out.at(-1)
    if (event.event === 'tool' && Array.isArray(last)) last.push(event)
    else out.push(event.event === 'tool' ? [event] : event)
  }
  return out
}

function EventItem({ event, start }: { event: Event; start?: string }) {
  const d = describe(event)
  const denied = event.event.endsWith('_denied')
  const body = <>
    <span className="event-time">{offset(event.at, start) ?? ''}</span>
    <span className="event-text"><strong className={denied ? 'tone-bad' : undefined}>{d.title}</strong>{d.detail && <span className="event-detail">{d.detail}</span>}</span>
  </>
  if (!d.meta.length) return <li className="event">{body}</li>
  return <li className="event"><details><summary>{body}</summary><dl className="event-meta">{d.meta.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl></details></li>
}

export function Timeline({ runId, terminal, verdict }: { runId: string; terminal: string; verdict?: Status }) {
  const q = useTimeline(runId)
  if (!q.data) return <QueryState error={q.error} />
  const events = q.data
  const start = events.find(e => e.at)?.at
  return <div className="timeline">
    <p className="muted small">{events.length} recorded events. Times are offsets from the first event. Select an item to see its recorded details.</p>
    <ol className="phases">
      {phases(events).map((phase, i) => {
        const step = PIPELINE[i]
        const tools = phase.events.filter(e => e.event === 'tool').length
        return <li key={phase.id} className="phase">
          <div className="phase-head"><span className="phase-num">{i + 1}</span><div><h3>{step.title}</h3><p>{step.text}</p></div></div>
          {phase.events.length ? <ul className="events">
            {grouped(phase.events).map((item, j) => Array.isArray(item)
              ? <li key={j} className="event tool-group"><Disclosure summary={`${item.length} tool call${item.length > 1 ? 's' : ''}`} hint={Object.entries(item.reduce<Record<string, number>>((acc, e) => ({ ...acc, [e.tool || 'tool']: (acc[e.tool || 'tool'] || 0) + 1 }), {})).map(([k, v]) => `${TOOL_LABELS[k] || k} ×${v}`).join(' · ')}>
                <ul className="events nested">{item.map((e, k) => <EventItem key={k} event={e} start={start} />)}</ul>
              </Disclosure></li>
              : <EventItem key={j} event={item} start={start} />)}
          </ul> : <p className="muted small phase-empty">{phase.id === 'result' ? 'No completion event was recorded in this journal.' : 'No events recorded for this step.'}</p>}
          {phase.id === 'result' && <div className="terminal"><StatusPill status={verdict ?? (terminal === 'accepted' ? 'Verified' : 'Rejected')} label={`Host workflow status: ${words(terminal)}`} /></div>}
          {phase.id === 'discovery' && tools > 0 && <span className="sr-only">{tools} tool calls</span>}
        </li>
      })}
    </ol>
  </div>
}

// ---------- Patch ----------

/** Unified diff with old and new line numbers. Text is rendered, never parsed as HTML. */
export function Diff({ patch }: { patch: string }) {
  let oldLine = 0
  let newLine = 0
  const rows = patch.replace(/\n$/, '').split('\n').map(line => {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line)
    if (hunk) { oldLine = Number(hunk[1]); newLine = Number(hunk[2]); return { kind: 'hunk', line, a: '', b: '' } }
    if (line.startsWith('diff --git') || line.startsWith('---') || line.startsWith('+++')) return { kind: 'file', line, a: '', b: '' }
    if (line.startsWith('+')) return { kind: 'add', line, a: '', b: String(newLine++) }
    if (line.startsWith('-')) return { kind: 'remove', line, a: String(oldLine++), b: '' }
    return { kind: '', line, a: String(oldLine++), b: String(newLine++) }
  })
  return <div className="diff" role="region" aria-label="Generated unified diff" tabIndex={0}>
    <table><tbody>{rows.map((row, i) => <tr key={i} className={row.kind}>
      <td className="ln">{row.a}</td><td className="ln">{row.b}</td><td className="code">{row.line || ' '}</td>
    </tr>)}</tbody></table>
  </div>
}

function chooseDefault(items: CandidateSummary[]) {
  // Prefer the accepted patch, then the last one the host actually measured.
  const accepted = items.filter(c => c.verdict === 'accepted')
  const measured = items.filter(c => c.verdict !== 'invalid_patch' && c.verdict !== 'patch_rejected')
  return (accepted.at(-1) ?? measured.at(-1) ?? items.at(-1))?.id ?? null
}

function CandidatePicker({ items, chosen, onChoose }: { items: CandidateSummary[]; chosen: number; onChoose: (id: number) => void }) {
  if (items.length < 2) return null
  return <div className="segmented" role="group" aria-label="Candidate patch">
    {items.map(item => <button key={item.id} aria-pressed={chosen === item.id} onClick={() => onChoose(item.id)}>
      Patch {item.id} <StatusPill status={verdictStatus(item.verdict)} label={words(item.verdict)} />
    </button>)}
  </div>
}

function useChosen(runId: string) {
  const [params, setParams] = useSearchParams()
  const list = useCandidates(runId)
  const requested = Number(params.get('candidate'))
  const items = list.data?.items ?? []
  const chosen = items.some(c => c.id === requested) ? requested : chooseDefault(items)
  const choose = (id: number) => { const next = new URLSearchParams(params); next.set('candidate', String(id)); setParams(next, { replace: true }) }
  return { list, items, chosen, choose }
}

function PatchTab({ runId }: { runId: string }) {
  const { list, items, chosen, choose } = useChosen(runId)
  const detail = useCandidate(runId, chosen)
  if (!list.data) return <QueryState error={list.error} />
  if (!items.length || chosen === null) return <div className="state">No candidate patch was recorded.</div>
  return <div className="stack">
    <CandidatePicker items={items} chosen={chosen} onChoose={choose} />
    {detail.data ? <>
      <div className="patch-head">
        <div><h3>Patch {detail.data.id} · hypothesis {detail.data.hypothesis_id}</h3><p className="muted small">Exact diff generated by the model. SHA-256 <code>{detail.data.digest.slice(0, 16)}…</code></p></div>
        <StatusPill status={verdictStatus(detail.data.verdict)} label={words(detail.data.verdict)} />
      </div>
      {detail.data.verdict !== 'accepted' && <p className="callout">Host reason: {detail.data.reason}</p>}
      <Diff patch={detail.data.patch} />
      <p className="muted small">The patch was applied only inside verification containers. It has not been applied to any repository.</p>
    </> : <QueryState error={detail.error} />}
  </div>
}

// ---------- Proof ----------

function Correctness({ value }: { value: Record<string, number> | null }) {
  if (!value) return <p className="muted">No correctness result was recorded.</p>
  const failed = (value.failed ?? 0) + (value.errors ?? 0)
  return <dl className="facts compact">
    <div><dt>Passed</dt><dd className={failed === 0 && value.passed ? 'tone-good' : undefined}>{count(value.passed)}</dd></div>
    <div><dt>Failed</dt><dd>{count(value.failed)}</dd></div>
    <div><dt>Errors</dt><dd>{count(value.errors)}</dd></div>
    <div><dt>Skipped</dt><dd>{count(value.skipped)}</dd></div>
    <div><dt>Expected failures</dt><dd>{count(value.xfailed)}</dd></div>
  </dl>
}

export function Measurement({ value, title }: { value: Verification | null; title: string }) {
  if (!value) return <div className="state">{title} was not performed or was not retained.</div>
  const base = value.baseline.performance
  const cand = value.performance
  const band = value.comparison.observed_speedup_band
  return <section className="proof-card">
    <div className="proof-head"><h3>{title}</h3><StatusPill status={verdictStatus(value.verdict)} label={words(value.verdict)} /></div>
    <h4>Correctness</h4>
    <Correctness value={value.correctness} />
    <h4>Performance</h4>
    {base && cand ? <>
      <BeforeAfter before={base.median} after={cand.median} format={seconds} caption="Median of the timed repetitions" confirmed={value.verdict === 'accepted'} />
      <SampleStrip baseline={base.samples} candidate={cand.samples} format={seconds} />
      {band && <BandChart band={band} point={value.comparison.speedup} threshold={value.threshold} />}
      <p className="muted small">Variation (CV): before {fmt(base.cv * 100)}%, after {fmt(cand.cv * 100)}%. {base.samples.length} and {cand.samples.length} timed repetitions.</p>
    </> : <p className="muted">No candidate timing was recorded{value.comparison.reasons.length ? `: ${value.comparison.reasons.join('; ')}` : '.'}</p>}
  </section>
}

function ProofTab({ runId }: { runId: string }) {
  const { list, items, chosen, choose } = useChosen(runId)
  const detail = useCandidate(runId, chosen)
  if (!list.data) return <QueryState error={list.error} />
  if (!items.length || chosen === null) return <div className="state">No candidate patch was recorded.</div>
  const d = detail.data
  return <div className="stack">
    <CandidatePicker items={items} chosen={chosen} onChoose={choose} />
    {d ? <>
      <Measurement value={d.initial} title="1 · Initial verification" />
      <Measurement value={d.final} title="2 · Independent confirmation from a fresh baseline" />
      <section className="proof-card review">
        <div className="proof-head"><h3><UserCheck size={18} aria-hidden /> 3 · Human review</h3></div>
        <p>{d.final?.verdict === 'accepted' ? 'Confirmed and awaiting human review. PerfPilot never applies a patch to the host repository by itself.' : 'Not confirmed, so nothing is proposed for review. No patch was applied.'}</p>
      </section>
    </> : <QueryState error={detail.error} />}
  </div>
}

// ---------- Summary ----------

function SourceExcerpt({ runId, id }: { runId: string; id: string }) {
  const q = useSource(runId, id)
  if (q.isError) return <p className="muted small">No approved excerpt for this reference.</p>
  if (!q.data) return <QueryState />
  return <div className="excerpt"><code>{q.data.path}:{q.data.start_line}</code><pre>{q.data.source}</pre>{q.data.truncated && <small className="muted">Excerpt truncated at 8 KiB.</small>}</div>
}

function Findings({ run }: { run: Investigation }) {
  const [source, setSource] = useState<string | null>(null)
  if (!run.findings) return <p className="muted">Findings were not retained.</p>
  return <div className="stack">
    <div><h4>Observations</h4><ul className="bullets">{run.findings.observations.map((o, i) => <li key={i}>{o}</li>)}</ul></div>
    <div><h4>Hypotheses</h4>{run.findings.hypotheses.map(h => <article key={h.id} className="hypothesis">
      <strong>{h.id}</strong><p>{h.mechanism}</p><p className="muted small">Risk: {h.risk || 'Unspecified'}</p>
      {h.chunk_ids.length > 0 && <div className="chips">{h.chunk_ids.map(id => <button key={id} aria-pressed={source === id} onClick={() => setSource(source === id ? null : id)}><FileCode2 size={13} aria-hidden />Source {id.slice(0, 8)}</button>)}</div>}
      {source && h.chunk_ids.includes(source) && <SourceExcerpt runId={run.run_id} id={source} />}
    </article>)}</div>
    {run.findings.uncertainty && <div><h4>Stated uncertainty</h4><p>{run.findings.uncertainty}</p></div>}
  </div>
}

function ProfileTable({ runId }: { runId: string }) {
  const [sort, setSort] = useState<'self' | 'cumulative'>('self')
  const [open, setOpen] = useState<string | null>(null)
  const q = useProfile(runId, sort, 50)
  if (!q.data) return <QueryState error={q.error} />
  const edges = q.data.edges
  return <div className="stack">
    <div className="segmented" role="group" aria-label="Rank functions by">
      <button aria-pressed={sort === 'self'} onClick={() => setSort('self')}>Own time</button>
      <button aria-pressed={sort === 'cumulative'} onClick={() => setSort('cumulative')}>Including callees</button>
    </div>
    <div className="table-wrap"><table className="table">
      <thead><tr><th>Function</th><th>Calls</th><th>Own time</th><th>Including callees</th></tr></thead>
      <tbody>{q.data.items.map(row => {
        const id = row.identity.id
        const expanded = open === id
        const related = edges.filter(edge => edge.caller_id === id || edge.callee_id === id).slice(0, 12)
        return [<tr key={id}>
          <td><button className="row-toggle" aria-expanded={expanded} onClick={() => setOpen(expanded ? null : id)}><strong>{row.identity.name}</strong><small>{row.identity.repository_path || 'outside the repository'}:{row.identity.line}</small></button></td>
          <td>{count(row.total_calls)}</td><td>{seconds(row.self_seconds)}</td><td>{seconds(row.cumulative_seconds)}</td>
        </tr>, expanded && <tr key={`${id}-detail`} className="row-detail"><td colSpan={4}>
          <h4>Direct calls</h4>
          {related.length ? <ul className="bullets">{related.map((edge, i) => <li key={i}>{edge.caller_id === id ? 'Calls' : 'Called by'} <code>{edge.caller_id === id ? edge.callee_name : edge.caller_name}</code> · {count(edge.total_calls)} calls</li>)}</ul> : <p className="muted small">No direct call relationships were retained.</p>}
          <h4>Source</h4>
          <SourceExcerpt runId={runId} id={id} />
        </td></tr>]
      })}</tbody>
    </table></div>
    <p className="muted small">Top {q.data.items.length} of {count(q.data.total)} profiled functions{q.data.truncated ? '; profile truncated' : ''}. Select a function for its direct calls and source.</p>
  </div>
}

function Searches({ runId }: { runId: string }) {
  const q = useRunRetrieval(runId)
  if (!q.data) return <QueryState error={q.error} />
  if (!q.data.traces.length) return <p className="muted">No code search in this run can be matched to its recorded search trace. <Link className="text-link" to="/evaluation#retrieval">See the retrieval evaluation</Link>.</p>
  return <div className="stack">{q.data.traces.map((trace, i) => <div key={i} className="trace">
    <p className="trace-query">“{trace.query}”</p>
    <p className="muted small">{words(trace.method)} · {fmt(trace.latency.total_seconds, 2)} s · {Object.values(trace.models).join(' + ')}</p>
    <ol className="trace-hits">{trace.hits.map(hit => <li key={hit.chunk.id}><code>{hit.chunk.path}:{hit.chunk.start_line}</code></li>)}</ol>
  </div>)}</div>
}

function SummaryTab({ run }: { run: Investigation }) {
  const story = STORIES[run.task]
  const profile = useProfile(run.run_id)
  const top = profile.data?.items[0]
  const o = run.outcome
  const s = status(o)
  const steps = [
    { title: 'Problem', body: story?.problem, evidence: [`${count(o.baseline_correctness_passes)} tests passed on the original code`, o.baseline_median_seconds != null ? `median workload time ${seconds(o.baseline_median_seconds)}` : null, top ? `top function by own time: ${top.identity.name}` : null] },
    { title: 'Discovery', body: run.findings?.bottleneck, label: 'Agent’s diagnosis (model-generated)', evidence: [o.tool_calls != null ? `${o.tool_calls} tool calls` : null, o.model_requests != null ? `${o.model_requests} model requests` : null, run.findings ? `${run.findings.hypotheses.length} hypotheses` : null] },
    { title: 'Optimization', body: story?.change, evidence: [story?.area, `${o.candidate_count} candidate patch${o.candidate_count === 1 ? '' : 'es'}`] },
    { title: 'Verification', body: o.verified ? 'The host ran the full test suite and the benchmark on the patched code, then repeated the measurement from a fresh baseline.' : story?.outcome ?? 'The patch did not pass every host check.', evidence: [o.final_correctness_passes != null ? `${count(o.final_correctness_passes)} tests passed with the patch` : null, o.observed_speedup_band ? `observed range ${o.observed_speedup_band.map(v => times(v, 3)).join(' – ')}` : null] },
    { title: 'Result', body: o.verified ? `Independently verified at ${times(o.speedup, 3)}. Awaiting human review; not applied.` : 'No speedup was confirmed. Nothing was applied.', evidence: [] },
  ]
  return <div className="stack">
    <ol className="story">
      {steps.map((step, i) => <li key={step.title} className={i === 4 ? `story-result ${s.toLowerCase()}` : undefined}>
        <span className="story-num">{i + 1}</span>
        <div>
          <h3>{step.title}</h3>
          {step.label && <div className="label">{step.label}</div>}
          {step.body ? <p>{step.body}</p> : <p className="muted">Not recorded.</p>}
          {step.evidence.filter(Boolean).length > 0 && <p className="evidence">{step.evidence.filter(Boolean).join(' · ')}</p>}
        </div>
      </li>)}
    </ol>
    {run.demonstration?.annotation && <section className="proof-card"><h3>{run.demonstration.annotation.title}</h3><p>{run.demonstration.annotation.headline}</p><AnnotationPanel note={run.demonstration.annotation} /></section>}
    <div className="disclosures">
      <Disclosure summary="Agent’s full findings" hint="Observations, hypotheses and source references">
        <p className="muted small">Model-generated. The host checked that every reference points to recorded profile rows or approved source.</p>
        <Findings run={run} />
      </Disclosure>
      {run.demonstration?.hypothesis_reviews && <Disclosure summary="Hypothesis self-review" hint="Categories, root-cause labels and stated preconditions (advisory)"><ReviewTable reviews={run.demonstration.hypothesis_reviews} /></Disclosure>}
      <Disclosure summary="Runtime profile" hint="Where the original code spent its time"><ProfileTable runId={run.run_id} /></Disclosure>
      <Disclosure summary="Code searches" hint="SIE queries and the files they returned"><Searches runId={run.run_id} /></Disclosure>
      <Disclosure summary="Run details" hint="Identifiers and environment">
        <dl className="facts compact">
          <div><dt>Run ID</dt><dd><code>{run.run_id}</code></dd></div>
          <div><dt>SymPy revision</dt><dd><code>{run.revision.slice(0, 12)}</code></dd></div>
          <div><dt>Model</dt><dd>{provider(run.provider)} {run.model}{run.demonstration?.reasoning ? ` (${run.demonstration.reasoning} reasoning)` : ''}</dd></div>
          {run.demonstration?.investigation_policy && <div><dt>Investigation policy</dt><dd>{run.demonstration.investigation_policy.toUpperCase()} (opt-in)</dd></div>}
          <div><dt>Environment</dt><dd>{environment(run.environment_label)}</dd></div>
          <div><dt>Workflow time</dt><dd>{seconds(run.duration_seconds)}</dd></div>
          <div><dt>Host status</dt><dd>{words(run.termination_reason)}</dd></div>
        </dl>
        {run.environment_label !== 'original_official_image' && o.prior_baseline_errors != null && <p className="muted small">The official image produced {count(o.prior_baseline_errors)} baseline test errors, so this task ran in a dependency-corrected image.</p>}
      </Disclosure>
    </div>
  </div>
}

// ---------- Page ----------

const LEGACY_TABS: Record<string, string> = { candidates: 'patch', findings: 'summary', profile: 'summary', retrieval: 'summary' }

export function InvestigationPage() {
  const { runId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const raw = params.get('tab') || 'summary'
  const tab = LEGACY_TABS[raw] ?? raw
  const q = useRun(runId)
  if (!q.data) return <QueryState error={q.error} />
  const run = q.data
  const story = STORIES[run.task]
  const demo = run.demonstration
  const o = run.outcome
  return <>
    <nav className="breadcrumb" aria-label="Breadcrumb"><Link to="/investigations">Investigations</Link><ChevronRight size={14} aria-hidden /><span>{short(run.task)}{demo ? ' · live run' : ''}</span></nav>
    <header className="page-header detail">
      <div className="eyebrow">{demo ? `Live run of benchmark task ${short(run.task)} · ${provider(run.provider)} · not counted as a new benchmark task` : `Benchmark task ${short(run.task)} · SymPy`}</div>
      <h1>{story?.title ?? run.task}</h1>
      <div className="detail-facts">
        <StatusPill status={status(o)} label={o.verified ? 'Independently verified' : status(o)} />
        {o.verified && <span><strong>{times(o.speedup, 3)}</strong> faster</span>}
        {o.final_correctness_passes != null && <span><strong>{count(o.final_correctness_passes)}</strong> tests passing</span>}
        {o.tool_calls != null && <span><strong>{o.tool_calls}</strong> tool calls</span>}
        {o.model_requests != null && <span><strong>{o.model_requests}</strong> model requests</span>}
        {demo && <span title={demo.accounting.charge_types?.llm === 'provider_reported' ? 'Model and SIE costs settled from provider billing headers' : 'Includes the estimated model cost and the provider-reported SIE cost'}><strong>${demo.accounting.total_increase_usd.toFixed(3)}</strong> recorded inference cost</span>}
      </div>
      <Link className="button primary watch" to={`/investigations/${run.run_id}/replay`}><Play size={16} aria-hidden />Watch investigation</Link>
    </header>
    <Tabs.Root value={tab} onValueChange={value => setParams({ tab: value })}>
      <Tabs.List className="tabs" aria-label="Investigation sections">
        <Tabs.Trigger value="summary">Summary</Tabs.Trigger>
        <Tabs.Trigger value="timeline">Timeline</Tabs.Trigger>
        <Tabs.Trigger value="patch">Patch</Tabs.Trigger>
        <Tabs.Trigger value="proof">Proof</Tabs.Trigger>
      </Tabs.List>
      <Tabs.Content value="summary"><SummaryTab run={run} /></Tabs.Content>
      <Tabs.Content value="timeline"><Timeline runId={runId} terminal={run.termination_reason} verdict={status(o)} /></Tabs.Content>
      <Tabs.Content value="patch"><PatchTab runId={runId} /></Tabs.Content>
      <Tabs.Content value="proof"><ProofTab runId={runId} /></Tabs.Content>
    </Tabs.Root>
  </>
}
