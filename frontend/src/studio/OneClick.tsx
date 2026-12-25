import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { Event } from '../api'
import { Stream } from '../workspace/Replay'
import { Code, type Language } from './highlight'
import { call } from './http'
import { OptimizationReport } from './Report'

type Choice = { id: string; source: 'local' | 'builtin'; name: string; configured: boolean }
type Defaults = { indexing_usd: number; inference_usd: number; combined_usd: number; deadline_minutes: number }
type Files = { dockerfile: string; workload: string; config: string }
type Status = {
  id: string; source: string; editable: boolean; repository: string; revision: string | null
  git?: { clean: boolean; changes?: number; problems: string[] }; files: Files; files_origin?: string
  artifacts: { config: string; image: { reusable?: boolean; present?: boolean; image_id?: string; reason: string }; registered?: boolean; derived: Record<string, boolean> | null; index: string }
}
type Catalog = {
  providers: { id: string; label: string }[]
  contracts: { id: string; provider?: string; model: string; reasoning?: string }[]
  policies: { id: string; label: string }[]
  spend?: { llm_exposure_usd: number; sie_exposure_usd: number; combined_exposure_usd: number; combined_ceiling_usd: number }
}
type Plan = {
  parent_id: string; plan_sha256: string; confirmation_phrase: string; repository_id: string; source: string; task: string; repository: string; revision: string
  deadline_at: string; deadline_minutes: number; policy: string; budget: Defaults & Record<string, number>
  model: { provider: string; model?: string; reasoning?: string; contract_id?: string; contract_sha256?: string }
  files: Record<string, string>; scopes: { writable: string[]; protected: string[]; retrieval_roots: string[]; tests: string[] }
  derived: { purposes: string[] }; image: { reference: string; pinned_id: string | null }; build_network: string
  build: null | { plan_sha256: string; context_files: number; context_bytes: number; tag: string; base_images: { reference: string; present_locally: boolean }[]; network: string; isolation: string; limits: { timeout_seconds: number; memory_bytes: number }; reuse: { reusable: boolean; reason: string } }
}
type JobResult = { run_id?: string; repository_id?: string; error?: string; kind?: string; recovery?: string; stage?: string; status?: string }
type WorkloadDraft = {
  mode: 'deterministic_adapter' | 'ai_assisted'; adapter_id?: string | null; provider?: string | null; model?: string | null
  cost_usd: number; draft_sha256: string; trusted: false; overwrites_existing_workload: boolean; discovery_summary: string
  output: { workload_source: string; selected_apis: string[]; input_provenance: string; expected_behavior: string; rationale: string; coverage_gaps: string[] }
}
type WorkloadGenPlan = {
  plan_id: string; plan_sha256: string; confirmation_phrase: string; provider: string; model: string
  max_usd: number; max_requests: number; source_scope: string[]; focus_hint?: string | null; repair_problems?: string[]; context_sha256: string
}
type WorkloadValidation = {
  valid: boolean; repair_attempts: number; max_repair_attempts: number; problems: string[]
  smoke?: { setup_ok: boolean; workload_ok: boolean; baseline_tests_ok: boolean; median_seconds: number | null; cv: number | null; stable: boolean } | null
  calibration?: { initial_repetitions: number | null; calibrated_repetitions: number | null; applied: boolean; reason: string } | null
}
type Job = { id: string; kind: string; state: string; exit_code: number | null; repository?: string | null; result: (JobResult & { result?: JobResult }) | null; last_seq: number }
type Line = { type: string; event?: Event & { event?: string; stage?: string; status?: string; reason?: string; reserved?: Record<string, number>; ceilings?: Record<string, number> } }

export const ORCHESTRATION = [
  ['inputs', 'Verify approved inputs'], ['image', 'Docker image'], ['register', 'Register repository'], ['derived', 'Derived images'],
  ['environment', 'Validate environment'], ['index', 'Source index'], ['preflight', 'Investigation preflight'], ['optimization', 'Autonomous optimization'], ['report', 'Optimization report'],
] as const

