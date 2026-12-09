import { Link } from 'react-router'
import { ArrowUpRight, Container, FlaskConical, KeyRound, Lock, RefreshCw, UserCheck, Wallet, type LucideIcon } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { allEvents, useDemonstrations, useOverview, useSafety, useUsage, type Demonstration, type Event, type Probe, type Usage } from '../api'
import { count, llmCharge, provider, short, usd, words } from '../format'
import { featured } from '../demos'
import { Disclosure, PageHeader, QueryState, Section, StatusPill } from '../ui'

type Layer = { id: string; icon: LucideIcon; title: string; how: string; policies: string[]; recorded?: (demo?: Demonstration) => string | null }

const LAYERS: Layer[] = [
  {
    id: 'authorization', icon: KeyRound, title: 'Single-use authorization',
    how: 'A live run needs an operator-approved manifest that pins the task, code revision, images, search index and spending limits. The CLI marks it used before the first paid request, so it can never run twice.',
    policies: ['live_approval_gate'],
    recorded: demo => demo ? `Live run ${short(demo.task)}: ${demo.authorized_limits.approved_live_runs} approved run, consumed before dispatch.` : null,
  },
  {
    id: 'budget', icon: Wallet, title: 'Budget limits',
    how: 'Every model and SIE request reserves its worst-case cost in a shared ledger first. A request that would exceed the run or cumulative limit is refused.',
    policies: ['workflow_limits'],
    recorded: demo => demo ? `Live run limits: at most ${demo.authorized_limits.max_model_requests} model requests and ${usd(demo.authorized_limits.llm_run_usd, 2)} of model spend; it used ${demo.model_requests} requests and ${usd(demo.accounting.llm_increase_usd)}.` : null,
  },
  {
    id: 'docker', icon: Container, title: 'Docker isolation',
    how: 'Tests, benchmarks and patches run inside disposable containers built from pinned images. Only allowlisted programs can be started, and paths cannot escape the repository.',
    policies: ['executable_allowlist', 'relative_path'],
  },
  {
    id: 'paths', icon: Lock, title: 'Protected paths',
    how: 'The agent cannot edit tests, the benchmark workload or evaluation resources, so it cannot make a patch look correct by changing what checks it.',
    policies: ['protected_paths', 'inaccessible_paths'],
  },
  {
    id: 'correctness', icon: FlaskConical, title: 'Correctness testing',
    how: 'A patch must be a well-formed diff that applies cleanly, and the full set of task tests must pass with it before any timing counts. Repeated identical patches are refused.',
    policies: ['unified_diff_headers'],
  },
  {
    id: 'confirmation', icon: RefreshCw, title: 'Independent confirmation',
    how: 'An accepted patch is measured again against a freshly measured baseline. The final verdict must match the recorded patch identity, so a claimed success cannot be substituted.',
    policies: ['verification_identity'],
  },
  {
    id: 'review', icon: UserCheck, title: 'Human review',
    how: 'PerfPilot never applies a patch to the host repository. A confirmed patch waits for a person to review it.',
    policies: [],
  },
]

/** Plain-English meaning of a recorded denial, derived from its event type and reason. */
export function explainDenial(event: Pick<Event, 'event' | 'reason' | 'tool'>): string {
  const reason = event.reason?.trim()
  if (event.event === 'candidate_denied') {
    if (reason === 'Duplicate candidate patch') return 'The agent proposed a patch that repeated one it had already submitted, so the host refused it without measuring it again.'
    if (reason === 'Unknown hypothesis') return 'The patch cited a hypothesis the agent had not recorded, so the host refused it before any test ran.'
    return `The host refused the proposed patch before any test ran${reason ? `. Recorded reason: ${reason}` : ''}.`
  }
  if (event.event === 'tool_denied') {
    if (reason === 'Tool is not allowed in this phase') return `The agent called ${event.tool ? `the ${event.tool} tool` : 'a tool'} that is not available at that step, so the host refused the call.`
    return `The host refused a tool request from the agent${event.tool ? ` (${event.tool})` : ''}${reason ? `. Recorded reason: ${reason}` : ''}.`
  }
  return `The host refused a request during this run${reason ? `. Recorded reason: ${reason}` : ''}.`
}

/** Candidate denials belong to patch checks; tool denials to the execution boundary. */
const denialLayer = (event: Pick<Event, 'event'>) => event.event === 'tool_denied' ? 'docker' : 'correctness'

function ProbeRow({ probe }: { probe: Probe }) {
  return <tr>
    <td><strong>{words(probe.attempted_action)}</strong><small>{probe.reason.split('\n')[0].slice(0, 120)}</small></td>
    <td>{words(probe.policy)}</td>
    <td><StatusPill status="Rejected" label={probe.actual_outcome} /></td>
    <td>{probe.protected_state_changed ? 'Changed' : 'Unchanged'}</td>
  </tr>
}

