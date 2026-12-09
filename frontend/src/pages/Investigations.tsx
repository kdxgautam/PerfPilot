import { Link } from 'react-router'
import { ChevronRight } from 'lucide-react'
import { useDemonstrations, useOverview, useRuns, type Outcome } from '../api'
import { count, provider, short, status, times } from '../format'
import { STORIES } from '../stories'
import { PageHeader, QueryState, Section, StatusPill } from '../ui'

function Row({ to, task, title, verdict, speedup, tests, note }: { to: string; task: string; title: string; verdict: ReturnType<typeof status>; speedup: string; tests: number | null; note?: string }) {
  return <li>
    <Link className="run-row" to={to}>
      <div className="run-main">
        <span className="run-task">{short(task)}</span>
        <span className="run-title">{title}</span>
        {note && <span className="run-note">{note}</span>}
      </div>
      <StatusPill status={verdict} />
      <span className="run-num">{speedup}</span>
      <span className="run-num muted">{tests == null ? '—' : `${count(tests)} tests`}</span>
      <ChevronRight size={18} className="muted" aria-hidden />
    </Link>
  </li>
}

const speedLabel = (outcome: Outcome) => outcome.verified ? times(outcome.speedup, 3) : 'No confirmed speedup'

export function Investigations() {
  const overview = useOverview()
  const runs = useRuns()
  const demos = useDemonstrations()
  if (!overview.data || !runs.data) return <QueryState error={overview.error || runs.error} />
  const idFor = (task: string) => runs.data.items.find(run => run.task === task)?.id
  return <>
    <PageHeader title="Investigations" lead="Each investigation follows one performance problem from the first profile to an independently checked result. Open one to see what the agent found, the exact patch and the proof." />
    <Section title="Benchmark evaluation" description="Three unique SWE-fficiency tasks from SymPy.">
      <ul className="run-list">
        {overview.data.tasks.map(task => <Row key={task.task} to={idFor(task.task) ? `/investigations/${idFor(task.task)}` : '/investigations'} task={task.task}
          title={STORIES[task.task]?.title ?? task.task} verdict={status(task)} speedup={speedLabel(task)}
          tests={task.final_correctness_passes ?? task.baseline_correctness_passes} />)}
      </ul>
    </Section>
    {demos.data && demos.data.items.length > 0 && <Section title="Live runs after the evaluation" description="Later live runs of a benchmark task through the PerfPilot CLI. They repeat task #26063, are reported separately and do not change the evaluation above.">
      <ul className="run-list">
        {demos.data.items.map(demo => <Row key={demo.run_id} to={`/investigations/${demo.run_id}`} task={demo.task}
          title={STORIES[demo.task]?.title ?? demo.task} verdict={demo.verified ? 'Verified' : 'Inconclusive'}
          speedup={demo.verified ? times(demo.speedup, 3) : 'No confirmed speedup'} tests={demo.final_correctness_passes}
          note={`Live CLI run · ${provider(demo.provider)} ${demo.model}${demo.investigation_policy ? ` · ${demo.investigation_policy.toUpperCase()} policy` : ''} · repeat of a benchmark task`} />)}
      </ul>
    </Section>}
  </>
}
