import { Link } from 'react-router'
import { ArrowRight, Boxes, Gauge, GitPullRequestArrow, Play, Search, ShieldCheck } from 'lucide-react'
import { useDemonstrations, useOverview, useRetrievalEvaluation, type Demonstration } from '../api'
import { count, llmCharge, pct, provider, seconds, short, times, usd } from '../format'
import { AnnotationPanel, featured } from '../demos'
import { PIPELINE } from '../stories'
import { BeforeAfter, Metric, QueryState, StatusPill } from '../ui'

const STEP_ICONS = [Gauge, Search, GitPullRequestArrow, ShieldCheck, Boxes]

export function LiveRun({ demo }: { demo: Demonstration }) {
  const date = demo.recorded_at ? new Date(demo.recorded_at).toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric', timeZone: 'UTC' }) : null
  return <article className="live-run">
    <div className="live-run-head">
      <div>
        <div className="eyebrow">{demo.annotation ? 'Strongest audited live result' : 'Latest live investigation'}{date ? ` · ${date}` : ''}</div>
        <h3>{demo.annotation ? `${demo.annotation.title}: task ${short(demo.task)}` : `Task ${short(demo.task)}, repeated live from the PerfPilot CLI`}</h3>
        <p className="muted">{provider(demo.provider)} {demo.model}{demo.reasoning ? ` (${demo.reasoning} reasoning)` : ''} · SIE retrieval{demo.investigation_policy ? ` · ${demo.investigation_policy.toUpperCase()} investigation policy` : ''} · {seconds(demo.duration_seconds)} end to end. A repeat of a benchmark task, not a fourth benchmark problem.</p>
        {demo.annotation && <p className="live-run-headline">{demo.annotation.headline}</p>}
      </div>
      {demo.verified ? <StatusPill status="Verified" label="Independently verified" /> : <StatusPill status="Inconclusive" label="Not verified" />}
    </div>
    <div className="live-run-body">
      {demo.baseline_median_seconds != null && demo.candidate_median_seconds != null && <BeforeAfter
        before={demo.baseline_median_seconds}
        after={demo.candidate_median_seconds}
        format={seconds}
        caption="Median workload time, measured again from a fresh baseline"
      />}
      <dl className="facts">
        <div><dt>Verified speedup</dt><dd>{times(demo.speedup, 3)}</dd></div>
        <div><dt>Tests passing</dt><dd>{count(demo.final_correctness_passes)}</dd></div>
        <div><dt>Tool calls</dt><dd>{count(demo.tool_calls)}</dd></div>
        <div><dt>Model requests</dt><dd>{count(demo.model_requests)}</dd></div>
        <div><dt>Recorded inference cost</dt><dd>{usd(demo.accounting.total_increase_usd)}</dd><small className="fact-note">{llmCharge(demo.accounting.charge_types)}</small></div>
        <div><dt>New source embeddings</dt><dd>{count(demo.new_embeddings)}</dd></div>
      </dl>
    </div>
    {demo.annotation && <AnnotationPanel note={demo.annotation} />}
    <div className="live-run-actions">
      <Link className="button primary" to={`/investigations/${demo.run_id}/replay`}><Play size={16} aria-hidden />Watch investigation</Link>
      <Link className="text-link" to={`/investigations/${demo.run_id}`}>Open the completed run <ArrowRight size={15} aria-hidden /></Link>
    </div>
  </article>
}

export function Overview() {
  const overview = useOverview()
  const retrieval = useRetrievalEvaluation()
  const demos = useDemonstrations()
  const tasks = overview.data?.tasks ?? []
  const verified = tasks.filter(task => task.verified && task.speedup != null)
  const best = verified.reduce<typeof verified[number] | null>((top, task) => !top || (task.speedup ?? 0) > (top.speedup ?? 0) ? task : top, null)
  const averages = retrieval.data?.evaluation.averages
  const demo = featured(demos.data?.items)

  return <>
    <section className="hero">
      <div className="eyebrow">Autonomous performance engineering for Python</div>
      <h1>Find the slow code, fix it, and prove the fix.</h1>
      <p className="lead">PerfPilot profiles a real workload, lets an AI agent study the source and propose a patch, then measures that patch itself. A change counts only when every test still passes and a second, independent benchmark confirms the speedup.</p>
      <p className="hero-problem">Speeding up mature code is risky. A faster patch can quietly change behavior, and one benchmark run can mislead. PerfPilot treats every model suggestion as unproven until the host has checked it.</p>
      <div className="hero-actions">
        {demo && <Link className="button primary" to={`/investigations/${demo.run_id}/replay`}><Play size={16} aria-hidden />Watch investigation</Link>}
        <Link className={demo ? 'button' : 'button primary'} to="/investigations">See the investigations <ArrowRight size={16} aria-hidden /></Link>
        <Link className="button" to="/evaluation">How it was evaluated</Link>
      </div>
      {demo && <p className="muted small hero-note">Replay the recorded, fully Superlinked-powered run in about a minute. Every event is genuine; nothing is executed.</p>}
    </section>

    <section className="section" aria-labelledby="results-title">
      <h2 id="results-title" className="sr-only">Results</h2>
      {overview.data ? <div className="metrics">
        <Metric tone="good" label="Best verified speedup · three-case evaluation" value={best ? times(best.speedup) : 'None'} note={best ? `Benchmark task ${short(best.task)}${demo?.annotation && demo.verified ? ` · strongest later audited run: ${times(demo.speedup, 3)}, below` : ''}` : undefined} />
        <Metric label="Benchmark tasks verified" value={<>{overview.data.summary.independently_verified}<span className="of"> of {overview.data.summary.attempted}</span></>} note="Unique SWE-fficiency SymPy tasks" />
        <Metric tone="accent" label="SIE code search Recall@10" value={averages ? pct(averages.dense.observed_metrics.recall_at_10) : '…'} note={averages ? `vs ${pct(averages.bm25.observed_metrics.recall_at_10)} for keyword search · ${retrieval.data?.query_count} frozen queries` : undefined} />
      </div> : <QueryState error={overview.error} />}
    </section>

    <section className="section" aria-labelledby="how-title">
      <div className="section-header"><div><h2 id="how-title">How the agent works</h2><p>Each investigation follows the same five steps. The model proposes; host code decides.</p></div></div>
      <ol className="pipeline">
        {PIPELINE.map((step, i) => {
          const Icon = STEP_ICONS[i]
          return <li key={step.id}><span className="pipeline-icon"><Icon size={18} aria-hidden /></span><strong>{step.title}</strong><p>{step.text}</p></li>
        })}
      </ol>
    </section>

    <section className="section" aria-label="Featured live investigation">
      {demo ? <LiveRun demo={demo} /> : demos.isLoading ? <QueryState /> : null}
    </section>
  </>
}
