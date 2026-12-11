import { useState } from 'react'
import { Link } from 'react-router'
import type { Candidate, Demonstration, Edge, Investigation, ProfileFunction, Trace } from '../api'
import { count, fmt, llmCharge, provider, seconds, times, usd, words } from '../format'
import { ReviewTable } from '../demos'
import { Diff, Measurement } from '../pages/Investigation'
import { QueryState } from '../ui'
import { candidateFor, type Revealed } from './replay'

/** Inspector panels. Each one receives only data its recorded event has already revealed. */

export function ProfilePanel({ items, edges, data, error }: { items?: ProfileFunction[]; edges?: Edge[]; data: Revealed['profile']; error?: Error | null }) {
  const [chosen, setChosen] = useState<string | null>(null)
  if (!items) return <QueryState error={error} label="Loading the recorded profile…" />
  const top = items.slice(0, 8)
  const max = Math.max(...top.map(f => f.self_seconds), 1e-9)
  const selected = top.find(f => f.identity.id === chosen) ?? top[0]
  const id = selected?.identity.id
  const callers = (edges ?? []).filter(e => e.callee_id === id).sort((a, b) => b.total_calls - a.total_calls).slice(0, 5)
  const callees = (edges ?? []).filter(e => e.caller_id === id).sort((a, b) => b.total_calls - a.total_calls).slice(0, 5)
  return <div className="stack">
    <p className="muted small">Baseline profile of the untouched code ({data?.status ?? 'recorded'}). Time is the function's own time. Select a row to see its direct callers and callees.</p>
    <ul className="ws-bars" aria-label="Hottest functions by own time">
      {top.map(f => <li key={f.identity.id}>
        <button aria-pressed={f.identity.id === id} onClick={() => setChosen(f.identity.id)}>
          <span className="ws-bar-label"><strong>{f.identity.name}</strong><small>{f.identity.repository_path ?? 'outside the repository'}:{f.identity.line}</small></span>
          <span className="ws-bar-track"><span style={{ width: `${f.self_seconds / max * 100}%` }} /></span>
          <span className="ws-bar-value">{seconds(f.self_seconds)}</span>
        </button>
      </li>)}
    </ul>
    {selected && <div className="ws-callers">
      <div><h4>Called by</h4>{callers.length ? <ul className="bullets">{callers.map((e, i) => <li key={i}><code>{e.caller_name}</code> · {count(e.total_calls)} calls</li>)}</ul> : <p className="muted small">No caller retained.</p>}</div>
      <div><h4>Calls</h4>{callees.length ? <ul className="bullets">{callees.map((e, i) => <li key={i}><code>{e.callee_name}</code> · {count(e.total_calls)} calls</li>)}</ul> : <p className="muted small">No callee retained.</p>}</div>
    </div>}
  </div>
}

