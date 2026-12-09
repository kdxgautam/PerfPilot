import { Link } from 'react-router'
import { ArrowRight, Info } from 'lucide-react'
import { useCandidates, useDemonstrations, useOverview, useRetrievalEvaluation, useRuns, type Outcome } from '../api'
import { count, fmt, pct, provider, short, status, times } from '../format'
import { STORIES } from '../stories'
import { BandChart, Disclosure, HBars, Metric, PageHeader, QueryState, Section, StatusPill } from '../ui'

const METHOD_LABELS: Record<string, { label: string; text: string }> = {
  bm25: { label: 'Keyword search (BM25)', text: 'Matches the exact words in the query.' },
  dense: { label: 'SIE semantic search', text: 'Compares meaning using Superlinked SIE embeddings.' },
  hybrid: { label: 'Hybrid', text: 'Merges the keyword and semantic rankings.' },
  reranked: { label: 'Hybrid + SIE reranker', text: 'Reorders the merged results with an SIE reranking model.' },
}

const THRESHOLD = 1.05

function TaskCard({ task, runId }: { task: Outcome; runId?: string }) {
  const story = STORIES[task.task]
  const candidates = useCandidates(runId ?? '')
  const initial = candidates.data?.items.find(c => c.verdict === 'inconclusive')?.speedup ?? null
  const s = status(task)
  return <article className="task-card">
    <div className="task-card-head">
      <div><span className="run-task">{short(task.task)}</span><h3>{story?.title ?? task.task}</h3></div>
      <StatusPill status={s} />
    </div>
    <dl className="facts compact">
      <div><dt>{task.verified ? 'Confirmed speedup' : 'Point estimate'}</dt><dd>{task.verified ? times(task.speedup, 3) : initial != null ? `${times(initial, 3)} (initial)` : '—'}</dd></div>
      <div><dt>Tests passing</dt><dd>{count(task.final_correctness_passes ?? task.baseline_correctness_passes)}</dd></div>
      <div><dt>Measured</dt><dd>{task.measurement_stage === 'independent_confirmation' ? 'Initial + independent' : 'Initial only'}</dd></div>
    </dl>
    {task.observed_speedup_band && <BandChart band={task.observed_speedup_band} point={task.verified ? task.speedup : initial} threshold={THRESHOLD} />}
    {runId && <Link className="text-link" to={`/investigations/${runId}`}>Open investigation <ArrowRight size={15} aria-hidden /></Link>}
  </article>
}

function Retrieval() {
  const q = useRetrievalEvaluation()
  if (!q.data) return <QueryState error={q.error} />
  const averages = q.data.evaluation.averages
  const order = ['bm25', 'dense', 'hybrid', 'reranked'].filter(m => averages[m])
  const rows = (metric: 'recall_at_10' | 'mrr_at_10') => order.map(m => ({ label: METHOD_LABELS[m].label, value: averages[m].observed_metrics[metric], highlight: m === 'dense' }))
  const perQuery = q.data.evaluation.comparisons.map(item => ({
    ...item,
    methods: Object.fromEntries(q.data.evaluation.per_query.filter(row => row.id === item.id).map(row => [row.method, row.metrics.mrr_at_10])),
  }))
  return <>
    <div className="prose"><p>Before the agent can fix slow code it has to find it. On {q.data.query_count} frozen SymPy questions with known answers, we compared four ways of finding the right source. <strong>Recall@10</strong> is the share of relevant code found in the top ten results. <strong>MRR@10</strong> rewards putting the first relevant result near the top.</p></div>
    <div className="method-grid">{order.map(m => <div key={m}><strong>{METHOD_LABELS[m].label}</strong><p>{METHOD_LABELS[m].text}</p></div>)}</div>
    <div className="chart-pair">
      <figure><figcaption>Recall@10</figcaption><HBars rows={rows('recall_at_10')} format={v => pct(v)} /></figure>
      <figure><figcaption>MRR@10</figcaption><HBars rows={rows('mrr_at_10')} format={v => fmt(v, 3)} /></figure>
    </div>
    <p className="callout"><Info size={16} aria-hidden /> This ablation measures code discovery on this sample only. It does not show that SIE caused either benchmark speedup.</p>
    <div className="disclosures">
      <Disclosure summary="Per-query results" hint={`MRR@10 for all ${perQuery.length} queries`}>
        <div className="table-wrap"><table className="table">
          <thead><tr><th>Query</th><th>Keyword</th><th>SIE semantic</th><th>Hybrid</th><th>Reranked</th><th>Note</th></tr></thead>
          <tbody>{perQuery.map(row => <tr key={row.id}><td><code>{row.id}</code></td><td>{fmt(row.methods.bm25, 3)}</td><td>{fmt(row.methods.dense, 3)}</td><td>{fmt(row.methods.hybrid, 3)}</td><td>{fmt(row.methods.reranked, 3)}</td><td>{row.lexical_beats_dense_mrr ? 'Keyword beats semantic' : row.rerank_mrr_delta < 0 ? 'Reranker lowered the score' : '—'}</td></tr>)}</tbody>
        </table></div>
      </Disclosure>
      <Disclosure summary="Index reuse across tasks" hint="Cached embeddings reused between SymPy revisions">
        <div className="table-wrap"><table className="table">
          <thead><tr><th>Task</th><th>Code chunks</th><th>Reused embeddings</th><th>New embeddings</th></tr></thead>
          <tbody>{q.data.indexes.map(index => <tr key={index.task}><td>{short(index.task)}</td><td>{count(index.chunks)}</td><td>{index.cache_hits == null ? 'Not recorded' : count(index.cache_hits)}</td><td>{index.cache_misses == null ? 'Not recorded' : count(index.cache_misses)}</td></tr>)}</tbody>
        </table></div>
        <p className="muted small">Recorded retrieval store: {(q.data.retrieval_store_bytes / 1024 ** 2).toFixed(0)} MiB. Models: {Object.entries(q.data.models).map(([name, model]) => `${name} (revision ${model.revision.slice(0, 12)})`).join(' · ')}.</p>
      </Disclosure>
    </div>
  </>
}

