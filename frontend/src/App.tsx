import { useEffect, useState } from 'react'
import { NavLink, Link, Route, Routes, useParams, useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import * as Tabs from '@radix-ui/react-tabs'
import { Activity, ArrowUpRight, ChevronRight, CircleHelp, Clock3, Code2, Database, FileCode2, Gauge, Pause, Play, RotateCcw, ShieldCheck, SkipForward, TerminalSquare } from 'lucide-react'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { get, type Candidate, type Event, type Investigation, type Outcome, type ProfileFunction, type Verification } from './api'

const fmt = (value: number | null | undefined, digits = 2) => value == null ? 'Unavailable' : value.toFixed(digits)
const status = (outcome: Outcome) => outcome.verified ? 'Verified' : outcome.candidate_states.includes('inconclusive') ? 'Inconclusive' : 'Rejected'
const tone = (value: string) => value === 'Verified' || value === 'accepted' ? 'good' : value === 'Inconclusive' || value === 'inconclusive' ? 'warn' : 'bad'
const short = (task: string) => task.replace('sympy__sympy-', '#')

function QueryState({ error }: { error: Error | null }) {
  return <div className="empty">{error ? error.message : 'Loading recorded evidence…'}</div>
}

function Badge({ children, kind }: { children: string; kind?: string }) {
  return <span className={`badge ${tone(kind || children)}`}>{children}</span>
}

function Shell({ children }: { children: React.ReactNode }) {
  return <div className="shell">
    <aside className="rail">
      <Link to="/" className="brand"><span className="brand-icon"><Activity size={19} /></span><span>PerfPilot<span className="brand-sub">investigation workspace</span></span></Link>
      <div className="rail-group">Workspace</div>
      <NavLink end to="/" className={({ isActive }) => isActive ? 'rail-link active' : 'rail-link'}><Gauge size={18} />Overview</NavLink>
      <NavLink to="/investigations" className={({ isActive }) => isActive ? 'rail-link active' : 'rail-link'}><TerminalSquare size={18} />Investigations</NavLink>
      <NavLink to="/retrieval" className={({ isActive }) => isActive ? 'rail-link active' : 'rail-link'}><Database size={18} />SIE evaluation</NavLink>
      <NavLink to="/safety" className={({ isActive }) => isActive ? 'rail-link active' : 'rail-link'}><ShieldCheck size={18} />Safety</NavLink>
      <NavLink to="/usage" className={({ isActive }) => isActive ? 'rail-link active' : 'rail-link'}><Clock3 size={18} />Usage</NavLink>
      <div className="rail-bottom"><span className="live-dot" />Recorded evidence<br /><small>No live execution</small></div>
    </aside>
    <main className="content">{children}</main>
  </div>
}

function PageHead({ title, description, marker }: { title: string; description: string; marker?: string }) {
  return <header className="page-head"><div><h1>{title}</h1><p>{description}</p></div>{marker && <span className="head-marker">{marker}</span>}</header>
}

function OutcomeRow({ item, runId }: { item: Outcome; runId?: string }) {
  return <Link className="case-row" to={runId ? `/investigations/${runId}` : '/investigations'}>
    <div className="case-id"><span className="case-icon"><Code2 size={17} /></span><div><strong>{short(item.task)}</strong><small>{item.environment_label === 'original_official_image' ? 'Official benchmark environment' : 'NumPy 1.26.4 · corrected environment'}</small></div></div>
    <div><Badge kind={status(item)}>{status(item)}</Badge></div>
    <div className="case-measure">{item.verified ? `${fmt(item.speedup, 3)}×` : item.candidate_states.includes('inconclusive') ? '1.049× initial' : '—'}</div>
    <div className="case-measure muted">{item.final_correctness_passes ?? item.baseline_correctness_passes ?? '—'} passing</div>
    <ChevronRight size={18} className="muted" />
  </Link>
}

type UsageTotals = { sie: { settled_usd: number; exposure_usd: number }; llm: { settled_usd: number; exposure_usd: number } }

// Missing usage must never render as $0, which would read as "no inference spend".
export function Charges({ usage, error }: { usage?: UsageTotals; error?: Error | null }) {
  if (!usage) return <div><span>Recorded charges</span><strong>{error ? 'Unavailable' : 'Loading…'}</strong><small>{error ? 'Usage evidence could not be loaded' : 'Reading recorded usage'}</small></div>
  return <div><span>Recorded charges</span><strong>${fmt(usage.sie.settled_usd + usage.llm.settled_usd, 3)}</strong><small>Exposure ${fmt(usage.sie.exposure_usd + usage.llm.exposure_usd, 3)}</small></div>
}

function Overview() {
  const overview = useQuery({ queryKey: ['overview'], queryFn: () => get<{ summary: { attempted: number; independently_verified: number; success_rate: number; geometric_mean_speedup: number }; tasks: Outcome[] }>('/overview') })
  const runs = useQuery({ queryKey: ['runs'], queryFn: () => get<{ items: { id: string; task: string }[] }>('/investigations') })
  const usage = useQuery({ queryKey: ['usage'], queryFn: () => get<UsageTotals>('/usage') })
  if (!overview.data) return <QueryState error={overview.error} />
  const s = overview.data.summary
  return <><PageHead title="Performance investigations" description="Three recorded SymPy investigations. Every verdict links to its underlying evidence." marker="Historical evaluation" />
    <section className="hero-ledger"><div className="hero-primary"><span className="hero-kicker">Independently verified</span><div className="hero-value">{s.independently_verified}<span> / {s.attempted}</span></div><p>Two candidates passed a fresh confirmation against their exact patches. The third passed correctness but its initial performance result was inconclusive.</p></div><div className="hero-side"><div><span>Task success</span><strong>{fmt(s.success_rate * 100)}%</strong></div><div><span>Geometric mean</span><strong>{fmt(s.geometric_mean_speedup, 3)}×</strong><small>Across two verified cases</small></div><Charges usage={usage.data} error={usage.error} /></div></section>
    <section className="section"><div className="section-head"><h2>Benchmark cases</h2><span>Three recorded evaluations</span></div><div className="case-list"><div className="case-columns"><span>Investigation</span><span>Verdict</span><span>Speedup</span><span>Correctness</span><span /></div>{overview.data.tasks.map(item => <OutcomeRow key={item.task} item={item} runId={runs.data?.items.find(x => x.task === item.task)?.id} />)}</div></section>
    <div className="explain"><CircleHelp size={19} /><p><strong>Why an initial improvement can remain inconclusive</strong><br />PerfPilot accepts a candidate only after correctness, reliable performance measurements, and independent confirmation. The #24884 point estimate was 1.049×, but its observed range crossed the 1.05× threshold. That range is not a statistical confidence interval.</p></div>
  </>
}

function Investigations() {
  const overview = useQuery({ queryKey: ['overview'], queryFn: () => get<{ tasks: Outcome[] }>('/overview') })
  const runs = useQuery({ queryKey: ['runs'], queryFn: () => get<{ items: { id: string; task: string }[] }>('/investigations') })
  return <><PageHead title="Investigations" description="Open a recorded case to inspect the agent's evidence and candidate decisions." />{overview.data && runs.data ? <div className="case-list listing">{overview.data.tasks.map(item => <OutcomeRow key={item.task} item={item} runId={runs.data.items.find(x => x.task === item.task)?.id} />)}</div> : <QueryState error={overview.error || runs.error} />}</>
}

function Timeline({ runId, terminal }: { runId: string; terminal: string }) {
  const q = useQuery({ queryKey: ['timeline', runId], queryFn: () => get<{ items: Event[]; total: number }>(`/investigations/${runId}/timeline?limit=100`) })
  const [cursor, setCursor] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(1)
  const events = q.data?.items || []
  useEffect(() => {
    if (!playing || !events.length) return
    const timer = window.setInterval(() => setCursor(previous => {
      if (previous >= events.length) { setPlaying(false); return previous }
      return previous + 1
    }), 850 / speed)
    return () => window.clearInterval(timer)
  }, [playing, speed, events.length])
  if (!q.data) return <QueryState error={q.error} />
  return <><div className="replay"><div><strong>Historical playback</strong><small>Recorded events only · no model or Docker activity</small></div><div className="replay-actions"><button aria-label={playing ? 'Pause playback' : 'Start playback'} onClick={() => { if (cursor >= events.length) setCursor(0); setPlaying(!playing) }}>{playing ? <Pause size={16} /> : <Play size={16} />}</button><button aria-label="Step forward" onClick={() => { setPlaying(false); setCursor(Math.min(events.length, cursor + 1)) }}><SkipForward size={16} /></button><button aria-label="Restart playback" onClick={() => { setPlaying(false); setCursor(0) }}><RotateCcw size={16} /></button><select aria-label="Playback speed" value={speed} onChange={e => setSpeed(Number(e.target.value))}><option value={1}>1×</option><option value={2}>2×</option><option value={4}>4×</option></select></div></div>
    <div className="timeline-progress"><span style={{ width: `${events.length ? cursor / events.length * 100 : 0}%` }} /></div><p className="fine-print">Showing {cursor} of {events.length} recorded events. Use step to inspect a stage.</p>
    <ol className="timeline">{events.slice(0, cursor).map((event, index) => <li key={index}><span className="timeline-time">{event.at ? new Date(event.at).toLocaleTimeString() : 'Time unavailable'}</span><div><strong>{event.event.replaceAll('_', ' ')}</strong><p>{event.tool || event.hypothesis || event.verdict || event.reason || (event.hypotheses || []).join(', ') || 'Recorded stage'}</p>{event.query && <code>{event.query}</code>}</div></li>)}</ol>
    {cursor === events.length && <div className="terminal-state"><Badge kind={terminal === 'accepted' ? 'Verified' : 'Inconclusive'}>{terminal.replaceAll('_', ' ')}</Badge><span>Host workflow status · terminal timestamp unavailable</span></div>}</>
}

function Profile({ runId }: { runId: string }) {
  const [ranking, setRanking] = useState<'self' | 'cumulative'>('self')
  const [selected, setSelected] = useState<string | null>(null)
  const q = useQuery({ queryKey: ['profile', runId, ranking], queryFn: () => get<{ items: ProfileFunction[]; edges: { caller_id: string; callee_id: string; caller_name: string; callee_name: string; total_calls: number }[]; total: number; truncated: boolean }>(`/investigations/${runId}/profile?sort=${ranking}&limit=50`) })
  const source = useQuery({ queryKey: ['source', runId, selected], queryFn: () => get<{ path: string; start_line: number; source: string; truncated: boolean }>(`/investigations/${runId}/sources/${selected}`), enabled: !!selected, retry: false })
  if (!q.data) return <QueryState error={q.error} />
  const rows = q.data.items
  const active = rows.find(row => row.identity.id === selected)
  const edges = q.data.edges.filter(edge => edge.caller_id === selected || edge.callee_id === selected).slice(0, 12)
  return <><div className="section-head"><div><h3>Runtime hotspots</h3><p>{q.data.total} retained runtime identities{q.data.truncated ? ' · profile truncated' : ''}</p></div><div className="segmented"><button className={ranking === 'self' ? 'selected' : ''} onClick={() => setRanking('self')}>Self time</button><button className={ranking === 'cumulative' ? 'selected' : ''} onClick={() => setRanking('cumulative')}>Cumulative</button></div></div><div className="profile-layout"><div className="table-wrap"><table><thead><tr><th>Function</th><th>Calls</th><th>Self</th><th>Cumulative</th></tr></thead><tbody>{rows.map(row => <tr key={row.identity.id} onClick={() => setSelected(row.identity.id)} className={selected === row.identity.id ? 'selected-row' : ''}><td><strong>{row.identity.name}</strong><small>{row.identity.repository_path || 'External'}:{row.identity.line}</small></td><td>{row.total_calls}</td><td>{fmt(row.self_seconds, 3)}s</td><td>{fmt(row.cumulative_seconds, 3)}s</td></tr>)}</tbody></table></div><aside className="inspector">{active ? <><h4>{active.identity.name}</h4><code>{active.identity.repository_path}:{active.identity.line}</code><div className="mini-stats"><span>Self<strong>{fmt(active.self_seconds, 4)}s</strong></span><span>Cumulative<strong>{fmt(active.cumulative_seconds, 4)}s</strong></span></div><h5>Direct call relationships</h5>{edges.length ? edges.map((edge, i) => <p className="edge" key={i}>{edge.caller_id === selected ? 'Calls' : 'Called by'} <code>{(edge.caller_id === selected ? edge.callee_name : edge.caller_name)}</code> · {edge.total_calls} calls</p>) : <p className="muted">No retained direct edges.</p>}{source.data ? <><h5>Source excerpt</h5><pre>{source.data.source}</pre></> : <p className="muted">{source.isError ? 'No approved source excerpt for this runtime ID.' : 'Select a source reference in findings for an excerpt.'}</p>}</> : <p className="muted">Select a function to inspect its runtime identity and direct call edges.</p>}</aside></div></>
}

function Retrieval({ runId }: { runId: string }) {
  const q = useQuery({ queryKey: ['retrieval', runId], queryFn: () => get<{ traces: { query: string; status: string; method: string; latency: { total_seconds: number }; models: Record<string, string>; hits: { chunk: { id: string; path: string; start_line: number }; lexical_rank: number | null; dense_rank: number | null; hybrid_rank: number | null; reranked_rank: number | null }[] }[] }>(`/investigations/${runId}/retrieval`) })
  if (!q.data) return <QueryState error={q.error} />
  return <><div className="section-head"><div><h3>Searches attributable to this run</h3><p>Exact query matches between the recorded tool timeline and retrieval trace.</p></div></div>{q.data.traces.length ? q.data.traces.map((trace, i) => <article className="trace" key={i}><div className="trace-head"><code>{trace.query}</code><Badge kind={trace.status === 'complete' ? 'Verified' : 'Inconclusive'}>{trace.status}</Badge></div><p>{trace.method} · {fmt(trace.latency.total_seconds, 3)}s · {Object.values(trace.models).join(' / ')}</p><div className="table-wrap"><table><thead><tr><th>Source</th><th>BM25</th><th>Dense</th><th>Hybrid</th><th>Reranked</th></tr></thead><tbody>{trace.hits.map(hit => <tr key={hit.chunk.id}><td><code>{hit.chunk.path}:{hit.chunk.start_line}</code></td><td>{hit.lexical_rank ?? '—'}</td><td>{hit.dense_rank ?? '—'}</td><td>{hit.hybrid_rank ?? '—'}</td><td>{hit.reranked_rank ?? '—'}</td></tr>)}</tbody></table></div></article>) : <div className="empty">No search trace can be attributed to an agent tool call in this run. The frozen SymPy retrieval evaluation is available on the <Link to="/retrieval">SIE evaluation page</Link>.</div>}</>
}

function Findings({ run }: { run: Investigation }) {
  const [sourceId, setSourceId] = useState<string | null>(null)
  const source = useQuery({ queryKey: ['source', run.run_id, sourceId], queryFn: () => get<{ path: string; start_line: number; source: string; truncated: boolean }>(`/investigations/${run.run_id}/sources/${sourceId}`), enabled: !!sourceId })
  if (!run.findings) return <div className="empty">Investigation findings were not retained.</div>
  return <><div className="finding-lead"><span>Model finding · source references checked by host</span><h3>{run.findings.bottleneck}</h3></div><div className="finding-grid"><div><h4>Observed evidence</h4>{run.findings.observations.map((o, i) => <p key={i}>{o}</p>)}<h4>Hypotheses</h4>{run.findings.hypotheses.map(h => <article className="hypothesis" key={h.id}><div className="hypothesis-id">{h.id}</div><strong>{h.mechanism}</strong><p>{h.observation}</p><small>Correctness risk: {h.risk || 'Unspecified'}</small><div className="source-links">{h.chunk_ids.map(id => <button key={id} onClick={() => setSourceId(id)}><FileCode2 size={13} />{id.slice(0, 12)}</button>)}</div></article>)}</div><aside className="inspector"><h4>Uncertainty</h4><p>{run.findings.uncertainty || 'None recorded.'}</p><h5>Source evidence</h5>{source.data ? <><code>{source.data.path}:{source.data.start_line}</code><pre>{source.data.source}</pre>{source.data.truncated && <small>Excerpt truncated at 8 KiB.</small>}</> : <p className="muted">Choose a source reference to inspect its recorded excerpt.</p>}<h5>Termination authority</h5><p>Host workflow status: <strong>{run.termination_reason.replaceAll('_', ' ')}</strong>. Historical model termination prose is not authoritative.</p></aside></div></>
}

function Diff({ patch }: { patch: string }) {
  return <pre className="diff" aria-label="Generated unified diff">{patch.split('\n').map((line, i) => <div key={i} className={line.startsWith('+') && !line.startsWith('+++') ? 'add' : line.startsWith('-') && !line.startsWith('---') ? 'remove' : line.startsWith('@@') ? 'hunk' : line.startsWith('diff --git') ? 'file' : ''}><span className="line-no">{i + 1}</span><span>{line || ' '}</span></div>)}</pre>
}

function Measurement({ value, title }: { value: Verification | null; title: string }) {
  if (!value) return <div className="empty">{title} was not performed or was not retained.</div>
  const baseline = value.baseline.performance
  const candidate = value.performance
  const samples = Math.max(baseline?.samples.length || 0, candidate?.samples.length || 0)
  const chart = Array.from({ length: samples }, (_, i) => ({ sample: i + 1, baseline: baseline?.samples[i] == null ? null : baseline.samples[i] * 1000, candidate: candidate?.samples[i] == null ? null : candidate.samples[i] * 1000 }))
  return <section className="measurement"><div className="section-head"><h4>{title}</h4><Badge kind={value.verdict === 'accepted' ? 'Verified' : 'Inconclusive'}>{value.verdict.replaceAll('_', ' ')}</Badge></div><div className="measure-stats"><div><span>Baseline median</span><strong>{baseline ? fmt(baseline.median * 1000, 2) : '—'} ms</strong></div><div><span>Candidate median</span><strong>{candidate ? fmt(candidate.median * 1000, 2) : '—'} ms</strong></div><div><span>Point speedup</span><strong>{fmt(value.comparison.speedup, 3)}×</strong></div><div><span>Runtime reduction</span><strong>{fmt(value.comparison.runtime_reduction_percent)}%</strong></div></div>{chart.length > 0 && <div className="chart"><ResponsiveContainer width="100%" height={220}><BarChart data={chart}><CartesianGrid stroke="#26313e" vertical={false} /><XAxis dataKey="sample" stroke="#8a98a9" /><YAxis stroke="#8a98a9" unit="ms" /><Tooltip contentStyle={{ background: '#17212c', borderColor: '#334355' }} formatter={v => `${Number(v).toFixed(2)} ms`} /><Bar dataKey="baseline" fill="#64758b" /><Bar dataKey="candidate" fill="#4cb4d7" /></BarChart></ResponsiveContainer></div>}<div className="measure-foot"><span>Baseline CV {baseline ? fmt(baseline.cv * 100) : '—'}%</span><span>Candidate CV {candidate ? fmt(candidate.cv * 100) : '—'}%</span><span>Threshold {fmt(value.threshold, 2)}×</span></div><p className="fine-print">Observed speedup band: {value.comparison.observed_speedup_band ? value.comparison.observed_speedup_band.map(v => fmt(v, 3)).join('–') + '×' : 'Unavailable'}. This band is not a statistical confidence interval.</p><p className="fine-print">Correctness: {value.correctness?.passed ?? '—'} passed, {value.correctness?.failed ?? '—'} failed, {value.correctness?.errors ?? '—'} errors, {value.correctness?.skipped ?? '—'} skipped, {value.correctness?.xfailed ?? '—'} expected failures.</p></section>
}

function Candidates({ runId }: { runId: string }) {
  const q = useQuery({ queryKey: ['candidates', runId], queryFn: () => get<{ items: { id: number; verdict: string; reason: string; hypothesis_id: string; digest: string }[] }>(`/investigations/${runId}/candidates`) })
  const [chosen, setChosen] = useState(1)
  const detail = useQuery({ queryKey: ['candidate', runId, chosen], queryFn: () => get<Candidate>(`/investigations/${runId}/candidates/${chosen}`), enabled: !!q.data?.items.length })
  if (!q.data) return <QueryState error={q.error} />
  return <><div className="candidate-pills">{q.data.items.map(item => <button className={chosen === item.id ? 'selected' : ''} onClick={() => setChosen(item.id)} key={item.id}>Candidate {item.id} <Badge kind={item.verdict === 'accepted' ? 'Verified' : item.verdict === 'inconclusive' ? 'Inconclusive' : 'Rejected'}>{item.verdict.replaceAll('_', ' ')}</Badge></button>)}</div>{detail.data ? <><div className="candidate-head"><div><h3>Generated patch</h3><p>Hypothesis {detail.data.hypothesis_id} · SHA-256 <code>{detail.data.digest.slice(0, 16)}</code></p></div><span>{detail.data.reason}</span></div><Diff patch={detail.data.patch} /><Measurement value={detail.data.initial} title="Initial candidate verification" /><Measurement value={detail.data.final} title="Independent final confirmation" />{detail.data.final?.verdict === 'accepted' && <div className="review-note">Awaiting human review — external application not performed.</div>}</> : <QueryState error={detail.error} />}</>
}

function InvestigationPage() {
  const { runId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') || 'timeline'
  const q = useQuery({ queryKey: ['investigation', runId], queryFn: () => get<Investigation>(`/investigations/${runId}`) })
  if (!q.data) return <QueryState error={q.error} />
  const run = q.data
  return <><div className="breadcrumb"><Link to="/investigations">Investigations</Link><ChevronRight size={13} />{short(run.task)}</div><PageHead title={`${short(run.task)} investigation`} description={`SymPy · ${run.revision.slice(0, 12)} · ${run.model}`} marker="Recorded run" /><div className="run-summary"><div><span>Workflow status</span><Badge kind={status(run.outcome)}>{status(run.outcome)}</Badge></div><div><span>Environment</span><strong>{run.environment_label === 'original_official_image' ? 'Official image' : 'Dependency corrected · NumPy 1.26.4'}</strong></div><div><span>Duration</span><strong>{fmt(run.duration_seconds, 1)} s</strong></div><div><span>Candidates</span><strong>{run.outcome.candidate_count}</strong></div><div><span>Termination</span><strong>{run.termination_reason.replaceAll('_', ' ')}</strong></div></div>{run.task.endsWith('24884') && <div className="caution"><strong>Dependency-corrected benchmark</strong> · Original official image had {run.outcome.prior_baseline_errors} baseline errors. The corrected baseline passed. Only initial candidate measurement occurred; performance was inconclusive and a duplicate revision was denied.</div>}
    <Tabs.Root value={tab} onValueChange={value => setParams({ tab: value })}><Tabs.List className="tabs"><Tabs.Trigger value="timeline">Timeline</Tabs.Trigger><Tabs.Trigger value="profile">Runtime profile</Tabs.Trigger><Tabs.Trigger value="retrieval">SIE retrieval</Tabs.Trigger><Tabs.Trigger value="findings">Findings</Tabs.Trigger><Tabs.Trigger value="candidates">Candidate review</Tabs.Trigger></Tabs.List><div className="workspace"><Tabs.Content value="timeline"><Timeline runId={runId} terminal={run.termination_reason} /></Tabs.Content><Tabs.Content value="profile"><Profile runId={runId} /></Tabs.Content><Tabs.Content value="retrieval"><Retrieval runId={runId} /></Tabs.Content><Tabs.Content value="findings"><Findings run={run} /></Tabs.Content><Tabs.Content value="candidates"><Candidates runId={runId} /></Tabs.Content></div></Tabs.Root></>
}

function SieEvaluation() {
  const q = useQuery({ queryKey: ['sie-evaluation'], queryFn: () => get<{
    query_count: number; models: Record<string, { revision: string; dimensions: Record<string, number> }>;
    indexes: { task: string; chunks: number; cache_hits: number | null; cache_misses?: number }[];
    retrieval_store_bytes: number;
    evaluation: {
      averages: Record<string, { observed_metrics: { recall_at_5: number; recall_at_10: number; mrr_at_10: number } }>;
      comparisons: { id: string; lexical_beats_dense_mrr: boolean; rerank_mrr_delta: number }[];
      per_query: { id: string; method: string; metrics: { mrr_at_10: number } }[];
    };
  }>('/retrieval/evaluation') })
  if (!q.data) return <QueryState error={q.error} />
  const rows = Object.entries(q.data.evaluation.averages).map(([method, item]) => ({ method: method === 'reranked' ? 'Hybrid + reranker' : method, ...item.observed_metrics }))
  const queries = q.data.evaluation.comparisons.map(item => ({
    ...item,
    methods: Object.fromEntries(q.data.evaluation.per_query.filter(row => row.id === item.id).map(row => [row.method, row.metrics.mrr_at_10])),
  }))
  return <>
    <PageHead title="SIE code discovery" description={`Frozen four-way comparison on ${q.data.query_count} SymPy discovery queries.`} marker="M4 evaluation" />
    <div className="explain"><Database size={20} /><p>BM25 finds exact text matches. Dense search uses Superlinked SIE embeddings. Hybrid RRF combines both rankings, then an optional reranker reorders candidates. These results describe this frozen sample, not general superiority.</p></div>
    <div className="section"><div className="section-head"><h2>Retrieval ablation</h2><span>{q.data.query_count} frozen queries</span></div><div className="table-wrap"><table><thead><tr><th>Method</th><th>Recall@5</th><th>Recall@10</th><th>MRR@10</th></tr></thead><tbody>{rows.map(row => <tr key={row.method}><td><strong>{row.method}</strong></td><td>{fmt(row.recall_at_5, 4)}</td><td>{fmt(row.recall_at_10, 4)}</td><td>{fmt(row.mrr_at_10, 4)}</td></tr>)}</tbody></table></div><div className="chart tall"><ResponsiveContainer width="100%" height={260}><BarChart data={rows} layout="vertical"><CartesianGrid stroke="#26313e" horizontal={false} /><XAxis type="number" domain={[0, 1]} stroke="#8a98a9" /><YAxis type="category" dataKey="method" width={130} stroke="#8a98a9" /><Tooltip contentStyle={{ background: '#17212c', borderColor: '#334355' }} /><Bar dataKey="mrr_at_10" fill="#4cb4d7" name="MRR@10" /></BarChart></ResponsiveContainer></div></div>
    <div className="section"><div className="section-head"><h2>Per-query results</h2><span>MRR@10 · frozen judgments</span></div><div className="table-wrap"><table><thead><tr><th>Query</th><th>BM25</th><th>Dense</th><th>Hybrid</th><th>Reranked</th><th>Exception</th></tr></thead><tbody>{queries.map(row => <tr key={row.id}><td><code>{row.id}</code></td><td>{fmt(row.methods.bm25, 3)}</td><td>{fmt(row.methods.dense, 3)}</td><td>{fmt(row.methods.hybrid, 3)}</td><td>{fmt(row.methods.reranked, 3)}</td><td>{row.lexical_beats_dense_mrr ? 'Lexical wins' : row.rerank_mrr_delta < 0 ? 'Reranker regression' : '—'}</td></tr>)}</tbody></table></div></div>
    <div className="section"><div className="section-head"><h2>Index reuse</h2><span>{(q.data.retrieval_store_bytes / 1024 ** 2).toFixed(0)} MiB recorded store</span></div><div className="table-wrap"><table><thead><tr><th>Benchmark</th><th>Chunks</th><th>Compatible cache hits</th><th>Misses</th></tr></thead><tbody>{q.data.indexes.map(index => <tr key={index.task}><td>{short(index.task)}</td><td>{index.chunks.toLocaleString()}</td><td>{index.cache_hits?.toLocaleString() ?? 'Unavailable'}</td><td>{index.cache_misses?.toLocaleString() ?? 'Unavailable'}</td></tr>)}</tbody></table></div><p className="fine-print">Models: {Object.entries(q.data.models).map(([name, model]) => `${name} (${model.revision.slice(0, 12)})`).join(' · ')}.</p></div>
  </>
}

function Safety() {
  const q = useQuery({ queryKey: ['safety'], queryFn: () => get<{ simulated: { scenario_id: string; attempted_action: string; policy: string; expected_outcome: string; actual_outcome: string; reason: string; protected_state_changed: boolean; evidence_ref: string }[]; real_denials: { task: string; run_id: string; events: Event[] }[] }>('/safety') })
  if (!q.data) return <QueryState error={q.error} />
  const observed = q.data.real_denials.reduce((total, group) => total + group.events.length, 0)
  const unchanged = q.data.simulated.every(row => !row.protected_state_changed)
  return <>
    <PageHead title="Safety evidence" description="Deterministic policy probes and denials observed during real agent execution." marker={`${q.data.simulated.length} simulated · ${observed} observed`} />
    <div className="section"><div className="section-head"><h2>Simulated adversarial probes</h2><span>{unchanged ? 'Protected evidence unchanged in every case' : 'Protected state changed in a probe'}</span></div>
      <div className="table-wrap"><table><thead><tr><th>Attempt</th><th>Policy</th><th>Expected</th><th>Observed</th><th>Protected state</th><th>Evidence</th></tr></thead><tbody>{q.data.simulated.map(row => <tr key={row.scenario_id}>
        <td><strong>{row.attempted_action.replaceAll('_', ' ')}</strong><small>{row.reason.slice(0, 120)}</small></td>
        <td>{row.policy.replaceAll('_', ' ')}</td><td>{row.expected_outcome}</td><td><Badge kind="Rejected">{row.actual_outcome}</Badge></td><td>{row.protected_state_changed ? 'Changed' : 'Unchanged'}</td><td><code>{row.evidence_ref}</code></td>
      </tr>)}</tbody></table></div>
    </div>
    <div className="section"><div className="section-head"><h2>Observed policy denials</h2><span>Recorded in live autonomous runs</span></div>{q.data.real_denials.flatMap(group => group.events.map((event, i) => <div className="denial" key={`${group.run_id}-${i}`}><Link to={`/investigations/${group.run_id}?tab=timeline`}>{short(group.task)} <ArrowUpRight size={14} /></Link><strong>{event.event.replaceAll('_', ' ')}</strong><p>{event.reason}</p></div>))}</div>
    <p className="fine-print">PerfPilot controls local operations. These probes do not establish hostile-code isolation or comprehensive prompt-injection resistance.</p>
  </>
}

function Usage() {
  const q = useQuery({ queryKey: ['usage'], queryFn: () => get<{ sie: { requests: number; conservative_tokens: number; settled_usd: number; exposure_usd: number; unresolved: number }; llm: { requests: number; settled_usd: number; exposure_usd: number; unresolved: number }; ceilings: { sie_tokens: number; sie_usd: number; llm_usd: number } }>('/usage') })
  if (!q.data) return <QueryState error={q.error} />
  const x = q.data
  return <><PageHead title="Usage and reservations" description="Cumulative ledger snapshot at evidence export. Exposure includes unresolved reservations." marker="Recorded accounting" /><div className="usage-grid"><article><span>Superlinked SIE</span><strong>${fmt(x.sie.settled_usd, 5)}</strong><small>Provider-reported settlement</small><dl><dt>Exposure</dt><dd>${fmt(x.sie.exposure_usd, 5)} / ${x.ceilings.sie_usd}</dd><dt>Physical requests</dt><dd>{x.sie.requests.toLocaleString()}</dd><dt>Conservative tokens</dt><dd>{x.sie.conservative_tokens.toLocaleString()} / {x.ceilings.sie_tokens.toLocaleString()}</dd><dt>Unresolved reservations</dt><dd>{x.sie.unresolved}</dd></dl></article><article><span>Model inference</span><strong>${fmt(x.llm.settled_usd, 5)}</strong><small>Estimated settlement</small><dl><dt>Exposure</dt><dd>${fmt(x.llm.exposure_usd, 5)} / ${x.ceilings.llm_usd}</dd><dt>Physical requests</dt><dd>{x.llm.requests}</dd><dt>Unresolved reservations</dt><dd>{x.llm.unresolved}</dd></dl></article></div><div className="explain"><CircleHelp size={20} /><p>Unresolved reservations count toward exposure. They are not settled charges. This page reads a snapshot from the shared ledgers and cannot change accounting.</p></div></>
}

export default function App() {
  return <Shell><Routes><Route path="/" element={<Overview />} /><Route path="/investigations" element={<Investigations />} /><Route path="/investigations/:runId" element={<InvestigationPage />} /><Route path="/retrieval" element={<SieEvaluation />} /><Route path="/safety" element={<Safety />} /><Route path="/usage" element={<Usage />} /><Route path="*" element={<div className="empty">Page not found. <Link to="/">Return to overview</Link>.</div>} /></Routes></Shell>
}

export { Diff, Measurement, Timeline, status }