const short = (v?: string | null, n = 12) => (v ? (v.length > n ? `${v.slice(0, n)}…` : v) : '—')
const money = (v?: number) => (typeof v === 'number' ? `$${v.toFixed(4)}` : '—')
const resultOf = (job: Job | null) => job?.result?.result ?? job?.result ?? null

function addAllowedBaselineFailures(toml: string, nodeIds: string[]): string {
  const unique = [...new Set(nodeIds.filter(Boolean))]
  if (unique.length === 0) return toml
  const existing = toml.match(/^allowed_baseline_failures\s*=\s*\[(.*?)\]\s*$/m)
  if (existing) {
    const current = [...existing[1].matchAll(/"([^"]*)"|'([^']*)'/g)].map(m => m[1] ?? m[2])
    const merged = [...new Set([...current, ...unique])]
    const line = `allowed_baseline_failures = [${merged.map(s => JSON.stringify(s)).join(', ')}]`
    return toml.replace(existing[0], line)
  }
  const line = `allowed_baseline_failures = [${unique.map(s => JSON.stringify(s)).join(', ')}]`
  if (/^\[correctness\]\s*$/m.test(toml)) {
    return toml.replace(/^\[correctness\]\s*$/m, match => `${match}\n${line}`)
  }
  return `${toml.trimEnd()}\n\n[correctness]\n${line}\n`
}

