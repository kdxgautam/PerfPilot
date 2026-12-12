import { useCallback, useEffect, useState } from 'react'
import { Code } from './highlight'
import { call } from './http'

type Git = { available: boolean; problems: string[]; revision: string | null; branch?: string; clean: boolean; changes?: number; change_sample?: string[]; remote?: string | null }
type Inspection = {
  files_scanned: number; truncated: boolean; python_files: number; packages: string[]; top_level_modules: string[]; layout: string
  manifests: string[]; project_name: string | null; requires_python: string | null; dependencies: string[]; test_extras: string[]
  test_dirs: string[]; test_files: number; pytest_config: string[]; benchmarks: string[]; dockerfiles: string[]; compatible: boolean
}
type Status = { configured: boolean; image_built: boolean; image_pinned?: boolean; workload_edited: boolean; config_valid: boolean; config_error: string | null; registered: boolean; revision_drift: string | null; identity: { image_id: string | null; revision: string } | null }
export type LocalRepo = { id: string; name: string; path: string; git: Git; inspection: Inspection; status: Status }
type Files = { dockerfile: string; workload: string; config: string }
type Analysis = { proposal: Files & { python_version: string }; previews: Record<string, string | null>; ai_assistance: string }
type Validation = { valid: boolean; problems: string[]; notes: string[]; tests?: number | null }
type Plan = {
  plan_sha256: string; tag: string; source: string; revision: string; context_files: number; context_bytes: number; dockerfile: string
  base_images: { reference: string; present_locally: boolean }[]; network: string; isolation: string
  limits: { timeout_seconds: number; memory_bytes: number; log_tail_bytes: number }; confirmation_phrase: string
}
type Derived = { requests: { purpose: string; prepared_key: string; original_image_id: string }[]; requests_sha256: string; confirmation_phrase: string; note: string }
type JobLike = { id: string; kind: string; state: string; repository?: string | null }

const short = (v?: string | null, n = 12) => (v ? (v.length > n ? `${v.slice(0, n)}…` : v) : '—')
const list = (items: string[], empty = 'none found') => (items.length ? items.join(', ') : empty)

export function LocalRepositories({ csrf, busy, job, run, onRegistered, onUse }: {
  csrf: string; busy: boolean; job: JobLike | null
  run: (fn: () => Promise<JobLike>) => void; onRegistered: () => void; onUse: (id: string) => void
}) {
  const [items, setItems] = useState<LocalRepo[] | null>(null)
  const [error, setError] = useState('')
  const [openId, setOpenId] = useState('')
  const refresh = useCallback(() => {
    setError('')
    call<{ items: LocalRepo[] }>('local').then(d => { setItems(d.items); onRegistered() }).catch(e => setError(String(e)))
  }, [onRegistered])
  useEffect(() => { refresh() }, [refresh])
  // A finished build or preparation changes readiness; reload once it ends.
  const ended = job && job.state !== 'running' && job.state !== 'cancelling' && (job.kind === 'image_build' || job.kind === 'derived_prepare')
  useEffect(() => { if (ended) refresh() }, [ended, job?.id, refresh])
  const open = items?.find(i => i.id === openId) ?? null
  return <section className="local-repos" aria-label="Local repositories">
    <div className="local-head"><div><h2>Local repositories</h2><p className="muted">Clone or copy a Python repository into <code>repositories/</code>, then refresh. Discovery reads files and Git metadata only; it never runs repository code or changes your files.</p></div>
      <button className="ws-btn" onClick={refresh}>Refresh repositories</button></div>
    {error && <p className="studio-warn" role="alert">{error}</p>}
    {items === null ? <p role="status">Scanning repositories/…</p> : items.length === 0 ? <p className="muted">No repositories found. Example: <code>git clone https://github.com/&lt;owner&gt;/&lt;project&gt;.git repositories/&lt;project&gt;</code></p>
      : <table className="local-table"><thead><tr><th>Repository</th><th>Revision</th><th>Structure</th><th>Status</th><th /></tr></thead><tbody>
        {items.map(item => <tr key={item.id}>
          <td><strong>{item.name}</strong><br /><span className="muted">{item.git.remote ?? item.path}</span></td>
          <td>{item.git.available ? <><code>{short(item.git.revision)}</code><br /><span className={item.git.clean ? 'ok-text' : 'warn-text'}>{item.git.clean ? 'clean' : `${item.git.changes} change(s)`}</span></> : <span className="warn-text">{item.git.problems[0]}</span>}</td>
          <td>{list(item.inspection.packages, list(item.inspection.top_level_modules, 'no package'))}<br /><span className="muted">{item.inspection.test_files} test files · {item.inspection.benchmarks.length} benchmark files · {item.inspection.dockerfiles.length} Dockerfiles</span></td>
          <td><StatusChips status={item.status} /></td>
          <td><button className="ws-btn" onClick={() => setOpenId(item.id === openId ? '' : item.id)} aria-expanded={item.id === openId}>{item.id === openId ? 'Close' : 'Prepare'}</button></td>
        </tr>)}</tbody></table>}
    {open && <Onboard key={open.id} repo={open} csrf={csrf} busy={busy} job={job} run={run} refresh={refresh} onUse={onUse} />}
  </section>
}