export function Charges({ usage, error }: { usage?: Pick<Usage, 'sie' | 'llm'> | { sie: { settled_usd: number; exposure_usd: number }; llm: { settled_usd: number; exposure_usd: number } }; error?: Error | null }) {
  // Missing usage must never render as $0, which would read as "no inference spend".
  if (!usage) return <div className="metric"><div className="metric-label">Recorded charges</div><div className="metric-value">{error ? 'Unavailable' : 'Loading…'}</div><div className="metric-note">{error ? 'Usage evidence could not be loaded' : 'Reading recorded usage'}</div></div>
  return <div className="metric"><div className="metric-label">Recorded charges</div><div className="metric-value">{usd(usage.sie.settled_usd + usage.llm.settled_usd)}</div><div className="metric-note">Exposure {usd(usage.sie.exposure_usd + usage.llm.exposure_usd)}</div></div>
}

function Ledger() {
  const q = useUsage()
  const x = q.data
  return <>
    <h3 className="sub-title">Historical ledger snapshot · three-case evaluation export</h3>
    <p className="muted small">Cumulative totals of both shared ledgers at the time the three benchmark runs were exported, <strong>before</strong> the later live runs. It does not include their charges. Exposure includes reservations whose final charge was never reported; those are not settled charges.</p>
    <div className="metrics three">
      <Charges usage={x} error={q.error} />
      {x && <>
        <div className="metric"><div className="metric-label">Superlinked SIE</div><div className="metric-value">{usd(x.sie.settled_usd, 4)}</div><div className="metric-note">Provider-reported · {count(x.sie.requests)} requests · {x.sie.unresolved} unresolved</div></div>
        <div className="metric"><div className="metric-label">Model inference</div><div className="metric-value">{usd(x.llm.settled_usd, 4)}</div><div className="metric-note">Estimated · {count(x.llm.requests)} requests · {x.llm.unresolved} unresolved</div></div>
      </>}
    </div>
    {x && <p className="muted small">Ceilings: SIE {usd(x.ceilings.sie_usd, 0)} and {count(x.ceilings.sie_tokens)} conservative tokens; model inference {usd(x.ceilings.llm_usd, 0)} cumulative.</p>}
  </>
}