export function OneClick({ csrf, onAdvanced }: { csrf: string; onAdvanced: () => void }) {
  const [choices, setChoices] = useState<Choice[]>([])
  const [defaults, setDefaults] = useState<Defaults | null>(null)
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [rid, setRid] = useState('')
  const [status, setStatus] = useState<Status | null>(null)
  const [files, setFiles] = useState<Files | null>(null)
  const [provider, setProvider] = useState('superlinked')
  const [contractId, setContractId] = useState('deepseek-v4.1-flash-high')
  const [policy, setPolicy] = useState('m19')
  const [budget, setBudget] = useState({ indexing_usd: '0.50', inference_usd: '2.00', combined_usd: '2.50', deadline_minutes: '120' })
  const [plan, setPlan] = useState<Plan | null>(null)
  const [typed, setTyped] = useState('')
  const [draft, setDraft] = useState<WorkloadDraft | null>(null)
  const [genPlan, setGenPlan] = useState<WorkloadGenPlan | null>(null)
  const [genTyped, setGenTyped] = useState('')
  const [focusHint, setFocusHint] = useState('')
  const [validation, setValidation] = useState<{ record: WorkloadValidation; calibrated_workload?: string | null } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [job, setJob] = useState<Job | null>(null)
  const [lines, setLines] = useState<Map<number, Line>>(new Map())
  const [report, setReport] = useState<{ repo: string; run: string } | null>(null)
  const started = useRef<number>(0)
  const [now, setNow] = useState(Date.now())

  const refresh = useCallback(() => {
    call<{ items: Choice[]; defaults: Defaults }>('oneclick/repositories').then(d => {
      setChoices(d.items); setDefaults(d.defaults)
      setBudget(b => b.indexing_usd === '0.50' ? { indexing_usd: d.defaults.indexing_usd.toFixed(2), inference_usd: d.defaults.inference_usd.toFixed(2), combined_usd: d.defaults.combined_usd.toFixed(2), deadline_minutes: String(d.defaults.deadline_minutes) } : b)
    }).catch(e => setError(String(e)))
  }, [])
  useEffect(() => {
    refresh()
    call<Catalog>('catalog').then(setCatalog).catch(e => setError(String(e)))
    call<{ items: Job[] }>('jobs').then(d => { const running = d.items.find(j => j.kind === 'oneclick' && (j.state === 'running' || j.state === 'cancelling')); if (running) { started.current = Date.now(); setJob(running) } }).catch(() => {})
  }, [refresh])

  useEffect(() => {
    if (!rid) return
    setStatus(null); setFiles(null); setPlan(null); setDraft(null); setGenPlan(null); setGenTyped(''); setFocusHint(''); setValidation(null)
    call<Status>(`oneclick/${rid}`).then(s => { setStatus(s); setFiles(s.files) }).catch(e => setError(String(e)))
  }, [rid])

  // Live job stream: SSE with sequence ids, plus status polling until every line has arrived.
  const jobId = job?.id
  useEffect(() => {
    if (!jobId) return
    const source = new EventSource(`/api/v1/studio/jobs/${jobId}/events`)
    let lastSeen = 0
    source.onmessage = m => { try { const seq = Number(m.lastEventId); if (Number.isSafeInteger(seq)) { lastSeen = Math.max(lastSeen, seq); const line = JSON.parse(m.data) as Line; setLines(old => new Map(old).set(seq, line)) } } catch { /* ignore malformed */ } }
    const timer = window.setInterval(() => {
      setNow(Date.now())
      call<Job>(`jobs/${jobId}`).then(next => {
        setJob(next)
        if (next.state !== 'running' && next.state !== 'cancelling' && lastSeen >= next.last_seq) { window.clearInterval(timer); source.close() }
      }).catch(() => {})
    }, 1000)
    return () => { source.close(); window.clearInterval(timer) }
  }, [jobId])

  const ordered = useMemo(() => [...lines.entries()].sort((a, b) => a[0] - b[0]).map(([, l]) => l), [lines])
  const events = useMemo(() => ordered.filter(l => l.type === 'event' && l.event).map(l => l.event as Event & { event?: string; stage?: string; status?: string; reason?: string; reserved?: Record<string, number>; ceilings?: Record<string, number> }), [ordered])
  const stages = useMemo(() => {
    const state: Record<string, { status: string; reason?: string }> = {}
    for (const e of events) if (e.event === 'parent_stage' && e.stage) state[e.stage] = { status: e.status ?? '', reason: e.reason }
    return state
  }, [events])
  const spend = useMemo(() => [...events].reverse().find(e => e.event === 'parent_budget'), [events])
  const working = job?.state === 'running' || job?.state === 'cancelling'
  const result = resultOf(job)

  // Navigate to the report as soon as the orchestration finishes with a completed run.
  useEffect(() => {
    if (job && !working && job.kind === 'oneclick' && result?.run_id && /^[0-9a-f]{32}$/.test(result.run_id)) setReport({ repo: result.repository_id ?? job.repository ?? rid, run: result.run_id })
  }, [job, working, result?.run_id, result?.repository_id, rid])

  async function guard(fn: () => Promise<void>) { setError(''); setBusy(true); try { await fn() } catch (e) { setError(String(e)) } finally { setBusy(false) } }
  const review = () => guard(async () => {
    const body = { provider, contract_id: provider === 'superlinked' ? contractId : null, policy, indexing_usd: Number(budget.indexing_usd), inference_usd: Number(budget.inference_usd), combined_usd: Number(budget.combined_usd), deadline_minutes: Number(budget.deadline_minutes), ...(status?.editable && files ? files : {}) }
    setTyped(''); setPlan(await call<Plan>(`oneclick/${rid}/plan`, csrf, body))
  })
  const approve = () => guard(async () => {
    if (!plan) return
    const next = await call<Job>(`oneclick/parents/${plan.parent_id}/start`, csrf, { plan_sha256: plan.plan_sha256, confirm: typed })
    started.current = Date.now(); setLines(new Map()); setPlan(null); setJob(next)
  })
  const generateWorkload = () => guard(async () => {
    setDraft(null); setGenPlan(null); setGenTyped('')
    const trimmedHint = focusHint.trim()
    const body = {
      provider,
      contract_id: provider === 'superlinked' ? contractId : null,
      max_usd: 0.15,
      ...(trimmedHint ? { focus_hint: trimmedHint } : {}),
    }
    const res = await call<{ needs_approval: boolean; draft?: WorkloadDraft; plan?: WorkloadGenPlan }>(
      `local/${rid}/workload/generate`, csrf, body
    )
    if (res.needs_approval && res.plan) { setGenPlan(res.plan); return }
    if (res.draft) {
      setDraft(res.draft)
      if (files && files.workload.includes('PERFPILOT-TEMPLATE')) setFiles({ ...files, workload: res.draft.output.workload_source })
    }
  })
  const approveWorkloadGen = () => guard(async () => {
    if (!genPlan) return
    const res = await call<{ draft?: WorkloadDraft }>(`local/${rid}/workload/generate/approve`, csrf, { plan_id: genPlan.plan_id, plan_sha256: genPlan.plan_sha256, confirm: genTyped })
    setGenPlan(null); setGenTyped('')
    if (res.draft) {
      setDraft(res.draft)
      if (files && files.workload.includes('PERFPILOT-TEMPLATE')) setFiles({ ...files, workload: res.draft.output.workload_source })
    }
  })
  const validateWorkload = () => guard(async () => {
    if (!rid) return
    setValidation(null)
    if (status?.editable && files) {
      await call(`local/${rid}/config`, csrf, files)
    }
    const res = await call<{ validation: WorkloadValidation; calibrated_workload?: string | null }>(
      `local/${rid}/workload/validate`, csrf, {}
    )
    setValidation({ record: res.validation, calibrated_workload: res.calibrated_workload })
  })
  const repairWorkload = () => guard(async () => {
    if (!rid || !validation) return
    setDraft(null); setGenPlan(null); setGenTyped('')
    const trimmedHint = focusHint.trim()
    const body = {
      provider,
      contract_id: provider === 'superlinked' ? contractId : null,
      max_usd: 0.15,
      prefer_ai: true,
      repair_problems: validation.record.problems.slice(0, 8),
      ...(trimmedHint ? { focus_hint: trimmedHint } : {}),
    }
    const res = await call<{ needs_approval: boolean; draft?: WorkloadDraft; plan?: WorkloadGenPlan }>(
      `local/${rid}/workload/generate`, csrf, body
    )
    if (res.needs_approval && res.plan) setGenPlan(res.plan)
  })
  const cancel = () => guard(async () => { if (job) setJob(await call<Job>(`jobs/${job.id}/cancel`, csrf, {})) })

  if (report) return <div className="oneclick">
    <ModeBar onAdvanced={onAdvanced} screen="Optimization report" />
    <OptimizationReport repositoryId={report.repo} runId={report.run} onClose={() => { setReport(null); setJob(null); setLines(new Map()); refresh() }} />
  </div>

  const contracts = (catalog?.contracts ?? []).filter(c => !c.provider || c.provider === 'superlinked')
  const dirty = status?.git && !status.git.clean
  const blocked = !rid || !status || !files || busy || working || !!dirty || (status.editable && files.workload.includes('PERFPILOT-TEMPLATE')) || (provider === 'superlinked' && !contractId)
  const elapsed = started.current ? Math.max(0, Math.round((now - started.current) / 1000)) : 0
  return <div className="oneclick">
    <ModeBar onAdvanced={onAdvanced} screen="Environment preparation" />
    {error && <p className="studio-warn" role="alert">{error}</p>}
    {job ? <section className="studio-step" aria-label="Optimization progress">
      <div className="report-head"><div><h2>{working ? 'Optimizing automatically' : result?.run_id ? 'Opening the report…' : 'Optimization stopped'}</h2>
        <p className="muted">{job.repository} · elapsed {Math.floor(elapsed / 60)}m {elapsed % 60}s{spend?.reserved ? ` · reserved ${money(spend.reserved.combined_usd)} of ${money(spend.ceilings?.combined_usd)} (indexing ${money(spend.reserved.indexing_usd)}, inference ${money(spend.reserved.inference_usd)})` : ''}</p></div>
        {working && <button className="ws-btn" disabled={busy || job.state === 'cancelling'} onClick={cancel}>{job.state === 'cancelling' ? 'Cancelling… (cleaning up containers)' : 'Cancel'}</button>}</div>
      <ol className="orchestration" aria-label="Stages">{ORCHESTRATION.map(([key, label]) => { const s = stages[key]; return <li key={key} className={s?.status ?? 'pending'}><strong>{label}</strong><span>{s ? s.status.replaceAll('_', ' ') : 'pending'}{s?.reason ? ` · ${s.reason}` : ''}</span></li> })}</ol>
      {!working && !result?.run_id && <div className="studio-warn" role="alert"><p><strong>Blocked at {result?.stage ?? 'an early stage'}:</strong> {result?.error ?? `job ${job.state}`}</p>{result?.recovery && <p>{result.recovery}</p>}<button className="ws-btn" onClick={() => { setJob(null); setLines(new Map()); refresh(); if (rid) call<Status>(`oneclick/${rid}`).then(s => { setStatus(s); setFiles(s.files) }) }}>Back to environment preparation</button></div>}
      <div className="oneclick-stream"><Stream events={events} count={events.length} start={events.find(e => e.at)?.at} cap={Infinity} done={!working} /></div>
    </section> : <section className="studio-step" aria-label="Environment preparation">
      <div className="oneclick-row">
        <label>Repository <select aria-label="Repository" value={rid} onChange={e => setRid(e.target.value)}><option value="">Choose a repository</option>
          {choices.map(c => <option key={c.id} value={c.id}>{c.name}{c.source === 'builtin' ? ' (built-in example)' : ' (repositories/)'}</option>)}</select></label>
        <button className="ws-btn" onClick={refresh}>Refresh repositories</button>
      </div>
      {catalog?.spend && <p className="muted">Cumulative spend: ${catalog.spend.combined_exposure_usd.toFixed(2)} / ${catalog.spend.combined_ceiling_usd.toFixed(2)} (${Math.max(0, catalog.spend.combined_ceiling_usd - catalog.spend.combined_exposure_usd).toFixed(2)} remaining)</p>}
      {choices.length === 0 && <p className="muted">Clone a Python project into <code>repositories/</code>, then refresh.</p>}
      {status && <>
        <dl className="studio-summary">
          <div><dt>Repository</dt><dd>{status.repository} @ <code>{short(status.revision)}</code>{status.git ? (status.git.clean ? ' · clean' : ` · ${status.git.changes} uncommitted change(s): commit or stash them first`) : ''}</dd></div>
          <div><dt>Configuration</dt><dd>{status.artifacts.config}</dd></div>
          <div><dt>Docker image</dt><dd>{status.artifacts.image.reusable || status.artifacts.image.present ? <>reuse <code>{short(status.artifacts.image.image_id, 19)}</code> ({status.artifacts.image.reason})</> : `will be built: ${status.artifacts.image.reason}`}</dd></div>
          <div><dt>Derived images</dt><dd>{status.artifacts.derived ? Object.entries(status.artifacts.derived).map(([k, v]) => `${k} ${v ? 'present' : 'to prepare'}`).join(' · ') : 'prepared automatically after the image'}</dd></div>
          <div><dt>Source index</dt><dd>{status.artifacts.index}</dd></div>
        </dl>
        {status.editable && files && <div className="studio-actions">
          <input
            aria-label="Optional workload focus hint"
            placeholder="Optional focus (e.g. benchmark parse_doc on large input)"
            maxLength={200}
            value={focusHint}
            onChange={e => setFocusHint(e.target.value)}
            disabled={busy || working || !rid}
          />
          <button type="button" className="ws-btn" disabled={busy || working || !rid} onClick={generateWorkload}>Generate workload</button>
          <button type="button" className="ws-btn" disabled={busy || working || !rid || (!status.artifacts.image.present && !status.artifacts.image.reusable) || files.workload.includes('PERFPILOT-TEMPLATE')} onClick={validateWorkload}>Validate workload ($0)</button>
        </div>}
        {validation && (() => {
          const unapprovedFailures = validation.record.problems
            .filter(p => p.startsWith('Unapproved baseline failure: '))
            .map(p => p.slice('Unapproved baseline failure: '.length).trim())
            .filter(Boolean)
          const hasXpass = validation.record.problems.some(p => p.startsWith('Baseline xpass:'))
          return <div className="studio-warn" role="status" aria-label="Workload validation result">
            <p><strong>{validation.record.valid ? 'Workload valid' : 'Workload validation failed'}</strong>
              {validation.record.smoke?.median_seconds != null ? ` · median ${validation.record.smoke.median_seconds.toFixed(3)} s` : ''}
              {validation.record.smoke?.cv != null ? ` · CV ${(validation.record.smoke.cv * 100).toFixed(2)}%` : ''}
              {validation.record.smoke ? ` · tests ${validation.record.smoke.baseline_tests_ok ? 'passed' : 'failed'}` : ''}
            </p>
            {validation.record.calibration && <p className="muted">Calibration: {validation.record.calibration.reason}</p>}
            {validation.record.problems.length > 0 && <ul className="muted">{validation.record.problems.map((p, i) => <li key={i}>{p}</li>)}</ul>}
            {hasXpass && <p className="muted">Tip: narrow <code>[correctness] selections</code> in <code>perfpilot.toml</code> to exclude files with upstream xpass tests.</p>}
            <div className="studio-actions">
              {validation.calibrated_workload && files && validation.calibrated_workload !== files.workload && <button type="button" className="ws-btn" onClick={() => setFiles({ ...files, workload: validation.calibrated_workload as string })}>Apply calibrated REPETITIONS</button>}
              {unapprovedFailures.length > 0 && files && <button type="button" className="ws-btn" onClick={() => setFiles({ ...files, config: addAllowedBaselineFailures(files.config, unapprovedFailures) })}>Allow baseline failure(s) in perfpilot.toml</button>}
              {!validation.record.valid && validation.record.repair_attempts < validation.record.max_repair_attempts && <button type="button" className="ws-btn" disabled={busy || working} onClick={repairWorkload}>Repair workload with AI</button>}
            </div>
          </div>
        })()}
        {draft && <div className="studio-warn" role="status" aria-label="Generated workload draft">
          <p><strong>Untrusted draft — review before running</strong> · {draft.mode === 'deterministic_adapter' ? `deterministic adapter (${draft.adapter_id})` : `AI (${draft.provider}/${draft.model})`}{draft.cost_usd > 0 ? ` · $${draft.cost_usd.toFixed(4)}` : ' · $0.0000'}</p>
          <p>{draft.output.rationale}</p>
          <p className="muted">APIs: {draft.output.selected_apis.join(', ') || '—'} · Source: {draft.output.input_provenance}</p>
          {draft.output.coverage_gaps.length > 0 && <p className="muted">Coverage gaps: {draft.output.coverage_gaps.join(' ')}</p>}
          {files && !files.workload.includes('PERFPILOT-TEMPLATE') && files.workload !== draft.output.workload_source && <button type="button" className="ws-btn" onClick={() => setFiles({ ...files, workload: draft.output.workload_source })}>Replace existing workload with draft</button>}
        </div>}
        {genPlan && <div className="studio-warn" role="region" aria-label="AI workload generation approval">
          <p><strong>Approval required for bounded AI workload generation:</strong> {genPlan.provider} · {genPlan.model} · max ${genPlan.max_usd.toFixed(2)} ({genPlan.max_requests} request)</p>
          {genPlan.focus_hint && <p className="muted">Focus hint: {genPlan.focus_hint}</p>}
          <p className="muted">Source scope: {genPlan.source_scope.join(', ') || 'none'} · context {short(genPlan.context_sha256, 12)}</p>
          <label>Type <code>{genPlan.confirmation_phrase}</code> to approve <input aria-label="Workload generation confirmation phrase" value={genTyped} onChange={e => setGenTyped(e.target.value)} /></label>
          <div className="studio-actions">
            <button type="button" className="ws-btn primary" disabled={busy || genTyped !== genPlan.confirmation_phrase} onClick={approveWorkloadGen}>Approve AI generation</button>
            <button type="button" className="ws-btn" onClick={() => { setGenPlan(null); setGenTyped('') }}>Cancel</button>
          </div>
        </div>}
        {files && <FileEditors files={files} editable={status.editable} onChange={setFiles} />}
        <div className="studio-form">
          <label>Provider <select aria-label="Provider" value={provider} onChange={e => setProvider(e.target.value)}>{catalog?.providers.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}</select></label>
          {provider === 'superlinked' && <label>Model <select aria-label="Model contract" value={contractId} onChange={e => setContractId(e.target.value)}><option value="">Choose a contract</option>{contracts.map(c => <option key={c.id} value={c.id}>{c.model}{c.reasoning ? ` (${c.reasoning})` : ''}</option>)}</select></label>}
          <label>Investigation policy <select aria-label="Investigation policy" value={policy} onChange={e => setPolicy(e.target.value)}>{catalog?.policies.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}</select></label>
          <label>Indexing ceiling (USD) <input aria-label="Indexing ceiling (USD)" type="number" min="0.01" step="0.01" value={budget.indexing_usd} onChange={e => setBudget({ ...budget, indexing_usd: e.target.value })} /></label>
          <label>Inference ceiling (USD) <input aria-label="Inference ceiling (USD)" type="number" min="0.27" step="0.01" value={budget.inference_usd} onChange={e => setBudget({ ...budget, inference_usd: e.target.value })} /></label>
          <label>Combined ceiling (USD) <input aria-label="Combined ceiling (USD)" type="number" min="0.27" step="0.01" value={budget.combined_usd} onChange={e => setBudget({ ...budget, combined_usd: e.target.value })} /></label>
          <label>Deadline (minutes) <input aria-label="Deadline (minutes)" type="number" min="10" max="480" step="5" value={budget.deadline_minutes} onChange={e => setBudget({ ...budget, deadline_minutes: e.target.value })} /></label>
        </div>
        {defaults && <p className="muted">Defaults: ${defaults.indexing_usd.toFixed(2)} indexing, ${defaults.inference_usd.toFixed(2)} inference, ${defaults.combined_usd.toFixed(2)} combined, {defaults.deadline_minutes} minutes.</p>}
        <button className="ws-btn primary" disabled={blocked} onClick={review}>Review and start optimization</button>
        {status.editable && files?.workload.includes('PERFPILOT-TEMPLATE') && <p className="studio-warn">Write a real <code>workload()</code> before starting.</p>}
      </>}
    </section>}
    {plan && <PlanModal plan={plan} typed={typed} setTyped={setTyped} busy={busy} onApprove={approve} onClose={() => setPlan(null)} />}
  </div>
}