function StatusChips({ status }: { status: Status }) {
  const chips: [string, boolean][] = [['configured', status.configured], ['image built', status.image_built], ['workload edited', status.workload_edited], ['registered', status.registered]]
  return <span className="chips">{chips.map(([label, on]) => <span key={label} className={on ? 'chip on' : 'chip'}>{on ? '✓ ' : ''}{label}</span>)}{status.revision_drift && <span className="chip warn">revision changed</span>}</span>
}

function Onboard({ repo, csrf, busy, job, run, refresh, onUse }: {
  repo: LocalRepo; csrf: string; busy: boolean; job: JobLike | null; run: (fn: () => Promise<JobLike>) => void; refresh: () => void; onUse: (id: string) => void
}) {
  const [analysis, setAnalysis] = useState<Analysis | null>(null)
  const [files, setFiles] = useState<Files | null>(null)
  const [validation, setValidation] = useState<Validation | null>(null)
  const [plan, setPlan] = useState<Plan | null>(null)
  const [derived, setDerived] = useState<Derived | null>(null)
  const [typed, setTyped] = useState('')
  const [message, setMessage] = useState('')
  const working = !!job && (job.state === 'running' || job.state === 'cancelling')
  const info = repo.inspection
  useEffect(() => {
    call<{ files: Partial<Files> }>(`local/${repo.id}/config`).then(d => {
      if (d.files.dockerfile && d.files.workload && d.files.config) setFiles(d.files as Files)
    }).catch(() => {})
  }, [repo.id])
  async function guard(fn: () => Promise<void>) { setMessage(''); try { await fn() } catch (e) { setMessage(String(e)) } }
  const analyze = () => guard(async () => {
    const a = await call<Analysis>(`local/${repo.id}/analysis`)
    setAnalysis(a)
    if (!files) setFiles({ dockerfile: a.proposal.dockerfile, workload: a.proposal.workload, config: a.proposal.config })
  })
  const validate = () => guard(async () => { if (files) setValidation(await call<Validation>(`local/${repo.id}/validate`, csrf, files)) })
  const save = () => guard(async () => { if (files) { setValidation(await call<Validation>(`local/${repo.id}/config`, csrf, files)); setPlan(null); refresh() } })
  const loadPlan = () => guard(async () => { setTyped(''); setPlan(await call<Plan>(`local/${repo.id}/build-plan`)) })
  const loadDerived = () => guard(async () => { setTyped(''); setDerived(await call<Derived>(`local/${repo.id}/derived`)) })

  return <div className="onboard">
    <h3>Prepare {repo.name}</h3>
    <dl className="studio-summary">
      <div><dt>Snapshot</dt><dd>{repo.git.revision ? <code>{repo.git.revision}</code> : '—'} {repo.git.branch ? `(${repo.git.branch})` : ''} · {repo.git.clean ? 'clean working tree' : <span className="warn-text">working tree has {repo.git.changes} change(s); commit or stash them first</span>}</dd></div>
      <div><dt>Python packages</dt><dd>{list(info.packages)} · {info.layout} layout · {info.python_files} .py files{info.truncated ? ' (scan truncated)' : ''}</dd></div>
      <div><dt>Dependency manifests</dt><dd>{list(info.manifests)}{info.requires_python ? ` · requires-python ${info.requires_python}` : ''}</dd></div>
      <div><dt>Tests</dt><dd>{list(info.test_dirs, 'no test directory')} · {info.test_files} files · pytest config: {list(info.pytest_config)}</dd></div>
      <div><dt>Benchmarks</dt><dd>{list(info.benchmarks.slice(0, 6))}</dd></div>
      <div><dt>Existing Dockerfiles</dt><dd>{list(info.dockerfiles)}</dd></div>
    </dl>
    {repo.status.revision_drift && <p className="studio-warn">{repo.status.revision_drift}</p>}
    {message && <p className="studio-warn" role="alert">{message}</p>}

    <h4>1. Configuration</h4>
    <p className="muted">Analyze proposes files from deterministic templates using the inspection above. Edit or replace every file; nothing is executed. Saved files go to <code>repository_configs/{repo.id}/</code>. AI-assisted generation is not available in this release.</p>
    <div className="studio-actions">
      <button className="ws-btn" disabled={!repo.git.available} onClick={analyze}>Analyze repository</button>
      {files && <button className="ws-btn" onClick={validate}>Validate files</button>}
      {files && <button className="ws-btn primary" disabled={busy || working || !repo.git.clean} onClick={save}>Save configuration</button>}
    </div>
    {analysis && Object.keys(analysis.previews).length > 0 && <details><summary>Existing benchmark and Docker files ({Object.keys(analysis.previews).length})</summary>
      {Object.entries(analysis.previews).map(([path, text]) => <div key={path}><p className="file-meta"><code>{path}</code></p>{text ? <Code text={text} language={path.endsWith('.py') ? 'python' : 'dockerfile'} label={`${path} preview`} /> : <p className="muted">Too large or not UTF-8.</p>}</div>)}</details>}
    {files && <div className="studio-form draft">
      <label>Dockerfile <textarea aria-label="Dockerfile" rows={14} spellCheck={false} value={files.dockerfile} onChange={e => setFiles({ ...files, dockerfile: e.target.value })} /></label>
      <label>workload.py <textarea aria-label="workload.py" rows={14} spellCheck={false} value={files.workload} onChange={e => setFiles({ ...files, workload: e.target.value })} /></label>
      <label>perfpilot.toml <textarea aria-label="perfpilot.toml" rows={14} spellCheck={false} value={files.config} onChange={e => setFiles({ ...files, config: e.target.value })} /></label>
    </div>}
    {validation && <div className={validation.valid ? 'studio-ok' : 'studio-warn'} role="status"><p><strong>{validation.valid ? 'Files are valid.' : 'Files are not valid.'}</strong>{validation.tests ? ` ${validation.tests} test target(s).` : ''}</p>
      {validation.problems.length > 0 && <ul>{validation.problems.map(p => <li key={p}>{p}</li>)}</ul>}
      {validation.notes.length > 0 && <ul>{validation.notes.map(p => <li key={p}>{p}</li>)}</ul>}</div>}

    <h4>2. Docker image</h4>
    {!repo.status.configured ? <p className="muted">Save a configuration first.</p> : <>
      <p>{repo.status.image_built ? <>Built and pinned: <code>{short(repo.status.identity?.image_id, 19)}</code></> : 'No image built for this configuration yet.'}</p>
      <button className="ws-btn" disabled={working} onClick={loadPlan}>{repo.status.image_built ? 'Review rebuild plan' : 'Review build plan'}</button>
      {plan && <div className="studio-manifest" aria-label="Build plan">
        <dl>
          <div><dt>Image tag</dt><dd><code>{plan.tag}</code></dd></div>
          <div><dt>Source snapshot</dt><dd>{plan.source} @ <code>{plan.revision}</code> (git archive)</dd></div>
          <div><dt>Build context</dt><dd>{plan.context_files} files · {plan.context_bytes.toLocaleString()} bytes · Dockerfile plus source/ only</dd></div>
          <div><dt>Base images</dt><dd>{plan.base_images.map(b => `${b.reference} (${b.present_locally ? 'present' : 'will be pulled'})`).join(', ')}</dd></div>
          <div><dt>Network</dt><dd>{plan.network}</dd></div>
          <div><dt>Limits</dt><dd>{plan.limits.timeout_seconds} s timeout · {(plan.limits.memory_bytes / 1024 ** 3).toFixed(0)} GiB memory per build step · log tail {plan.limits.log_tail_bytes} bytes</dd></div>
          <div><dt>Isolation</dt><dd>{plan.isolation}</dd></div>
          <div><dt>Plan SHA-256</dt><dd><code>{plan.plan_sha256}</code></dd></div>
        </dl>
        <Code text={plan.dockerfile} language="dockerfile" label="Dockerfile to build" />
        <label>Type <code>{plan.confirmation_phrase}</code> to build <input value={typed} onChange={e => setTyped(e.target.value)} /></label>
        <button className="ws-btn primary" disabled={busy || working || typed !== plan.confirmation_phrase}
          onClick={() => run(() => call<JobLike>(`local/${repo.id}/build`, csrf, { plan_sha256: plan.plan_sha256, confirm: typed }))}>Prepare Docker image</button>
        <p className="muted">The build streams in the job panel below and can be cancelled. To build outside Studio instead, extract the same context with <code>git -C {repo.path} archive --prefix=source/ {short(plan.revision)}</code>, add this Dockerfile and run <code>docker build -t {plan.tag} .</code>, then paste the image ID into perfpilot.toml and save.</p>
      </div>}
    </>}

    <h4>3. Registration and derived images</h4>
    {!repo.status.registered ? <p className="muted">Registered when the configuration validates, the workload no longer contains the template marker and the built image is pinned.{repo.status.configured && !repo.status.workload_edited ? ' Edit workload.py first.' : ''}</p> : <>
      <p className="studio-ok">Registered. It now appears in the repository list of the guided workflow.</p>
      <button className="ws-btn" disabled={working} onClick={loadDerived}>Check derived images</button>
      {derived && (derived.requests.length === 0 ? <p className="studio-ok">Verify, profile and snapshot images are prepared.</p> : <div className="studio-manifest" aria-label="Derived image preparation">
        <p>{derived.note}</p>
        <ul>{derived.requests.map(r => <li key={r.purpose}><strong>{r.purpose}</strong> from <code>{short(r.original_image_id, 19)}</code> · key <code>{short(r.prepared_key, 16)}</code></li>)}</ul>
        <label>Type <code>{derived.confirmation_phrase}</code> to approve these preparations <input value={typed} onChange={e => setTyped(e.target.value)} /></label>
        <button className="ws-btn primary" disabled={busy || working || typed !== derived.confirmation_phrase}
          onClick={() => run(() => call<JobLike>(`local/${repo.id}/derived`, csrf, { plan_sha256: derived.requests_sha256, confirm: typed }))}>Prepare derived images</button>
      </div>)}
      <div className="studio-actions"><button className="ws-btn primary" onClick={() => onUse(repo.id)}>Continue in the guided workflow</button></div>
    </>}
  </div>
}