export function Evaluation() {
  const overview = useOverview()
  const runs = useRuns()
  const demos = useDemonstrations()
  if (!overview.data || !runs.data) return <QueryState error={overview.error || runs.error} />
  const s = overview.data.summary
  const inconclusive = overview.data.tasks.find(t => status(t) === 'Inconclusive')
  const live = demos.data?.items ?? []
  return <>
    <PageHeader title="Evaluation" lead="PerfPilot ran end to end on three performance tasks from the SWE-fficiency benchmark, all in SymPy. A task counts as solved only when its patch passes the full test suite and an independent confirmation." />
    <div className="metrics">
      <Metric tone="good" label="Tasks independently verified" value={<>{s.independently_verified}<span className="of"> of {s.attempted}</span></>} note={`${pct(s.success_rate, 0)} of unique tasks`} />
      <Metric label="Geometric mean speedup" value={times(s.geometric_mean_speedup, 3)} note={`Across the ${s.geometric_mean_denominator ?? s.independently_verified} verified tasks only`} />
      <Metric label="Acceptance threshold" value={times(THRESHOLD)} note="The whole observed range must clear it" />
    </div>

    <Section id="tasks" title="The three benchmark tasks" description="Each bar shows the spread of measured speedups. The dashed line is the 1.05× threshold.">
      <div className="task-grid">{overview.data.tasks.map(task => <TaskCard key={task.task} task={task} runId={runs.data.items.find(r => r.task === task.task)?.id} />)}</div>
    </Section>

    {inconclusive && <Section id="inconclusive" title={`Why ${short(inconclusive.task)} stayed inconclusive`}>
      <div className="prose">
        <p>{STORIES[inconclusive.task]?.outcome}</p>
        <p>An inconclusive result is not a correctness failure. PerfPilot does not claim a speedup that its own measurements cannot separate from run-to-run variation. Because the initial check was inconclusive, no independent confirmation was run{inconclusive.environment_label !== 'original_official_image' ? '. This task also needed a dependency-corrected image, because the official image produced baseline test errors' : ''}.</p>
      </div>
    </Section>}

    {live.length > 0 && <Section id="repeat" title="Repeat investigations" description="Reported separately. They repeat task #26063, are not additional benchmark tasks and do not change the results above.">
      {live.map(demo => <div key={demo.run_id} className="repeat">
        <p>On {demo.recorded_at ? new Date(demo.recorded_at).toLocaleDateString('en-US', { month: 'long', day: 'numeric', timeZone: 'UTC' }) : 'a later date'}, task {short(demo.task)} was investigated again from scratch through the PerfPilot CLI with {provider(demo.provider)} {demo.model}{demo.investigation_policy ? ` under the ${demo.investigation_policy.toUpperCase()} investigation policy` : ''}. The host confirmed the patch independently at <strong>{times(demo.speedup, 3)}</strong> with {count(demo.final_correctness_passes)} tests passing.{demo.annotation ? ' Its correctness audit and limitations are shown on the overview and the investigation page.' : ''}</p>
        <Link className="text-link" to={`/investigations/${demo.run_id}`}>Open the live run <ArrowRight size={15} aria-hidden /></Link>
      </div>)}
    </Section>}

    <Section id="retrieval" title="Code search quality (Superlinked SIE)"><Retrieval /></Section>
  </>
}