function ModeBar({ onAdvanced, screen }: { onAdvanced: () => void; screen: string }) {
  return <div className="oneclick-bar"><h1>{screen}</h1><button className="ws-btn" onClick={onAdvanced}>Advanced mode</button></div>
}

function FileEditors({ files, editable, onChange }: { files: Files; editable: boolean; onChange: (f: Files) => void }) {
  const [tab, setTab] = useState<keyof Files>('workload')
  const lang: Record<keyof Files, Language> = { dockerfile: 'dockerfile', workload: 'python', config: 'toml' }
  const titles: Record<keyof Files, string> = { dockerfile: 'Dockerfile', workload: 'workload.py', config: 'perfpilot.toml' }
  return <div className="file-tabs">
    <div role="tablist" aria-label="Preparation files">{(Object.keys(titles) as (keyof Files)[]).map(k => <button key={k} role="tab" type="button" aria-selected={tab === k} onClick={() => setTab(k)}>{titles[k]}</button>)}</div>
    <div role="tabpanel" aria-label={titles[tab]}>
      {editable ? <textarea className="oneclick-editor" aria-label={`${titles[tab]} editor`} spellCheck={false} rows={18} value={files[tab]} onChange={e => onChange({ ...files, [tab]: e.target.value })} />
        : <><p className="muted">Built-in configuration (read-only).</p><Code text={files[tab] || ''} language={lang[tab]} label={`${titles[tab]} contents`} /></>}
    </div>
  </div>
}

