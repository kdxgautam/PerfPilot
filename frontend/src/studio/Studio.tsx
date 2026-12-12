import { useCallback, useEffect, useMemo, useState } from 'react'
import { useOperatingMode, type Event } from '../api'
import { Pipeline, Stream } from '../workspace/Replay'
import { stageStates, stagesOf } from '../workspace/replay'
import { Code, type Language } from './highlight'
import { call } from './http'
import { LocalRepositories } from './Local'
import { InvestigationHistory, OptimizationReport } from './Report'
import { OneClick } from './OneClick'

type Session = { csrf: string }
type Capabilities = { profile: boolean; live: boolean; repo_check: boolean; index_check: boolean; scripted: boolean }
export type Repo = {
  id: string; kind: 'registered' | 'custom' | 'fixture'; title: string; task?: string; repository?: string; revision?: string
  description?: string; image_reference?: string; pinned_image_id?: string | null; config_sha256?: string; config?: string | null
  tests?: number; test_selections?: number; capabilities: Capabilities; limitations: string[]; config_error: string | null
}
type PrepFile = { role: string; title: string; language: Language; source: string; note: string; available: boolean; content: string | null; sha256: string | null }
type Readiness = { repository: string; revision: string; image_reference: string; pinned_image_id: string | null; local_image_id: string | null; image_created: string | null; image_ready: boolean; problems: string[]; commands: string[]; pinning: string }
type Catalog = {
  providers: { id: string; label: string }[]
  contracts: { id: string; provider?: string; model: string; reasoning?: string }[]
  policies: { id: string; label: string }[]
  budgets: { llm_run_usd: { default: number; max: number } }
  credentials_present?: Record<string, boolean>
}
type Hotspot = { name: string; path?: string; line?: number; self_seconds?: number; cumulative_seconds?: number }
type Result = {
  command?: string; exit_code?: number; approval_request?: { authorization_id: string }; final_verdict?: string; final_speedup?: number
  error?: string; message?: string; problems?: string[]; config_sha256?: string; spec_sha256?: string; index_id?: string
  chunks?: number; cache_hits?: number; cache_misses?: number; hotspots?: Hotspot[]; preparation?: Record<string, boolean>
}
type Job = { id: string; kind: string; label: string; state: string; mode: string; task: string | null; repository?: string | null; exit_code: number | null; result: (Result & { result?: Result }) | null; last_seq: number }
type Manifest = {
  authorization_id: string; repository_id: string; status: string; consumed: boolean; sha256: string; confirmation_phrase: string
  task: string; repository: string; revision: string; provider: string; model: string; reasoning: string; investigation_policy: string
  stale: string[]; retrieval: { index_id: string; chunks: number; expected_new_embeddings: number }
  identity?: { original_image_id: string; config_sha256: string | null; spec_sha256: string | null; image_reference: string | null }
  limits: { maximum_new_spend_usd: number; llm_run_usd: number; max_retrieval_reservation_usd: number; max_model_requests: number; max_searches: number }
}
type Line = { schema: string; type: string; event?: Event; message?: string; result?: Result; exit_code?: number }
type Action = 'profile' | 'live' | 'scripted'
type Draft = { config: string; workload: string; dockerfile: string }
type DraftResult = { valid: boolean; problems: string[]; task?: string; repository?: string; revision?: string; image_reference?: string; local_image?: string; tests?: number; next_steps?: string[] }

export const STEPS = ['Repository', 'Environment', 'Docker image', 'Retrieval index', 'Investigation', 'Review and start'] as const
const NEW = '__new__'
const DEFAULT_CONTRACT = 'deepseek-v4.1-flash-high'

function tokenFromHash(): string | null {
  return new URLSearchParams(window.location.hash.slice(1)).get('token')
}

const resultOf = (job: Job | null | undefined): Result | null => job?.result?.result ?? job?.result ?? null
// Exit 5 means "refused before execution". When it carries a pending manifest id, the command
// succeeded at its job (a free preflight wrote a request), so it is shown as awaiting approval.
// Exit 5 without a manifest id is a genuine refusal and keeps its label.
const OPERATION: Record<string, Record<string, string>> = {
  image_build: { running: 'Building Docker image', succeeded: 'Docker image built', infrastructure: 'Docker build failed', cancelled: 'Docker build cancelled', refused: 'Docker build refused' },
  derived_prepare: { running: 'Preparing derived images', succeeded: 'Derived images prepared', infrastructure: 'Derived image preparation failed', cancelled: 'Derived image preparation cancelled', refused: 'Derived image preparation refused' },
  index_run: { running: 'Indexing source (paid SIE)', succeeded: 'Index ready', infrastructure: 'Indexing failed', cancelled: 'Indexing cancelled', refused: 'Indexing refused' },
  index_check: { running: 'Checking index readiness', succeeded: 'Index fully cached', refused: 'Index check refused' },
  repo_check: { running: 'Checking repository', succeeded: 'Repository check passed', refused: 'Repository check failed' },
  profile: { running: 'Profiling baseline', succeeded: 'Baseline profile complete' },
  run: { running: 'Investigation running', succeeded: 'Investigation complete: accepted', not_accepted: 'Investigation complete: not accepted', inconclusive: 'Investigation complete: inconclusive', cancelled: 'Investigation cancelled' },
}

