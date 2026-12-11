import { useEffect, useMemo, useState } from 'react'
import { useOperatingMode, type Event } from '../api'
import { Pipeline, Stream } from '../workspace/Replay'
import { stageStates, stagesOf } from '../workspace/replay'

type Session = { csrf: string }
type Catalog = {
  tasks: { id: string; mode: string; label: string }[]
  providers: { id: string; label: string }[]
  contracts: { id: string; model: string }[]
  policies: { id: string; label: string }[]
  budgets: { llm_run_usd: { default: number; max: number } }
}
type Result = { approval_request?: { authorization_id: string }; final_verdict?: string; final_speedup?: number; error?: string; message?: string }
type Job = { id: string; kind: string; label: string; state: string; mode: string; task: string; exit_code: number | null; result: { result?: Result; approval_request?: { authorization_id: string } } | null; last_seq: number }
type Manifest = { authorization_id: string; status: string; consumed: boolean; sha256: string; confirmation_phrase: string; task: string; provider: string; model: string; reasoning: string; investigation_policy: string; limits: { maximum_new_spend_usd: number; llm_run_usd: number; max_retrieval_reservation_usd: number; max_model_requests: number; max_searches: number } }
type Line = { schema: string; type: string; event?: Event; message?: string; result?: Result; exit_code?: number }