function PlanModal({ plan, typed, setTyped, busy, onApprove, onClose }: { plan: Plan; typed: string; setTyped: (v: string) => void; busy: boolean; onApprove: () => void; onClose: () => void }) {
  const b = plan.build
  return <div className="modal-backdrop" role="presentation"><div className="modal" role="dialog" aria-modal="true" aria-labelledby="plan-title">
    <h2 id="plan-title">Review optimization plan</h2>
    <p className="muted">One approval covers the steps below. A step that does not match this plan stops the run; it is never approved silently.</p>
    <dl className="studio-summary">
      <div><dt>Repository</dt><dd>{plan.repository} @ <code>{plan.revision}</code></dd></div>
      <div><dt>Task</dt><dd>{plan.task}</dd></div>
      <div><dt>File digests</dt><dd>{Object.entries(plan.files).map(([k, v]) => `${k.replace('_sha256', '')} ${short(v, 12)}`).join(' · ')}</dd></div>
      <div><dt>Docker image</dt><dd>{b ? (b.reuse.reusable ? `reuse ${short(plan.image.pinned_id, 19)} (${b.reuse.reason})` : `build ${b.tag}: ${b.context_files} files, ${b.context_bytes.toLocaleString()} bytes, context plan ${short(b.plan_sha256, 12)}`) : `operator image ${short(plan.image.pinned_id, 19)} (pinned)`}</dd></div>
      {b && <div><dt>Build</dt><dd>{b.base_images.map(x => `${x.reference} (${x.present_locally ? 'present' : 'pulled by Docker'})`).join(', ')} · {b.network} · {b.limits.timeout_seconds} s, {(b.limits.memory_bytes / 1024 ** 3).toFixed(0)} GiB per step · {b.isolation}</dd></div>}
      <div><dt>Derived images</dt><dd>{plan.derived.purposes.join(', ')} (network disabled)</dd></div>
      <div><dt>Editable source</dt><dd>{plan.scopes.writable.join(', ')}</dd></div>
      <div><dt>Retrieval scope</dt><dd>{plan.scopes.retrieval_roots.join(', ')}</dd></div>
      <div><dt>Protected</dt><dd>{plan.scopes.protected.join(', ')}</dd></div>
      <div><dt>Correctness tests</dt><dd>{plan.scopes.tests.join(' | ')}</dd></div>
      <div><dt>Model and policy</dt><dd>{plan.model.provider}{plan.model.model ? ` · ${plan.model.model} (${plan.model.reasoning})` : ''} · {plan.policy}</dd></div>
      <div><dt>Ceilings</dt><dd>indexing ${plan.budget.indexing_usd.toFixed(2)} · inference ${plan.budget.inference_usd.toFixed(2)} · combined <strong>${plan.budget.combined_usd.toFixed(2)}</strong></dd></div>
      <div><dt>Deadline</dt><dd>{plan.deadline_minutes} minutes (until {new Date(plan.deadline_at).toLocaleString()})</dd></div>
      <div><dt>Plan SHA-256</dt><dd><code>{plan.plan_sha256}</code></dd></div>
    </dl>
    <p>Runs automatically: build or reuse the image, prepare derived images, check the environment and source index, index missing embeddings within the indexing ceiling, run the free preflight, then one autonomous investigation with verification and independent confirmation. The report opens when it finishes. Your repository is never modified.</p>
    <label>Type <code>{plan.confirmation_phrase}</code> to approve <input aria-label="Confirmation phrase" value={typed} onChange={e => setTyped(e.target.value)} /></label>
    <div className="studio-actions">
      <button className="ws-btn primary" disabled={busy || typed !== plan.confirmation_phrase} onClick={onApprove}>Approve and start</button>
      <button className="ws-btn" onClick={onClose}>Cancel</button>
    </div>
  </div></div>
}