export function jobStatus(job: Job): { label: string; exit: string } {
  const pending = job.state === 'refused' && !!resultOf(job)?.approval_request?.authorization_id
  const exit = job.exit_code === null ? '' : pending ? `CLI exit ${job.exit_code}: approval required` : `exit ${job.exit_code}`
  if (pending) return { label: job.kind === 'index_check' ? 'Embeddings missing: indexing request awaiting approval' : 'Awaiting operator approval', exit }
  if (job.state === 'cancelling') return { label: 'Cancelling…', exit }
  return { label: OPERATION[job.kind]?.[job.state] ?? job.state, exit }
}

const short = (value?: string | null, n = 19) => value ? (value.length > n ? `${value.slice(0, n)}…` : value) : '—'

export function StudioPage() {
  const mode = useOperatingMode()
  if (mode.isLoading) return <div className="studio"><p role="status">Checking the operating mode…</p></div>
  if (mode.data !== 'local_operator') return <div className="studio"><h1>PerfPilot Studio</h1><p role="status">Studio is a local operator feature and is not part of this public, read-only deployment. Start it with <code>perfpilot studio</code> on your own machine. Recorded investigations can be replayed from the Investigations page.</p></div>
  return <LocalStudio />
}

function LocalStudio() {
  const [session, setSession] = useState<Session | null>(null)
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [repos, setRepos] = useState<Repo[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  // Wizard state, kept across steps and reset downstream when the repository changes.
  const [step, setStep] = useState(0)
  const [repoId, setRepoId] = useState('')
  const [files, setFiles] = useState<PrepFile[] | null>(null)
  const [readiness, setReadiness] = useState<Readiness | null>(null)
  const [reuse, setReuse] = useState<string | null>(null)
  const [checks, setChecks] = useState<Record<string, { repo?: Job; index?: Job }>>({})
  const [action, setAction] = useState<Action | null>(null)
  const [provider, setProvider] = useState('superlinked')
  const [policy, setPolicy] = useState('m19')
  const [contractId, setContractId] = useState(DEFAULT_CONTRACT)
  const [limit, setLimit] = useState('2')
  const [draft, setDraft] = useState<Draft>({ config: '', workload: '', dockerfile: '' })
  const [draftResult, setDraftResult] = useState<DraftResult | null>(null)
  // Execution state, shared with M20.
  const [job, setJob] = useState<Job | null>(null)
  const [lines, setLines] = useState<Map<number, Line>>(new Map())
  const [manifest, setManifest] = useState<Manifest | null>(null)
  const [preflightKey, setPreflightKey] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [report, setReport] = useState<{ repo: string; run: string } | null>(null)
  const [mode, setMode] = useState<'simple' | 'advanced'>(() => (window.sessionStorage.getItem('perfpilot-studio-mode') === 'advanced' ? 'advanced' : 'simple'))
  const switchMode = (next: 'simple' | 'advanced') => { window.sessionStorage.setItem('perfpilot-studio-mode', next); setMode(next) }

  const repo = repos.find(r => r.id === repoId) ?? null
  const configKey = JSON.stringify({ repoId, provider, contractId: provider === 'superlinked' ? contractId : null, policy, limit })
  const jobId = job?.id
  const reloadRepos = useCallback(() => call<{ items: Repo[] }>('repositories').then(data => { setRepos(data.items); return data.items }).catch(e => { setError(String(e)); return [] as Repo[] }), [])
  const authorizationId = resultOf(job)?.approval_request?.authorization_id

  useEffect(() => {
    let active = true
    const token = tokenFromHash()
    if (token) window.history.replaceState(null, '', window.location.pathname + window.location.search)
    const enter = token ? call<Session>('session', undefined, { token }) : call<Session>('session')
    enter.then(s => { if (active) { setSession(s); window.dispatchEvent(new Event('perfpilot-studio-session')) } }).catch(e => { if (active) setError(String(e)) })
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (!session) return
    call<Catalog>('catalog').then(setCatalog).catch(e => setError(String(e)))
    reloadRepos()
    call<{ items: Job[] }>('jobs').then(data => {
      const running = data.items.find(j => j.state === 'running' || j.state === 'cancelling')
      if (running) setJob(running)
    }).catch(e => setError(String(e)))
  }, [session, reloadRepos])

  // Live job stream (unchanged M20 behavior: SSE with sequence ids plus status polling).
  useEffect(() => {
    if (!jobId || !session) return
    const source = new EventSource(`/api/v1/studio/jobs/${jobId}/events`)
    let lastSeen = 0
    source.onmessage = message => {
      try {
        const line = JSON.parse(message.data) as Line
        const seq = Number(message.lastEventId)
        if (Number.isSafeInteger(seq)) { lastSeen = Math.max(lastSeen, seq); setLines(old => new Map(old).set(seq, line)) }
      } catch { setError('A live event could not be read') }
    }
    const timer = window.setInterval(() => {
      call<Job>(`jobs/${jobId}`).then(next => {
        setJob(next)
        if (next.state !== 'running' && next.state !== 'cancelling' && lastSeen >= next.last_seq) { window.clearInterval(timer); source.close() }
      }).catch(e => setError(String(e)))
    }, 1500)
    return () => { source.close(); window.clearInterval(timer) }
  }, [jobId, session])

  // Record finished readiness checks against the repository they ran for.
  useEffect(() => {
    if (!job || job.state === 'running' || job.state === 'cancelling' || !job.repository) return
    const slot = job.kind === 'repo_check' ? 'repo' : job.kind === 'index_check' ? 'index' : null
    if (!slot) return
    setChecks(old => old[job.repository!]?.[slot]?.id === job.id && old[job.repository!]?.[slot]?.state === job.state ? old : { ...old, [job.repository!]: { ...old[job.repository!], [slot]: job } })
  }, [job])

  useEffect(() => {
    if (job?.kind !== 'preflight' || !authorizationId || !job.repository || manifest?.authorization_id === authorizationId) return
    call<Manifest>(`authorizations/${authorizationId}?repository=${encodeURIComponent(job.repository)}`).then(setManifest).catch(e => setError(String(e)))
  }, [job?.kind, job?.repository, authorizationId, manifest?.authorization_id])

  // Selecting a repository resets everything that depended on the previous one.
  function selectRepo(id: string, list: Repo[] = repos) {
    if (id === repoId) return
    setRepoId(id); setFiles(null); setReadiness(null); setReuse(null); setManifest(null); setConfirmation(''); setDraftResult(null)
    const next = list.find(r => r.id === id)
    setAction(next?.capabilities.live ? 'live' : next?.capabilities.scripted ? 'scripted' : next?.capabilities.profile ? 'profile' : null)
  }

  useEffect(() => {
    if (!session || !repoId || repoId === NEW || step < 1) return
    if (!files) call<{ files: PrepFile[] }>(`repositories/${repoId}/files`).then(d => setFiles(d.files)).catch(e => setError(String(e)))
    if (step >= 2 && !readiness) call<Readiness>(`repositories/${repoId}/readiness`).then(setReadiness).catch(e => setError(String(e)))
  }, [session, repoId, step, files, readiness])

  const ordered = useMemo(() => [...lines.entries()].sort((a, b) => a[0] - b[0]).map(([, line]) => line), [lines])
  const events = useMemo(() => ordered.filter((line): line is Line & { event: Event } => line.type === 'event' && !!line.event).map(line => line.event), [ordered])
  const stages = useMemo(() => stagesOf(events), [events])
  const states = useMemo(() => stageStates(events, stages, events.length), [events, stages])
  const working = job?.state === 'running' || job?.state === 'cancelling'

  async function act(fn: () => Promise<Job | Manifest | void>) {
    setError(''); setBusy(true)
    try {
      const value = await fn()
      if (value && 'kind' in value && 'last_seq' in value) {
        if (value.id !== job?.id) { setLines(new Map()); if (value.kind === 'preflight') setManifest(null) }
        setJob(value)
      } else if (value && 'authorization_id' in value) setManifest(value)
    } catch (e) { setError(String(e)) } finally { setBusy(false) }
  }

  const repoCheck = checks[repoId]?.repo
  const indexCheck = checks[repoId]?.index
  const repoCheckPassed = repoCheck?.state === 'succeeded' && resultOf(repoCheck)?.config_sha256 === repo?.config_sha256
  const indexReady = indexCheck?.state === 'succeeded' && resultOf(indexCheck)?.cache_misses === 0
  const anyAction = !!repo && (repo.capabilities.profile || repo.capabilities.live || repo.capabilities.scripted)
  const contracts = (catalog?.contracts ?? []).filter(c => !c.provider || c.provider === 'superlinked')
  const credentialMissing = action === 'live' && catalog?.credentials_present && catalog.credentials_present[provider] === false
  const limitValue = Number(limit)
  const limitOk = Number.isFinite(limitValue) && limitValue > 0 && limitValue <= (catalog?.budgets.llm_run_usd.max ?? 10)

  const blockers: string[][] = [
    repoId === '' ? ['Choose a repository.'] : repo?.config_error ? [`Configuration error: ${repo.config_error}`] : [],
    repoId === NEW ? ['Draft validation only: this configuration is not registered and cannot continue. To use it, save it on disk, add it to the registry and restart Studio (steps above).'] : !files ? ['Loading preparation files…'] : [],
    !anyAction ? (repo?.limitations ?? ['This repository has no executable workflow here.'])
      : !readiness ? ['Checking the local image…']
        : !readiness.image_ready ? readiness.problems
          : reuse !== readiness.local_image_id ? ['Confirm reuse of the prepared image.']
            : repo?.capabilities.repo_check && !repoCheckPassed ? ['Run the repository check and wait for it to pass.'] : [],
    working && (job?.kind === 'index_check') ? ['Wait for the index readiness check to finish.'] : [],
    !action ? ['Choose what to run.']
      : action === 'live' && repo?.capabilities.index_check && !indexReady ? ['Autonomous optimization needs a fully cached index. Run the readiness check in step 4, or choose a baseline profile.']
        : action === 'live' && provider === 'superlinked' && !contractId ? ['Choose a Superlinked model contract.']
          : action === 'live' && !limitOk ? ['Set an LLM ceiling within the allowed range.'] : [],
    [],
  ]
  const canContinue = blockers[step].length === 0 && !busy

  function preflight() {
    setPreflightKey(configKey)
    const target = repo?.kind === 'custom' ? { config_id: repo.id } : { task: repo?.task }
    return call<Job>('preflight', session!.csrf, { ...target, provider, policy, contract_id: provider === 'superlinked' ? contractId : null, llm_run_usd: limitValue })
  }

  if (!session) return <div className="studio"><h1>PerfPilot Studio</h1><p role="status">{error || 'Opening local operator session…'}</p><p>Launch Studio with <code>perfpilot studio</code> and open the printed URL in this browser.</p></div>
  if (mode === 'simple') return <div className="studio">
    <div className="ws-banner"><span className="ws-live-dot" aria-hidden /><strong>LOCAL STUDIO</strong><span>One approval runs preparation, indexing and optimization within your reviewed limits.</span></div>
    <OneClick csrf={session.csrf} onAdvanced={() => switchMode('advanced')} />
  </div>
  const manifestStale = !!manifest && (manifest.stale.length > 0 || preflightKey !== configKey || manifest.repository_id !== repoId)

  return <div className="studio">
    <div className="ws-banner"><span className="ws-live-dot" aria-hidden /><strong>LOCAL STUDIO</strong><span>Operator controlled execution on this machine. Live runs use a reviewed, single-use authorization.</span></div>
    <header className="ws-head"><div><h1>New investigation</h1><p className="muted">Advanced mode: prepare a repository, confirm its environment and index, then review and start each step.</p></div><button className="ws-btn" onClick={() => switchMode('simple')}>One-click mode</button></header>
    <ol className="stepper" aria-label="Investigation steps">{STEPS.map((name, i) =>
      <li key={name} className={i === step ? 'current' : i < step ? 'done' : ''} aria-current={i === step ? 'step' : undefined}>
        <button type="button" disabled={i > step} onClick={() => setStep(i)}><span>{i + 1}</span>{name}</button></li>)}</ol>
    {error && <p className="state" role="alert">{error}</p>}
    <InvestigationHistory refreshKey={`${job?.id ?? ''}:${job?.state ?? ''}`} onOpen={(repo, run) => setReport({ repo, run })} />
    {report && <OptimizationReport key={`${report.repo}/${report.run}`} repositoryId={report.repo} runId={report.run} onClose={() => setReport(null)} />}

    <section className="studio-step" aria-label={STEPS[step]}>
      {step === 0 && <><StepRepository repos={repos} selected={repoId} onSelect={id => selectRepo(id)} />
        <LocalRepositories csrf={session.csrf} busy={busy} job={job} run={fn => act(fn as () => Promise<Job>)} onRegistered={reloadRepos}
          onUse={id => { reloadRepos().then(list => selectRepo(id, list)) }} /></>}
      {step === 1 && (repoId === NEW
        ? <StepDraft draft={draft} setDraft={setDraft} result={draftResult} busy={busy}
          onValidate={() => act(async () => { setDraftResult(await call<DraftResult>('repositories/draft', session.csrf, { config: draft.config, workload: draft.workload })) })} />
        : repo && <StepEnvironment repo={repo} files={files} />)}
      {step === 2 && repo && <StepDocker repo={repo} readiness={readiness} reuse={reuse} busy={busy || working} check={repoCheck} passed={repoCheckPassed}
        onRecheck={() => { setReadiness(null); setReuse(null) }} onReuse={() => setReuse(readiness?.local_image_id ?? null)}
        onCheck={() => act(() => call<Job>(`repositories/${repo.id}/check`, session.csrf, {}))} />}
      {step === 3 && repo && <StepRetrieval repo={repo} check={indexCheck} ready={indexReady} busy={busy || working} csrf={session.csrf}
        run={fn => act(fn)} onCheck={() => act(() => call<Job>(`repositories/${repo.id}/index-check`, session.csrf, {}))} />}
      {step === 4 && repo && <div>
        <h2>Investigation</h2>
        <fieldset className="studio-choice"><legend>What to run</legend>
          {repo.capabilities.profile && <label><input type="radio" name="action" checked={action === 'profile'} onChange={() => setAction('profile')} /> Baseline profile <span className="muted">diagnostic hotspots, no verdict, no paid inference</span></label>}
          {repo.capabilities.live && <label><input type="radio" name="action" checked={action === 'live'} onChange={() => setAction('live')} /> Autonomous optimization <span className="muted">free preflight, then a reviewed single-use live run{repo.capabilities.index_check && !indexReady ? ' · needs the step 4 index check' : ''}</span></label>}
          {repo.capabilities.scripted && <label><input type="radio" name="action" checked={action === 'scripted'} onChange={() => setAction('scripted')} /> Scripted fixture run <span className="muted">real Docker, scripted model responses</span></label>}
        </fieldset>
        {action === 'live' && <div className="studio-form">
          <label>Provider <select aria-label="Provider" value={provider} onChange={e => { setProvider(e.target.value); if (e.target.value === 'superlinked' && !contractId) setContractId(DEFAULT_CONTRACT) }}>{catalog?.providers.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}</select></label>
          {provider === 'superlinked' && <label>Model contract <select aria-label="Model contract" value={contractId} onChange={e => setContractId(e.target.value)}><option value="">Choose a contract</option>{contracts.map(c => <option key={c.id} value={c.id}>{c.model}{c.reasoning ? ` (${c.reasoning})` : ''}</option>)}</select></label>}
          <label>Investigation policy <select aria-label="Investigation policy" value={policy} onChange={e => setPolicy(e.target.value)}>{catalog?.policies.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}</select></label>
          <label>LLM run ceiling (USD) <input aria-label="LLM run ceiling (USD)" type="number" min="0.01" max={catalog?.budgets.llm_run_usd.max ?? 10} step="0.01" value={limit} onChange={e => setLimit(e.target.value)} /></label>
          {credentialMissing && <p className="studio-warn" role="note">No {provider} credential is configured in .env.local. The preflight will refuse until one is set.</p>}
        </div>}
      </div>}
      {step === 5 && repo && <div>
        <h2>Review and start</h2>
        <dl className="studio-summary">
          <div><dt>Repository</dt><dd>{repo.repository} @ {short(repo.revision, 12)}</dd></div>
          <div><dt>Task</dt><dd>{repo.task}</dd></div>
          <div><dt>Image</dt><dd>{readiness?.image_reference} = <code>{short(readiness?.local_image_id)}</code></dd></div>
          <div><dt>Repository check</dt><dd>{repo.capabilities.repo_check ? (repoCheckPassed ? 'passed' : 'not passed') : 'not applicable (registered task; preflight validates images)'}</dd></div>
          <div><dt>Index</dt><dd>{repo.capabilities.index_check ? (indexReady ? `cached: ${resultOf(indexCheck)?.cache_hits} of ${resultOf(indexCheck)?.chunks} chunks` : 'not confirmed') : repo.capabilities.live ? 'checked by the preflight' : 'not used'}</dd></div>
          <div><dt>Run</dt><dd>{action === 'live' ? `Autonomous optimization · ${provider}${provider === 'superlinked' ? ` · ${contracts.find(c => c.id === contractId)?.model ?? contractId}` : ''} · ${policy} · $${limitValue.toFixed(2)} LLM ceiling` : action === 'profile' ? 'Baseline profile' : 'Scripted fixture'}</dd></div>
        </dl>
        {action === 'profile' && <button className="ws-btn primary" disabled={busy || working} onClick={() => act(() => call<Job>(`repositories/${repo.id}/profile`, session.csrf, {}))}>Start baseline profile</button>}
        {action === 'scripted' && <button className="ws-btn primary" disabled={busy || working} onClick={() => act(() => call<Job>('runs', session.csrf, { scripted_fixture: true }))}>Run scripted fixture</button>}
        {action === 'live' && <button className="ws-btn primary" disabled={busy || working} onClick={() => act(preflight)}>Run free preflight</button>}
        {manifest && <ManifestReview manifest={manifest} stale={manifestStale} busy={busy || working} confirmation={confirmation} setConfirmation={setConfirmation}
          onApprove={() => act(async () => { await call(`authorizations/${manifest.authorization_id}/approve`, session.csrf, { sha256: manifest.sha256, confirm: confirmation, repository: manifest.repository_id }); return call<Manifest>(`authorizations/${manifest.authorization_id}?repository=${encodeURIComponent(manifest.repository_id)}`) })}
          onStart={() => act(() => call<Job>('runs', session.csrf, { authorization_id: manifest.authorization_id, repository: manifest.repository_id }))} />}
      </div>}
    </section>

    <nav className="studio-nav" aria-label="Step navigation">
      <button className="ws-btn" disabled={step === 0} onClick={() => setStep(s => s - 1)}>Back</button>
      {step < STEPS.length - 1 && <button className="ws-btn primary" disabled={!canContinue} onClick={() => setStep(s => s + 1)}>Continue</button>}
      {blockers[step].length > 0 && <ul className="studio-blockers" aria-label="Before you continue">{blockers[step].map(b => <li key={b}>{b}</li>)}</ul>}
    </nav>

    {job && <JobPanel job={job} events={events} stages={stages} states={states} working={working} busy={busy}
      onCancel={() => act(() => call<Job>(`jobs/${job.id}/cancel`, session.csrf, {}))}
      onReport={(repo, run) => { setReport({ repo, run }); window.scrollTo({ top: 0, behavior: 'smooth' }) }} />}
  </div>
}

function StepRepository({ repos, selected, onSelect }: { repos: Repo[]; selected: string; onSelect: (id: string) => void }) {
  return <div>
    <h2>Choose a repository</h2>
    <div className="repo-grid" role="radiogroup" aria-label="Repository">
      {repos.map(r => {
        const caps = [r.capabilities.profile && 'profile', r.capabilities.live && 'autonomous optimization', r.capabilities.scripted && 'scripted run'].filter(Boolean)
        return <button key={r.id} type="button" role="radio" aria-checked={selected === r.id} className={`repo-card${selected === r.id ? ' selected' : ''}`} onClick={() => onSelect(r.id)}>
          <strong>{r.title}</strong>
          <span className="muted">{r.repository} @ {short(r.revision, 12)}</span>
          <span>{r.description}</span>
          <span className={caps.length ? 'repo-caps' : 'repo-caps none'}>{caps.length ? caps.join(' · ') : 'recorded evaluation only'}</span>
          {r.config_error && <span className="studio-warn">{r.config_error}</span>}
        </button>
      })}
      <button type="button" role="radio" aria-checked={selected === NEW} className={`repo-card add${selected === NEW ? ' selected' : ''}`} onClick={() => onSelect(NEW)}>
        <strong>+ Validate a draft configuration</strong><span>Check a new repository's perfpilot.toml and workload before you register it yourself. Studio does not register, save, build or run anything.</span>
      </button>
    </div>
  </div>
}

function FileTabs({ files }: { files: PrepFile[] }) {
  const [active, setActive] = useState(files[0]?.role ?? '')
  const file = files.find(f => f.role === active) ?? files[0]
  return <div className="file-tabs">
    <div role="tablist" aria-label="Preparation files">{files.map(f =>
      <button key={f.role} role="tab" type="button" aria-selected={f.role === file?.role} onClick={() => setActive(f.role)}>{f.title}</button>)}</div>
    {file && <div role="tabpanel" aria-label={file.title}>
      <p className="file-meta"><code>{file.source}</code>{file.sha256 && <span> · sha256 {file.sha256.slice(0, 12)}…</span>}</p>
      {file.note && <p className="muted">{file.note}</p>}
      {file.available && file.content !== null ? <Code text={file.content} language={file.language} label={`${file.title} contents`} /> : <p className="studio-warn">Not available. PerfPilot does not generate missing preparation files.</p>}
    </div>}
  </div>
}

function StepEnvironment({ repo, files }: { repo: Repo; files: PrepFile[] | null }) {
  return <div>
    <h2>Environment configuration</h2>
    <p className="muted">{repo.kind === 'custom' ? 'Operator files loaded from the registered configuration directory. Read-only.' : 'Registered task: the environment is defined in PerfPilot code and its prebuilt image.'}</p>
    {files ? <FileTabs files={files} /> : <p role="status">Loading preparation files…</p>}
  </div>
}

function StepDraft({ draft, setDraft, result, busy, onValidate }: { draft: Draft; setDraft: (d: Draft) => void; result: DraftResult | null; busy: boolean; onValidate: () => void }) {
  return <div>
    <h2>Draft configuration validation</h2>
    <p className="muted">Paste a draft configuration for a repository that is not registered yet. Studio validates it in a temporary directory with the same checks as <code>perfpilot repo check</code>'s config loader. It does not save, register, build or run anything, and it never builds a Dockerfile. A valid draft is <strong>not</strong> added to the repository list.</p>
    <div className="studio-form draft">
      <label>perfpilot.toml <textarea rows={12} value={draft.config} onChange={e => setDraft({ ...draft, config: e.target.value })} spellCheck={false} /></label>
      <label>Trusted workload (workload.py) <textarea rows={12} value={draft.workload} onChange={e => setDraft({ ...draft, workload: e.target.value })} spellCheck={false} /></label>
      <label>Dockerfile (optional, preview only) <textarea rows={8} value={draft.dockerfile} onChange={e => setDraft({ ...draft, dockerfile: e.target.value })} spellCheck={false} /></label>
      {draft.dockerfile && <div><p className="muted">Preview only. Build it yourself and pin the image ID in perfpilot.toml.</p><Code text={draft.dockerfile} language="dockerfile" label="Draft Dockerfile" /></div>}
    </div>
    <button className="ws-btn" disabled={busy || !draft.config || !draft.workload} onClick={onValidate}>Validate draft configuration</button>
    {result && <div className={result.valid ? 'studio-ok' : 'studio-warn'} role="status">
      <p><strong>{result.valid ? 'Draft configuration is valid. It is not registered.' : 'Draft configuration is not valid.'}</strong>{result.task && ` ${result.task} · ${result.repository} @ ${short(result.revision, 12)} · ${result.tests} test target(s) · local image ${result.local_image}`}</p>
      {result.problems.length > 0 && <ul>{result.problems.map(p => <li key={p}>{p}</li>)}</ul>}
      {result.next_steps && <><p>Next steps (operator, outside the browser):</p><ol>{result.next_steps.map(s => <li key={s}><code>{s}</code></li>)}</ol></>}
    </div>}
  </div>
}

function CheckResult({ job }: { job: Job }) {
  const r = resultOf(job)
  return <div className={job.state === 'succeeded' ? 'studio-ok' : job.state === 'running' || job.state === 'cancelling' ? 'studio-pending' : 'studio-warn'} role="status">
    <p><strong>{job.label}</strong>: {jobStatus(job).label}{jobStatus(job).exit ? ` (${jobStatus(job).exit})` : ''}</p>
    {r?.preparation && <p>Prepared images: {Object.entries(r.preparation).map(([k, v]) => `${k} ${v ? 'present' : 'missing'}`).join(' · ')}</p>}
    {r?.chunks !== undefined && <p>Index {short(r.index_id, 16)}: {r.cache_hits ?? '?'} of {r.chunks} embeddings cached, {r.cache_misses ?? '?'} missing</p>}
    {r?.problems && r.problems.length > 0 && <ul>{r.problems.map(p => <li key={p}>{p}</li>)}</ul>}
    {r?.error && job.state !== 'succeeded' && <p className="muted">{r.error}</p>}
  </div>
}

function StepDocker({ repo, readiness, reuse, busy, check, passed, onRecheck, onReuse, onCheck }: {
  repo: Repo; readiness: Readiness | null; reuse: string | null; busy: boolean; check?: Job; passed: boolean
  onRecheck: () => void; onReuse: () => void; onCheck: () => void
}) {
  if (!readiness) return <p role="status">Inspecting the local image (read-only, never pulls)…</p>
  return <div>
    <h2>Docker image</h2>
    <dl className="studio-summary">
      <div><dt>Repository</dt><dd>{readiness.repository} @ <code>{readiness.revision}</code></dd></div>
      <div><dt>Image reference</dt><dd><code>{readiness.image_reference}</code></dd></div>
      <div><dt>Local image ID</dt><dd><code>{readiness.local_image_id ?? 'not present'}</code></dd></div>
      <div><dt>Pinned ID</dt><dd><code>{readiness.pinned_image_id ?? '—'}</code> <span className="muted">({readiness.pinning})</span></dd></div>
      {readiness.image_created && <div><dt>Built</dt><dd>{readiness.image_created}</dd></div>}
    </dl>
    {readiness.problems.length > 0 && <div className="studio-warn" role="alert"><ul>{readiness.problems.map(p => <li key={p}>{p}</li>)}</ul></div>}
    {readiness.commands.length > 0 && <><p>{readiness.image_ready ? 'Equivalent CLI check:' : 'Prepare the image yourself, then check again:'}</p><Code text={readiness.commands.join('\n')} language="text" label="Preparation commands" /></>}
    <div className="studio-actions">
      <button className="ws-btn" onClick={onRecheck}>Check again</button>
      {readiness.image_ready && <button className="ws-btn" aria-pressed={reuse === readiness.local_image_id} onClick={onReuse}>{reuse === readiness.local_image_id ? 'Reusing prepared image ✓' : 'Reuse prepared image'}</button>}
      {repo.capabilities.repo_check && readiness.image_ready && <button className="ws-btn" disabled={busy} onClick={onCheck}>Run repository check</button>}
    </div>
    {repo.capabilities.repo_check && check && <CheckResult job={check} />}
    {repo.capabilities.repo_check && check?.state === 'succeeded' && !passed && <p className="studio-warn">The check ran against a different configuration; run it again.</p>}
    <p className="muted">This step only inspects images; it never builds or pulls them. Local repositories are built from step 1 with the reviewed <strong>Prepare Docker image</strong> action, which needs a typed approval.</p>
  </div>
}

function StepRetrieval({ repo, check, ready, busy, csrf, run, onCheck }: { repo: Repo; check?: Job; ready: boolean; busy: boolean; csrf: string; run: (fn: () => Promise<Job>) => void; onCheck: () => void }) {
  const pending = resultOf(check)?.approval_request?.authorization_id
  return <div>
    <h2>Retrieval index</h2>
    {repo.capabilities.index_check ? <>
      <p className="muted">Runs <code>perfpilot repo index --config</code> without approval: it exports the source snapshot, builds the AST index and counts cached Superlinked embeddings. It never transmits source. If embeddings are missing it writes a pending transmission request for CLI approval.</p>
      <button className="ws-btn" disabled={busy} onClick={onCheck}>Run free index readiness check</button>
      {check && <CheckResult job={check} />}
      {ready && <p className="studio-ok">All embeddings are cached. Live runs are cache-only and need no new indexing.</p>}
      {pending && <IndexAuthorization repoId={repo.id} authorizationId={pending} csrf={csrf} busy={busy} run={run} />}
      {!ready && <p className="muted">Baseline profiling does not use the index. Autonomous optimization requires a fully cached index.</p>}
    </> : repo.capabilities.live ? <p>Registered task: the free preflight checks the source index and cache coverage and shows the chunk count and expected new embeddings on the manifest.</p>
      : <p>Not used by this repository's workflow.</p>}
  </div>
}

function ManifestReview({ manifest, stale, busy, confirmation, setConfirmation, onApprove, onStart }: {
  manifest: Manifest; stale: boolean; busy: boolean; confirmation: string; setConfirmation: (v: string) => void; onApprove: () => void; onStart: () => void
}) {
  return <section className="studio-manifest" aria-label="Authorization review"><h2>Review authorization</h2>
    <p><strong>{manifest.task}</strong> · {manifest.repository} @ {short(manifest.revision, 12)} · {manifest.provider} · {manifest.model} ({manifest.reasoning}) · {manifest.investigation_policy}</p>
    <dl>
      <div><dt>Maximum new spend</dt><dd>${manifest.limits.maximum_new_spend_usd.toFixed(2)}</dd></div>
      <div><dt>LLM ceiling</dt><dd>${manifest.limits.llm_run_usd.toFixed(2)}</dd></div>
      <div><dt>Retrieval reservation</dt><dd>${manifest.limits.max_retrieval_reservation_usd.toFixed(2)}</dd></div>
      <div><dt>Model requests / searches</dt><dd>{manifest.limits.max_model_requests} / {manifest.limits.max_searches}</dd></div>
      <div><dt>Index</dt><dd>{short(manifest.retrieval?.index_id, 16)} · {manifest.retrieval?.chunks} chunks · {manifest.retrieval?.expected_new_embeddings} new embeddings</dd></div>
      <div><dt>Image</dt><dd><code>{short(manifest.identity?.original_image_id)}</code></dd></div>
      {manifest.identity?.config_sha256 && <div><dt>Config sha256</dt><dd><code>{short(manifest.identity.config_sha256, 16)}</code></dd></div>}
      <div><dt>Manifest SHA-256</dt><dd><code>{manifest.sha256}</code></dd></div>
    </dl>
    {stale && <div className="studio-warn" role="alert"><p>This manifest no longer matches the current selection. Run a new free preflight.</p>{manifest.stale.length > 0 && <ul>{manifest.stale.map(s => <li key={s}>{s}</li>)}</ul>}</div>}
    {!stale && manifest.status === 'pending_operator_approval' && !manifest.consumed && <><label>Type <code>{manifest.confirmation_phrase}</code> to approve <input value={confirmation} onChange={e => setConfirmation(e.target.value)} /></label><button className="ws-btn" disabled={busy || confirmation !== manifest.confirmation_phrase} onClick={onApprove}>Approve this manifest</button></>}
    {!stale && manifest.status === 'approved' && !manifest.consumed && <><p className="studio-warn">Starting this run makes paid model and retrieval requests within the limits above.</p><button className="ws-btn primary" disabled={busy} onClick={onStart}>Start approved live run</button></>}
    {manifest.consumed && <p className="muted">This authorization was already used.</p>}
  </section>
}

function JobPanel({ job, events, stages, states, working, busy, onCancel, onReport }: {
  job: Job; events: Event[]; stages: ReturnType<typeof stagesOf>; states: ReturnType<typeof stageStates>; working: boolean; busy: boolean; onCancel: () => void
  onReport: (repo: string, run: string) => void
}) {
  const result = resultOf(job)
  const runId = (result as { run_id?: string } | null)?.run_id
  const reportable = !working && job.kind === 'run' && job.mode === 'live' && !!job.repository && !!runId && /^[0-9a-f]{32}$/.test(runId)
  return <section className="studio-job" aria-label="Current job"><div className="studio-job-head"><div><h2>{job.label}</h2><p>Status: <strong>{jobStatus(job).label}</strong>{jobStatus(job).exit ? ` · ${jobStatus(job).exit}` : ''}{resultOf(job)?.approval_request ? ` · manifest ${resultOf(job)!.approval_request!.authorization_id}` : ''}{job.repository ? ` · ${job.repository}` : ''}</p></div>{working && <button className="ws-btn" disabled={busy || job.state === 'cancelling'} onClick={onCancel}>Cancel job</button>}{reportable && <button className="ws-btn primary" onClick={() => onReport(job.repository!, runId!)}>View optimization report</button>}</div>
    <div className="ws-grid"><Pipeline states={states} stages={stages} terminal={!working} /><Stream events={events} count={events.length} start={events.find(e => e.at)?.at} cap={Infinity} done={!working} />
      <aside className="ws-inspector"><h2>Host result</h2>
        {result?.hotspots && <table className="hotspots"><caption>Baseline hotspots (diagnostic)</caption><thead><tr><th>Function</th><th>Self s</th><th>Cumulative s</th></tr></thead><tbody>{result.hotspots.map((h, i) => <tr key={i}><td title={`${h.path}:${h.line}`}>{h.name}</td><td>{h.self_seconds?.toFixed(3)}</td><td>{h.cumulative_seconds?.toFixed(3)}</td></tr>)}</tbody></table>}
        {result ? <pre>{JSON.stringify({ ...result, hotspots: undefined }, null, 2)}</pre> : <p>{working ? 'Waiting for a host result. No verdict is assumed from model output.' : 'No host result was recorded for this job.'}</p>}
      </aside></div>
  </section>
}

type IndexAuth = {
  authorization_id: string; status: string; consumed: boolean; sha256: string; confirmation_phrase: string; revision: string
  source_scope: { roots: string[]; files: number; bytes: number }; chunks: number; cached_embeddings: number; missing_embeddings: number
  embedding_model: string; max_new_usd: number; max_new_tokens: number; max_new_requests: number; stale: string[]
}

function IndexAuthorization({ repoId, authorizationId, csrf, busy, run }: { repoId: string; authorizationId: string; csrf: string; busy: boolean; run: (fn: () => Promise<Job>) => void }) {
  const [auth, setAuth] = useState<IndexAuth | null>(null)
  const [typed, setTyped] = useState('')
  const [error, setError] = useState('')
  const path = `repositories/${repoId}/index-authorizations/${authorizationId}`
  useEffect(() => { call<IndexAuth>(path).then(setAuth).catch(e => setError(String(e))) }, [path])
  if (error) return <p className="studio-warn" role="alert">{error}</p>
  if (!auth) return <p role="status">Loading the index authorization…</p>
  return <section className="studio-manifest" aria-label="Index authorization review"><h2>Paid SIE indexing request</h2>
    <p>Missing embeddings need paid Superlinked indexing. Nothing is sent until you approve and start this single-use request.</p>
    <dl>
      <div><dt>Embeddings</dt><dd>{auth.cached_embeddings} cached · {auth.missing_embeddings} missing · {auth.chunks} chunks</dd></div>
      <div><dt>Source scope</dt><dd>{auth.source_scope.roots.join(', ')} · {auth.source_scope.files} files · {auth.source_scope.bytes.toLocaleString()} bytes</dd></div>
      <div><dt>Maximum new spend</dt><dd>${auth.max_new_usd.toFixed(6)} · {auth.max_new_tokens.toLocaleString()} tokens · {auth.max_new_requests} requests</dd></div>
      <div><dt>Embedding model</dt><dd>{auth.embedding_model}</dd></div>
      <div><dt>Manifest</dt><dd><code>{auth.authorization_id}</code> · sha256 <code>{auth.sha256.slice(0, 16)}…</code></dd></div>
    </dl>
    {auth.stale.length > 0 && <p className="studio-warn" role="alert">{auth.stale.join('; ')}. Run the readiness check again.</p>}
    {auth.stale.length === 0 && auth.status === 'pending_operator_approval' && !auth.consumed && <><label>Type <code>{auth.confirmation_phrase}</code> to approve paid indexing <input value={typed} onChange={e => setTyped(e.target.value)} /></label>
      <button className="ws-btn" disabled={busy || typed !== auth.confirmation_phrase} onClick={() => { call(`${path}/approve`, csrf, { sha256: auth.sha256, confirm: typed }).then(() => call<IndexAuth>(path)).then(setAuth).catch(e => setError(String(e))) }}>Approve indexing request</button></>}
    {auth.stale.length === 0 && auth.status === 'approved' && !auth.consumed && <><p className="studio-warn">Starting sends only the listed missing representations to Superlinked, within the maximum above.</p>
      <button className="ws-btn primary" disabled={busy} onClick={() => run(() => call<Job>(`repositories/${repoId}/index-run`, csrf, { authorization_id: auth.authorization_id }))}>Start paid indexing</button></>}
    {auth.consumed && <p className="muted">This indexing authorization was already used. Run the readiness check again.</p>}
  </section>
}