async function call<T>(path: string, csrf?: string, body?: object): Promise<T> {
  const response = await fetch(`/api/v1/studio/${path}`, {
    method: body ? 'POST' : 'GET', credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json', 'X-PerfPilot-CSRF': csrf ?? '' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!response.ok) {
    const detail = await response.json().catch(() => ({})) as { detail?: string | { message?: string } }
    throw new Error(typeof detail.detail === 'string' ? detail.detail : detail.detail?.message ?? `Request failed (${response.status})`)
  }
  return response.json() as Promise<T>
}

function tokenFromHash(): string | null {
  const hash = new URLSearchParams(window.location.hash.slice(1))
  return hash.get('token')
}

export function StudioPage() {
  const mode = useOperatingMode()
  if (mode.isLoading) return <div className="studio"><p role="status">Checking the operating mode…</p></div>
  if (mode.data !== 'local_operator') return <div className="studio"><h1>PerfPilot Studio</h1><p role="status">Studio is a local operator feature and is not part of this public, read-only deployment. Start it with <code>perfpilot studio</code> on your own machine. Recorded investigations can be replayed from the Investigations page.</p></div>
  return <LocalStudio />
}

function LocalStudio() {
  const [session, setSession] = useState<Session | null>(null)
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [job, setJob] = useState<Job | null>(null)
  const [lines, setLines] = useState<Map<number, Line>>(new Map())
  const [manifest, setManifest] = useState<Manifest | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [provider, setProvider] = useState('gemini')
  const [policy, setPolicy] = useState('m18')
  const [contractId, setContractId] = useState('')
  const [limit, setLimit] = useState('2')
  const [confirmation, setConfirmation] = useState('')
  const authorizationId = job?.result?.approval_request?.authorization_id ?? job?.result?.result?.approval_request?.authorization_id
  const jobKind = job?.kind
  const jobId = job?.id

  useEffect(() => {
    let active = true
    const token = tokenFromHash()
    if (token) window.history.replaceState(null, '', window.location.pathname + window.location.search)
    const enter = token
      ? call<Session>('session', undefined, { token })
      : call<Session>('session')
    enter.then(s => { if (active) { setSession(s); window.dispatchEvent(new Event('perfpilot-studio-session')) } }).catch(e => { if (active) setError(String(e)) })
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (!session) return
    call<Catalog>('catalog').then(setCatalog).catch(e => setError(String(e)))
    call<{ items: Job[] }>('jobs').then(data => {
      const recent = data.items.find(j => j.state === 'running' || j.state === 'cancelling') ?? data.items[0]
      if (recent) setJob(recent)
    }).catch(e => setError(String(e)))
  }, [session])

  useEffect(() => {
    if (!jobId || !session) return
    const source = new EventSource(`/api/v1/studio/jobs/${jobId}/events`)
    let lastSeen = 0
    source.onmessage = message => {
      try {
        const line = JSON.parse(message.data) as Line
        const seq = Number(message.lastEventId)
        if (Number.isSafeInteger(seq)) {
          lastSeen = Math.max(lastSeen, seq)
          setLines(old => new Map(old).set(seq, line))
        }
      } catch { setError('A live event could not be read') }
    }
    const timer = window.setInterval(() => {
      call<Job>(`jobs/${jobId}`).then(next => {
        setJob(next)
        if (next.state !== 'running' && next.state !== 'cancelling' && lastSeen >= next.last_seq) {
          window.clearInterval(timer)
          source.close()
        }
      }).catch(e => setError(String(e)))
    }, 1500)
    return () => { source.close(); window.clearInterval(timer) }
  }, [jobId, session])

  useEffect(() => {
    if (jobKind !== 'preflight' || !authorizationId || manifest?.authorization_id === authorizationId) return
    call<Manifest>(`authorizations/${authorizationId}`).then(setManifest).catch(e => setError(String(e)))
  }, [jobKind, authorizationId, manifest?.authorization_id])

  const ordered = useMemo(() => [...lines.entries()].sort((a, b) => a[0] - b[0]).map(([, line]) => line), [lines])
  const events = useMemo(() => ordered.filter((line): line is Line & { event: Event } => line.type === 'event' && !!line.event).map(line => line.event), [ordered])
  const stages = useMemo(() => stagesOf(events), [events])
  const states = useMemo(() => stageStates(events, stages, events.length), [events, stages])
  const result = job?.result?.result ?? job?.result
  const working = job?.state === 'running' || job?.state === 'cancelling'

  async function action(fn: () => Promise<Job | Manifest>) {
    setError(''); setBusy(true)
    try {
      const value = await fn()
      if ('id' in value) {
        if (value.id !== job?.id) {
          setLines(new Map())
          if (value.kind === 'preflight') setManifest(null)
        }
        setJob(value)
      }
      else setManifest(value)
    } catch (e) { setError(String(e)) }
    finally { setBusy(false) }
  }

  if (!session) return <div className="studio"><h1>PerfPilot Studio</h1><p role="status">{error || 'Opening local operator session…'}</p><p>Launch Studio with <code>perfpilot studio</code> and open the printed URL in this browser.</p></div>
  return <div className="studio">
    <div className="ws-banner"><span className="ws-live-dot" aria-hidden /><strong>LOCAL STUDIO</strong><span>Operator controlled execution on this machine. Live runs use a reviewed, single-use authorization.</span></div>
    <header className="ws-head"><div><h1>New investigation</h1><p className="muted">Choose the scripted fixture or prepare an approved live benchmark run.</p></div></header>
    {error && <p className="state" role="alert">{error}</p>}
    <div className="studio-form">
      <section><h2>Scripted fixture</h2><p>Runs real Docker measurements with scripted model responses. No paid inference.</p><button className="ws-btn primary" disabled={busy || working} onClick={() => action(() => call<Job>('runs', session.csrf, { scripted_fixture: true }))}>Run scripted fixture</button></section>
      <section><h2>Live autonomous run</h2><p>A free preflight writes a manifest for review. The live run starts only after approval.</p>
        <label>Provider <select value={provider} onChange={e => setProvider(e.target.value)}>{catalog?.providers.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}</select></label>
        {provider === 'superlinked' && <label>Model contract <select value={contractId} onChange={e => setContractId(e.target.value)}><option value="">Choose a contract</option>{catalog?.contracts.map(c => <option key={c.id} value={c.id}>{c.model}</option>)}</select></label>}
        <label>Investigation policy <select value={policy} onChange={e => setPolicy(e.target.value)}>{catalog?.policies.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}</select></label>
        <label>LLM run ceiling (USD) <input type="number" min="0.01" max={catalog?.budgets.llm_run_usd.max ?? 10} step="0.01" value={limit} onChange={e => setLimit(e.target.value)} /></label>
        <button className="ws-btn" disabled={busy || working || (provider === 'superlinked' && !contractId)} onClick={() => action(() => call<Job>('preflight', session.csrf, { task: 'sympy__sympy-26063', provider, policy, contract_id: provider === 'superlinked' ? contractId : null, llm_run_usd: Number(limit) }))}>Run free preflight</button>
      </section>
    </div>
    {manifest && <section className="studio-manifest" aria-label="Authorization review"><h2>Review authorization</h2><p><strong>{manifest.task}</strong> · {manifest.provider} · {manifest.model} · {manifest.investigation_policy}</p><dl><div><dt>Maximum new spend</dt><dd>${manifest.limits.maximum_new_spend_usd.toFixed(2)}</dd></div><div><dt>LLM ceiling</dt><dd>${manifest.limits.llm_run_usd.toFixed(2)}</dd></div><div><dt>Retrieval reservation</dt><dd>${manifest.limits.max_retrieval_reservation_usd.toFixed(2)}</dd></div><div><dt>Model requests / searches</dt><dd>{manifest.limits.max_model_requests} / {manifest.limits.max_searches}</dd></div><div><dt>Manifest SHA-256</dt><dd><code>{manifest.sha256}</code></dd></div></dl>
      {manifest.status === 'pending_operator_approval' && !manifest.consumed && <><label>Type <code>{manifest.confirmation_phrase}</code> to approve <input value={confirmation} onChange={e => setConfirmation(e.target.value)} /></label><button className="ws-btn" disabled={busy || confirmation !== manifest.confirmation_phrase} onClick={() => action(async () => { await call(`authorizations/${manifest.authorization_id}/approve`, session.csrf, { sha256: manifest.sha256, confirm: confirmation }); return call<Manifest>(`authorizations/${manifest.authorization_id}`) })}>Approve this manifest</button></>}
      {manifest.status === 'approved' && !manifest.consumed && <button className="ws-btn primary" disabled={busy || working} onClick={() => action(() => call<Job>('runs', session.csrf, { authorization_id: manifest.authorization_id }))}>Start approved live run</button>}
    </section>}
    {job && <section className="studio-job" aria-label="Current job"><div className="studio-job-head"><div><h2>{job.label}</h2><p>Status: <strong>{job.state}</strong>{job.exit_code !== null ? ` · exit ${job.exit_code}` : ''}</p></div>{working && <button className="ws-btn" disabled={busy || job.state === 'cancelling'} onClick={() => action(() => call<Job>(`jobs/${job.id}/cancel`, session.csrf, {}))}>Cancel job</button>}</div>
      <div className="ws-grid"><Pipeline states={states} stages={stages} terminal={!working} /><Stream events={events} count={events.length} start={events.find(e => e.at)?.at} cap={Infinity} /><aside className="ws-inspector"><h2>Live result</h2>{result ? <pre>{JSON.stringify(result, null, 2)}</pre> : <p>Waiting for a host result. No verdict is assumed from model output.</p>}</aside></div>
    </section>}
  </div>
}
