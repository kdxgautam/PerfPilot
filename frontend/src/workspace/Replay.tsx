import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams } from 'react-router'
import * as Tabs from '@radix-ui/react-tabs'
import { ChevronRight, Lock, Pause, Play, RotateCcw, SkipBack, SkipForward, FastForward } from 'lucide-react'
import { useCandidateDetails, useCandidates, useProfile, useRun, useRunRetrieval, useTimeline, type Event, type Investigation } from '../api'
import { environment, offset, provider } from '../format'
import { STORIES } from '../stories'
import { QueryState } from '../ui'
import { describe } from '../pages/Investigation'
import { AccountingPanel, HypothesesPanel, PatchesPanel, ProfilePanel, RetrievalPanel, VerdictCard, VerificationPanel } from './Panels'
import { PACES, STAGES, TAB_ORDER, authorityOf, recordedElapsed, recordedGaps, revealed, stageStates, tabFor, type InspectorTab, type StageId } from './replay'
import { useReplay } from './useReplay'

const TAB_LABEL: Record<InspectorTab, string> = {
  profile: 'Profile', retrieval: 'SIE search', hypotheses: 'Hypotheses', patches: 'Patches', verification: 'Verification', accounting: 'Cost',
}

const clock = (s: number | null) => s === null ? '–' : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`

export function ReplayPage() {
  const { runId = '' } = useParams()
  const run = useRun(runId)
  const timeline = useTimeline(runId)
  if (!run.data || !timeline.data) return <QueryState error={run.error ?? timeline.error} label="Loading the recorded investigation…" />
  if (timeline.data.length === 0) return <div className="state" role="alert">This run has no recorded events to replay. <Link className="text-link" to={`/investigations/${runId}`}>Open the completed-run view</Link>.</div>
  return <Workspace run={run.data} events={timeline.data} />
}

function Workspace({ run, events }: { run: Investigation; events: Event[] }) {
  const replay = useReplay(events)
  const r = useMemo(() => revealed(events, replay.revealedCount), [events, replay.revealedCount])
  const states = useMemo(() => stageStates(events, replay.stages, replay.revealedCount), [events, replay.stages, replay.revealedCount])
  const profile = useProfile(run.run_id, 'self', 8)
  const retrieval = useRunRetrieval(run.run_id)
  const list = useCandidates(run.run_id)
  const details = useCandidateDetails(run.run_id, (list.data?.items ?? []).map(c => c.id))
  const candidates = details.map(d => d.data)
  const [follow, setFollow] = useState(true)
  const [tab, setTab] = useState<InspectorTab>('profile')
  const last = replay.revealedCount > 0 ? events[replay.revealedCount - 1] : null

  useEffect(() => { document.title = 'RECORDED REPLAY · PerfPilot'; return () => { document.title = 'PerfPilot' } }, [])
  useEffect(() => {
    const next = last ? tabFor(last) : null
    if (follow && next) setTab(next)
  }, [last, follow])

  const { play, pause, restart, step } = replay
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target !== document.body || e.metaKey || e.ctrlKey || e.altKey) return
      if (e.key === ' ') { e.preventDefault(); if (replay.playing) pause(); else play() }
      else if (e.key === 'ArrowRight') step(1)
      else if (e.key === 'ArrowLeft') step(-1)
      else if (e.key.toLowerCase() === 'r') restart()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [replay.playing, play, pause, step, restart])

  const story = STORIES[run.task]
  const demo = run.demonstration
  const start = events.find(e => e.at)?.at
  const recorded = recordedElapsed(events, replay.revealedCount)
  const recordedDate = start ? new Date(start).toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric', timeZone: 'UTC' }) : null
  const superlinked = run.provider === 'superlinked'
  const trace = retrieval.data?.traces.find(t => r.searches.some(s => s.query && t.query.startsWith(s.query)))
  const policy = demo?.investigation_policy ?? 'm18'

  return <div className="ws">
    <nav className="breadcrumb" aria-label="Breadcrumb"><Link to="/investigations">Investigations</Link><ChevronRight size={14} aria-hidden /><Link to={`/investigations/${run.run_id}`}>{run.task.replace('sympy__sympy-', '#')}</Link><ChevronRight size={14} aria-hidden /><span>Replay</span></nav>
    <div className="ws-banner" role="status"><span className="ws-live-dot" aria-hidden />
      <strong>RECORDED REPLAY</strong>
      <span>{recordedDate ? `Recorded ${recordedDate}. ` : ''}Every event below happened in the original run. No Docker, model or retrieval request is made, and nothing is reconstructed.</span>
    </div>
    <header className="ws-head">
      <div>
        <h1>{story?.title ?? run.task}</h1>
        <p className="muted">Benchmark task {run.task.replace('sympy__sympy-', '#')} · {run.environment_label ? `${environment(run.environment_label)} · ` : ''}{demo ? 'live CLI run, not counted as a new benchmark task' : 'historical evaluation run'}</p>
      </div>
      <dl className="ws-clock" aria-label="Replay clocks">
        <div><dt>Recorded time</dt><dd>+{clock(recorded ?? 0)}</dd></div>
        <div><dt>Playback</dt><dd>{clock(replay.elapsed)} / {clock(replay.total)}</dd></div>
        <div><dt>Events</dt><dd>{replay.revealedCount} / {events.length}</dd></div>
      </dl>
    </header>
    <ul className="ws-stack" aria-label="Superlinked integration">
      <li className={superlinked ? 'sl' : undefined}><span>Generation</span><strong>{provider(run.provider)}</strong><code>{run.model}</code>{demo?.reasoning && <em>{demo.reasoning} reasoning</em>}</li>
      <li className="sl"><span>Retrieval</span><strong>Superlinked SIE</strong><code>{trace ? Object.values(trace.models).join(' + ') : 'embeddings + reranker'}</code>{demo && <em>{demo.new_embeddings} new embeddings</em>}</li>
      <li><span>Investigation policy</span><strong>{policy.toUpperCase()}</strong><em>{policy === 'm19' ? 'opt-in caller-chain analysis' : 'default'}</em></li>
    </ul>

    <div className="ws-grid">
      <Pipeline states={states} stages={replay.stages} onSeek={replay.seek} />
      <Stream events={events} count={replay.revealedCount} start={start} cap={replay.pace.cap} run={run} r={r} />
      <aside className="ws-inspector" aria-label="Evidence inspector">
        <Tabs.Root value={tab} onValueChange={v => { setTab(v as InspectorTab); setFollow(false) }}>
          <Tabs.List className="tabs ws-tabs" aria-label="Evidence">
            {TAB_ORDER.map(id => <Tabs.Trigger key={id} value={id} disabled={!r.unlocked[id]}>{!r.unlocked[id] && <Lock size={12} aria-hidden />}{TAB_LABEL[id]}</Tabs.Trigger>)}
          </Tabs.List>
          <label className="ws-follow"><input type="checkbox" checked={follow} onChange={e => setFollow(e.target.checked)} /> Follow the replay</label>
          <Tabs.Content value="profile">{r.unlocked.profile && <ProfilePanel items={profile.data?.items} edges={profile.data?.edges} data={r.profile} error={profile.error} />}</Tabs.Content>
          <Tabs.Content value="retrieval">{r.unlocked.retrieval && <RetrievalPanel r={r} traces={retrieval.data?.traces} error={retrieval.error} />}</Tabs.Content>
          <Tabs.Content value="hypotheses">{r.unlocked.hypotheses && <HypothesesPanel r={r} run={run} />}</Tabs.Content>
          <Tabs.Content value="patches">{r.unlocked.patches && <PatchesPanel r={r} details={candidates} />}</Tabs.Content>
          <Tabs.Content value="verification">{r.unlocked.verification && <VerificationPanel r={r} details={candidates} />}</Tabs.Content>
          <Tabs.Content value="accounting"><AccountingPanel r={r} demo={demo} /></Tabs.Content>
        </Tabs.Root>
      </aside>
    </div>
    <Transport replay={replay} />
  </div>
}

export function Pipeline({ states, stages, onSeek, terminal = false }: { states: ReturnType<typeof stageStates>; stages: StageId[]; onSeek?: (id: StageId) => void; terminal?: boolean }) {
  return <nav className="ws-pipeline" aria-label="Investigation stages">
    <h2>Pipeline</h2>
    <ol>
      {STAGES.map((s, i) => {
        const st = states[s.id]
        const reached = stages.includes(s.id)
        const label = st.state === 'active' ? (terminal ? 'Stopped' : 'In progress') : st.state === 'done' ? (st.denied ? 'Done · a patch was refused' : 'Done') : !onSeek ? 'Pending' : reached ? 'Not reached yet' : 'Not recorded'
        return <li key={s.id} className={`ws-stage ${st.state}${st.denied ? ' denied' : ''}`}>
          <button disabled={!reached || !onSeek} onClick={() => onSeek?.(s.id)} aria-current={st.state === 'active' ? 'step' : undefined}>
            <span className="ws-stage-num">{i + 1}</span>
            <span className="ws-stage-text"><strong>{s.title}</strong><small>{label}{st.at !== null ? ` · +${clock(st.at)}` : ''}</small></span>
          </button>
        </li>
      })}
    </ol>
  </nav>
}

export function Stream({ events, count, start, cap, run, r, done }: { events: Event[]; count: number; start?: string; cap: number; run?: Investigation; r?: ReturnType<typeof revealed>; done?: boolean }) {
  const box = useRef<HTMLDivElement>(null)
  const gaps = useMemo(() => recordedGaps(events), [events])
  useEffect(() => { if (box.current) box.current.scrollTop = box.current.scrollHeight }, [count])
  const shown = events.slice(0, count)
  return <section className="ws-stream" aria-label="Activity stream">
    <h2>Activity</h2>
    <div className="ws-stream-body" ref={box} role="log" aria-live="off" tabIndex={0}>
      {shown.length === 0 && <p className="muted ws-empty">{run ? 'Press Play. The first recorded event appears here.' : done ? 'This job finished without workflow events. See the host result.' : 'Waiting for live events…'}</p>}
      <ol>
        {shown.map((e, i) => {
          const d = describe(e)
          const who = authorityOf(e)
          const compressed = gaps[i] > cap + 0.5
          return <li key={i} className={`ws-row ${who.toLowerCase()}${e.event === 'stage_started' ? ' marker' : ''}`}>
            <span className="ws-time">{offset(e.at, start) ?? ''}</span>
            <span className={`ws-tag ${who.toLowerCase()}`}>{who === 'SIE' ? 'SUPERLINKED SIE' : who === 'MODEL' && run ? `MODEL · ${provider(run.provider)}` : who}</span>
            <span className="ws-what">
              <strong>{e.event === 'stage_started' ? `Stage started: ${words(e.stage ?? '')}${e.attempt ? ` (attempt ${e.attempt})` : ''}` : d.title}</strong>
              {d.detail && <span className="event-detail">{d.detail}</span>}
              {compressed && <span className="ws-compressed">Recorded wait of {clock(gaps[i])} before this event, compressed in replay</span>}
              {d.meta.length > 0 && <details><summary>Recorded details</summary><dl className="event-meta">{d.meta.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl></details>}
            </span>
          </li>
        })}
      </ol>
      {r && run && <VerdictCard r={r} run={run} />}
    </div>
  </section>
}

const words = (v: string) => v.replaceAll('_', ' ')

function Transport({ replay }: { replay: ReturnType<typeof useReplay> }) {
  return <div className="ws-transport" role="group" aria-label="Replay controls">
    <div className="ws-buttons">
      <button className="ws-btn" onClick={replay.restart} aria-label="Restart replay"><RotateCcw size={16} aria-hidden />Restart</button>
      <button className="ws-btn" onClick={() => replay.step(-1)} aria-label="Previous event" disabled={replay.revealedCount === 0}><SkipBack size={16} aria-hidden /></button>
      {replay.playing
        ? <button className="ws-btn primary" onClick={replay.pause} aria-label="Pause replay"><Pause size={16} aria-hidden />Pause</button>
        : <button className="ws-btn primary" onClick={replay.play} aria-label={replay.done ? 'Replay again' : 'Play replay'}><Play size={16} aria-hidden />{replay.done ? 'Replay again' : replay.revealedCount ? 'Resume' : 'Play'}</button>}
      <button className="ws-btn" onClick={() => replay.step(1)} aria-label="Next event" disabled={replay.done}><SkipForward size={16} aria-hidden /></button>
      <button className="ws-btn" onClick={replay.toEnd} aria-label="Skip to the end" disabled={replay.done}><FastForward size={16} aria-hidden />Skip to end</button>
    </div>
    <div className="segmented" role="group" aria-label="Playback speed">
      {PACES.map(p => <button key={p.id} aria-pressed={replay.paceId === p.id} title={p.note} onClick={() => replay.setPace(p.id)}>{p.label}</button>)}
    </div>
    <span className="muted small ws-hint">Space play/pause · ← → step · R restart · {replay.pace.note}</span>
  </div>
}