export function RetrievalPanel({ r, traces, error }: { r: Revealed; traces?: Trace[]; error?: Error | null }) {
  if (!traces) return <QueryState error={error} label="Loading recorded searches…" />
  return <div className="stack">
    <p className="muted small">Every search below ran on Superlinked SIE: lexical and dense candidates fused, then reranked by a Superlinked reranker.</p>
    {r.searches.map((event, i) => {
      const trace = traces.find(t => t.query === event.query || (event.query ? t.query.startsWith(event.query) : false))
      return <article key={i} className="trace ws-trace">
        <p className="trace-query">“{trace?.query ?? event.query}”</p>
        <p className="muted small">{words(event.method ?? 'search')} · {event.hits ?? 0} hits{trace ? ` · ${seconds(trace.latency.total_seconds)}` : ''}{trace ? ` · ${Object.values(trace.models).join(' + ')}` : ''}</p>
        {trace ? <ol className="trace-hits">
          {trace.hits.slice(0, 6).map((h, j) => <li key={j}><code>{h.chunk.path}:{h.chunk.start_line}</code><span className="muted small"> · rerank #{h.reranked_rank ?? '–'} · dense #{h.dense_rank ?? '–'} · keyword #{h.lexical_rank ?? '–'}</span></li>)}
        </ol> : <p className="muted small">The full search trace for this query was not retained.</p>}
      </article>
    })}
  </div>
}

export function HypothesesPanel({ r, run }: { r: Revealed; run: Investigation }) {
  const reviews = run.demonstration?.hypothesis_reviews
  return <div className="stack">
    {r.investigation && run.findings ? <>
      <div><h4>Model diagnosis <span className="ws-authority">model-generated · references host-validated</span></h4>
        <p>{run.findings.bottleneck}</p>
      </div>
      {run.findings.hypotheses.map(h => <article key={h.id} className="hypothesis">
        <strong>{h.id}</strong><p>{h.mechanism}</p><p className="muted small">Stated risk: {h.risk || 'Unspecified'}</p>
      </article>)}
    </> : <p className="muted small">The model's reviews of its own hypotheses were recorded. The hypotheses themselves are recorded next.</p>}
    {r.reviews && reviews && <div><h4>Self-review <span className="ws-authority">advisory</span></h4><ReviewTable reviews={reviews} /></div>}
  </div>
}

export function PatchesPanel({ r, details }: { r: Revealed; details: (Candidate | undefined)[] }) {
  const digests = details.map(d => d?.digest ?? '')
  return <div className="stack">
    {r.patches.map((event, k) => {
      const n = candidateFor(event, k, digests)
      const c = n ? details[n - 1] : undefined
      const denied = event.event === 'candidate_denied'
      return <section key={k} className="proof-card">
        <div className="proof-head">
          <h3>Patch {k + 1}{c ? ` · hypothesis ${c.hypothesis_id}` : ''}</h3>
          {denied
            ? <span className="pill pill-rejected">Refused by the host before any test</span>
            : <span className="pill pill-neutral">Format validated · measured next</span>}
        </div>
        {denied && <p><strong>Recorded reason:</strong> {event.reason ?? 'Not recorded'}</p>}
        {!denied && event.paths && <p className="muted small">Touches {event.paths.join(', ')}</p>}
        <p className="muted small">SHA-256 <code>{event.patch_digest?.slice(0, 16)}</code>. Exact diff generated by the model; it was never applied to the repository.</p>
        {c ? <Diff patch={c.patch} /> : <QueryState label="Loading the recorded patch…" />}
      </section>
    })}
  </div>
}

export function VerificationPanel({ r, details }: { r: Revealed; details: (Candidate | undefined)[] }) {
  const digests = details.map(d => d?.digest ?? '')
  const n = r.verification ? candidateFor(r.verification, details.length - 1, digests) : null
  const accepted = details.find(d => d?.final) ?? (n ? details[n - 1] : undefined)
  const initial = (n ? details[n - 1] : undefined)?.initial ?? accepted?.initial ?? null
  return <div className="stack">
    {r.verification && <Measurement value={initial} title="1 · Initial verification" />}
    {r.finalVerification && <Measurement value={accepted?.final ?? null} title="2 · Independent confirmation from a fresh baseline" />}
    {!r.finalVerification && r.verification && <p className="muted small">The host does not accept a result on one measurement. It confirms again from a fresh baseline next.</p>}
  </div>
}

export function AccountingPanel({ r, demo }: { r: Revealed; demo?: Demonstration | Investigation['demonstration'] }) {
  const limits = demo?.authorized_limits
  const done = !!r.completed
  const acc = demo?.accounting
  return <div className="stack">
    <div>
      <h4>So far in this replay</h4>
      <dl className="facts compact">
        <div><dt>Model requests</dt><dd>{r.modelRequests}</dd></div>
        <div><dt>Tool calls</dt><dd>{r.toolCalls}</dd></div>
        <div><dt>Superlinked searches</dt><dd>{r.searches.length}</dd></div>
      </dl>
    </div>
    {limits ? <div>
      <h4>Authorized before the run</h4>
      <dl className="facts compact">
        <div><dt>Single-use authorization</dt><dd>{limits.consumed_before_dispatch ? 'consumed before dispatch' : 'not consumed'}</dd></div>
        <div><dt>Model requests</dt><dd>at most {limits.max_model_requests}</dd></div>
        <div><dt>SIE searches</dt><dd>at most {limits.max_searches}</dd></div>
        <div><dt>Model spend</dt><dd>at most {usd(limits.llm_run_usd, 2)}</dd></div>
        <div><dt>New embeddings</dt><dd>{limits.expected_new_embeddings}</dd></div>
      </dl>
    </div> : <p className="muted small">No authorization record exists for this historical run.</p>}
    {done && acc ? <div>
      <h4>Recorded inference cost</h4>
      <dl className="facts compact">
        <div><dt>Total</dt><dd className="tone-good">{usd(acc.total_increase_usd, 5)}</dd></div>
        <div><dt>Model</dt><dd>{usd(acc.llm_increase_usd, 5)}</dd></div>
        <div><dt>SIE retrieval</dt><dd>{usd(acc.sie_increase_usd, 5)}</dd></div>
      </dl>
      <p className="muted small">{llmCharge(acc.charge_types)}; SIE cost provider-reported.</p>
    </div> : acc ? <p className="muted small">Recorded cost appears when the run completes.</p> : null}
  </div>
}

export function VerdictCard({ r, run }: { r: Revealed; run: Investigation }) {
  const e = r.completed
  if (!e) return null
  const accepted = e.status === 'accepted' && e.final_verdict === 'accepted'
  return <section className={`ws-verdict ${accepted ? 'good' : 'warn'}`} aria-label="Final verdict">
    <div className="eyebrow">Host verdict (authoritative)</div>
    <h3>{accepted ? `Independently verified · ${times(e.final_speedup, 3)}` : `Not accepted · ${words(e.final_verdict ?? e.status ?? 'no verdict')}`}</h3>
    <p className="muted small">{words(e.status ?? '')} after {e.attempts ?? '?'} attempt{e.attempts === 1 ? '' : 's'} · recorded duration {fmt(e.total_seconds, 1)} s. Nothing was applied to the repository.</p>
    <Link className="text-link" to={`/investigations/${run.run_id}`}>Open the completed-run view</Link>
  </section>
}

export { provider }