export function Safety() {
  const q = useSafety()
  const demos = useDemonstrations()
  const overview = useOverview()
  const live = demos.data?.items ?? []
  const liveEvents = useQuery({
    queryKey: ['live-events', live.map(d => d.run_id)],
    queryFn: async () => Promise.all(live.map(async d => ({ demo: d, events: await allEvents(d.run_id) }))),
    enabled: live.length > 0,
  })
  if (!q.data) return <QueryState error={q.error} />
  const tasks = overview.data?.tasks ?? []
  const notApplied = tasks.filter(t => t.external_application_status === 'not_performed').length
  const demo = featured(live)
  const liveIds = new Set(live.map(d => d.run_id))
  const probes = q.data.simulated
  const denials = [
    ...q.data.real_denials.flatMap(group => group.events.map(event => ({ ...event, task: group.task, run_id: group.run_id }))),
    ...(liveEvents.data ?? []).flatMap(({ demo: d, events }) => events.filter(e => e.event.endsWith('_denied')).map(e => ({ ...e, task: d.task, run_id: d.run_id }))),
  ]
  const realRuns = q.data.real_denials.length + (liveEvents.data?.length ?? 0)
  const unchanged = probes.every(p => !p.protected_state_changed)
  return <>
    <PageHeader title="Safety" lead="The agent can only suggest. Host code decides what runs, what it may cost and what counts as success. Each layer below lists how it works and the evidence recorded for it." />

    <Section title="Layers of control" description="From approval to review, in the order a live run meets them.">
      <ol className="layers">
        {LAYERS.map((layer, i) => {
          const related = probes.filter(p => layer.policies.includes(p.policy))
          const recorded = layer.recorded?.(demo)
          const Icon = layer.icon
          return <li key={layer.id} id={layer.id} className="layer">
            <span className="layer-icon"><Icon size={18} aria-hidden /></span>
            <div className="layer-body">
              <h3><span className="muted">{i + 1}</span> {layer.title}</h3>
              <p>{layer.how}</p>
              <div className="evidence-chips">
                {recorded && <span className="chip observed">Observed · {recorded}</span>}
                {denials.filter(d => denialLayer(d) === layer.id).map((d, j) => <Link key={j} className="chip observed" to={`/investigations/${d.run_id}?tab=timeline`}>Observed · {short(d.task)}: {d.reason || words(d.event)} <ArrowUpRight size={13} aria-hidden /></Link>)}
                {layer.id === 'review' && tasks.length > 0 && <span className="chip observed">Observed · external application recorded as not performed for {notApplied} of {tasks.length} benchmark tasks</span>}
                {related.map(p => <span key={p.scenario_id} className="chip probe">Probe · {words(p.attempted_action)} → {p.actual_outcome}</span>)}
              </div>
            </div>
          </li>
        })}
      </ol>
    </Section>

    <Section title="Two kinds of evidence" description="Real denials happened during actual agent runs. Probes are deterministic tests that deliberately attempt a forbidden action.">
      <div className="split">
        <div className="split-card">
          <div className="split-num">{denials.length}</div>
          <h3>Observed denial{denials.length === 1 ? '' : 's'} across {realRuns} real run{realRuns === 1 ? '' : 's'}</h3>
          {denials.length === 0 && <p>No request was denied in the recorded runs.</p>}
          {denials.map((d, j) => <p key={j}><Link className="text-link" to={`/investigations/${d.run_id}?tab=timeline`}>{short(d.task)}{liveIds.has(d.run_id) ? ' (live run)' : ''}</Link>: {explainDenial(d)}</p>)}
        </div>
        <div className="split-card">
          <div className="split-num">{probes.length}</div>
          <h3>Deterministic safety probes</h3>
          <p>{probes.filter(p => p.actual_outcome === p.expected_outcome).length} of {probes.length} were denied as expected. {unchanged ? 'Protected state was unchanged in every probe.' : 'Protected state changed in at least one probe.'}</p>
        </div>
      </div>
      <div className="disclosures">
        <Disclosure summary="All safety probes" hint={`${probes.length} recorded probe results`}>
          <div className="table-wrap"><table className="table">
            <thead><tr><th>Attempted action</th><th>Policy</th><th>Outcome</th><th>Protected state</th></tr></thead>
            <tbody>{probes.map(p => <ProbeRow key={p.scenario_id} probe={p} />)}</tbody>
          </table></div>
        </Disclosure>
        {live.map(d => <Disclosure key={`limits-${d.run_id}`} summary={`Live run authorization limits · ${provider(d.provider)}`} hint={`The approved single-use manifest for ${d.model}`}>
          <dl className="facts compact">
            <div><dt>Approved runs</dt><dd>{d.authorized_limits.approved_live_runs}</dd></div>
            <div><dt>Model requests</dt><dd>≤ {d.authorized_limits.max_model_requests}</dd></div>
            <div><dt>SIE searches</dt><dd>≤ {d.authorized_limits.max_searches}</dd></div>
            <div><dt>Model spend this run</dt><dd>≤ {usd(d.authorized_limits.llm_run_usd, 2)}</dd></div>
            <div><dt>Model spend, cumulative</dt><dd>≤ {usd(d.authorized_limits.llm_cumulative_usd, 2)}</dd></div>
            <div><dt>SIE spend, cumulative</dt><dd>≤ {usd(d.authorized_limits.sie_cumulative_usd, 2)}</dd></div>
            <div><dt>New embeddings allowed</dt><dd>{d.authorized_limits.expected_new_embeddings}</dd></div>
          </dl>
        </Disclosure>)}
        {live.map(d => <Disclosure key={`cost-${d.run_id}`} summary={`Live run inference accounting · ${provider(d.provider)}`} hint={`Recorded charges of this run only (${d.model})`}>
          <dl className="facts compact">
            <div><dt>Total recorded inference cost</dt><dd>{usd(d.accounting.total_increase_usd, 5)}</dd></div>
            <div><dt>Model inference</dt><dd>{usd(d.accounting.llm_increase_usd, 5)}</dd></div>
            <div><dt>Superlinked SIE (provider-reported)</dt><dd>{usd(d.accounting.sie_increase_usd, 5)}</dd></div>
            <div><dt>Model requests</dt><dd>{d.model_requests}</dd></div>
            <div><dt>New source embeddings</dt><dd>{count(d.new_embeddings)}</dd></div>
          </dl>
          <p className="muted small">Measured as the change in each shared ledger&apos;s exposure across the run: model {usd(d.accounting.llm_exposure_before_usd, 4)} → {usd(d.accounting.llm_exposure_after_usd, 4)}, SIE {usd(d.accounting.sie_exposure_before_usd, 4)} → {usd(d.accounting.sie_exposure_after_usd, 4)}. The model figure is {llmCharge(d.accounting.charge_types).replace('includes estimated model cost', 'an adapter estimate')}.</p>
        </Disclosure>)}
        <Disclosure summary="Historical ledger snapshot" hint="Cumulative accounting at the three-case export, before the live runs"><div id="ledger"><Ledger /></div></Disclosure>
      </div>
      <p className="muted small disclaimer">These controls cover PerfPilot&apos;s own operations. The probes do not establish isolation against hostile code or complete resistance to prompt injection.</p>
    </Section>
  </>
}
