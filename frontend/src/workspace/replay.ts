import type { Event } from '../api'

/**
 * Pure replay logic. Everything shown during playback is derived from `events.slice(0, revealed)`,
 * so a result cannot appear before the recorded event that produced it. Nothing here invents
 * events, progress percentages or timings: pacing only compresses the waits between real events.
 */

export type StageId =
  | 'environment' | 'baseline' | 'profile' | 'retrieval' | 'hypotheses'
  | 'generation' | 'validation' | 'verify' | 'confirm' | 'verdict'

export const STAGES: { id: StageId; title: string; text: string }[] = [
  { id: 'environment', title: 'Environment preparation', text: 'Isolated Docker environment and index' },
  { id: 'baseline', title: 'Baseline measurement', text: 'Untouched code: tests and timing' },
  { id: 'profile', title: 'Runtime profiling', text: 'Where the original code spends time' },
  { id: 'retrieval', title: 'Superlinked retrieval', text: 'SIE code search and caller analysis' },
  { id: 'hypotheses', title: 'Hypothesis investigation', text: 'Tool calls, diagnosis and self-review' },
  { id: 'generation', title: 'Candidate generation', text: 'The model proposes a patch' },
  { id: 'validation', title: 'Candidate validation', text: 'Host checks the diff before any test' },
  { id: 'verify', title: 'Correctness and performance', text: 'Fresh containers, full test suite' },
  { id: 'confirm', title: 'Independent confirmation', text: 'Re-measured from a fresh baseline' },
  { id: 'verdict', title: 'Final verdict', text: 'Host-authoritative result' },
]

const STARTED: Record<string, StageId> = {
  baseline: 'baseline', profile: 'profile', investigate: 'retrieval',
  generate: 'generation', verify: 'verify', final_verify: 'confirm',
}

/** The pipeline stage each recorded event belongs to. Unknown events stay with the previous stage. */
export function stagesOf(events: Event[]): StageId[] {
  let diagnosed = false
  let last: StageId = 'environment'
  return events.map(e => {
    let stage: StageId = last
    switch (e.event) {
      case 'prepare': stage = 'environment'; break
      case 'stage_started': stage = STARTED[e.stage ?? ''] ?? last; break
      case 'baseline': stage = 'baseline'; break
      case 'profile': case 'profile_failed': stage = 'profile'; break
      case 'opportunities': case 'search': stage = 'retrieval'; break
      case 'tool': case 'tool_denied': stage = diagnosed ? 'generation' : 'hypotheses'; break
      case 'model_response': stage = e.phase === 'generation' || diagnosed ? 'generation' : 'hypotheses'; break
      case 'model_termination_claim': case 'hypothesis_reviews': case 'investigation_denied': stage = 'hypotheses'; break
      case 'investigation': stage = 'hypotheses'; diagnosed = true; break
      case 'hypothesis_selected': case 'candidate': stage = 'generation'; break
      case 'candidate_denied': case 'candidate_validated': stage = 'validation'; break
      case 'verification': stage = 'verify'; break
      case 'final_verification': stage = 'confirm'; break
      case 'run_completed': case 'cancelled': case 'workflow_error': stage = 'verdict'; break
    }
    last = stage
    return stage
  })
}

// ---------- pacing ----------

export type Pace = { id: string; label: string; cap: number; dwell: number; speed: number; note: string }

/** Demo pace compresses each recorded wait to at most 2 s and holds every visible event 0.6 s. */
export const PACES: Pace[] = [
  { id: 'demo', label: 'Demo pace', cap: 2, dwell: 0.6, speed: 1, note: 'Waits capped at 2 s' },
  { id: 'slow', label: 'Slow demo', cap: 3, dwell: 0.8, speed: 1, note: 'Waits capped at 3 s' },
  { id: 'recorded', label: 'Recorded 1×', cap: Infinity, dwell: 0, speed: 1, note: 'Original timing' },
  { id: 'fast', label: 'Recorded 4×', cap: Infinity, dwell: 0, speed: 4, note: 'Original timing, 4× faster' },
]
export const DEFAULT_PACE = PACES[0]

const time = (e: Event) => { const t = e.at ? Date.parse(e.at) : NaN; return Number.isNaN(t) ? null : t }

/** Recorded seconds between each event and the one before it (0 for the first or when untimed). */
export function recordedGaps(events: Event[]): number[] {
  let previous: number | null = null
  return events.map(e => {
    const t = time(e)
    const gap = t !== null && previous !== null ? Math.max(0, (t - previous) / 1000) : 0
    if (t !== null) previous = t
    return gap
  })
}

/** Structural markers are shown, but they do not hold the stream: they reveal with their neighbors. */
export const isMarker = (e: Event) => e.event === 'stage_started'

/** Playback seconds to wait before revealing each event. Event order is never changed. */
export function waits(events: Event[], pace: Pace): number[] {
  return recordedGaps(events).map((gap, i) => (Math.min(gap, pace.cap) + (isMarker(events[i]) ? 0 : pace.dwell)) / pace.speed)
}

export const totalPlayback = (w: number[]) => w.reduce((a, b) => a + b, 0)

export type Cursor = { revealed: number; waited: number }
export const START: Cursor = { revealed: 0, waited: 0 }

/** Advance the clock by dt seconds; reveals events strictly in recorded order. */
export function advance(c: Cursor, dt: number, w: number[]): Cursor {
  let { revealed, waited } = c
  waited += Math.max(0, dt)
  while (revealed < w.length && waited >= w[revealed]) { waited -= w[revealed]; revealed++ }
  return { revealed, waited: revealed >= w.length ? 0 : waited }
}

/** Playback seconds elapsed for a cursor. */
export function playbackElapsed(c: Cursor, w: number[]) {
  let sum = 0
  for (let i = 0; i < c.revealed; i++) sum += w[i]
  return sum + c.waited
}

/** Recorded seconds from the first event to the last revealed one. */
export function recordedElapsed(events: Event[], revealed: number): number | null {
  const first = events.map(time).find(t => t !== null) ?? null
  if (first === null || revealed <= 0) return null
  for (let i = revealed - 1; i >= 0; i--) { const t = time(events[i]); if (t !== null) return (t - first) / 1000 }
  return null
}

/** Cursor just after a stage's first recorded event, or null when the run never reached it. */
export function seekToStage(stages: StageId[], id: StageId): Cursor | null {
  const index = stages.indexOf(id)
  return index < 0 ? null : { revealed: index + 1, waited: 0 }
}

// ---------- what has been recorded so far ----------

export type StageState = { state: 'pending' | 'active' | 'done'; events: number; denied: boolean; at: number | null }

export function stageStates(events: Event[], stages: StageId[], revealed: number): Record<StageId, StageState> {
  const out = Object.fromEntries(STAGES.map(s => [s.id, { state: 'pending', events: 0, denied: false, at: null }])) as Record<StageId, StageState>
  const first = events.map(time).find(t => t !== null) ?? null
  for (let i = 0; i < revealed; i++) {
    const s = out[stages[i]]
    s.events += 1
    s.state = 'done'
    if (s.at === null) { const t = time(events[i]); s.at = t !== null && first !== null ? (t - first) / 1000 : null }
    if (events[i].event === 'candidate_denied' || events[i].event === 'tool_denied') s.denied = true
  }
  const lastEvent = revealed > 0 ? events[revealed - 1].event : null
  if (revealed > 0 && lastEvent !== 'run_completed' && lastEvent !== 'cancelled' && lastEvent !== 'workflow_error') out[stages[revealed - 1]].state = 'active'
  return out
}

export type InspectorTab = 'profile' | 'retrieval' | 'hypotheses' | 'patches' | 'verification' | 'accounting'

export const TAB_ORDER: InspectorTab[] = ['profile', 'retrieval', 'hypotheses', 'patches', 'verification', 'accounting']

/** The inspector tab an event makes available, if any. */
export function tabFor(e: Event): InspectorTab | null {
  switch (e.event) {
    case 'profile': return 'profile'
    case 'search': return 'retrieval'
    case 'hypothesis_reviews': case 'investigation': return 'hypotheses'
    case 'candidate_denied': case 'candidate_validated': return 'patches'
    case 'verification': case 'final_verification': return 'verification'
    case 'run_completed': return 'accounting'
    default: return null
  }
}

export type Revealed = {
  events: Event[]
  profile: Event | null
  searches: Event[]
  reviews: boolean
  investigation: boolean
  patches: Event[]
  verification: Event | null
  finalVerification: Event | null
  completed: Event | null
  toolCalls: number
  modelRequests: number
  unlocked: Record<InspectorTab, boolean>
}

export function revealed(events: Event[], count: number): Revealed {
  const seen = events.slice(0, Math.max(0, Math.min(count, events.length)))
  const find = (name: string) => seen.find(e => e.event === name) ?? null
  const patches = seen.filter(e => e.event === 'candidate_denied' || e.event === 'candidate_validated')
  const responses = seen.filter(e => e.event === 'model_response')
  const out = {
    events: seen,
    profile: find('profile'),
    searches: seen.filter(e => e.event === 'search'),
    reviews: !!find('hypothesis_reviews'),
    investigation: !!find('investigation'),
    patches,
    verification: find('verification'),
    finalVerification: find('final_verification'),
    completed: find('run_completed'),
    toolCalls: seen.filter(e => e.event === 'tool').length,
    modelRequests: responses.reduce((m, e) => Math.max(m, e.requests ?? 0), 0),
  }
  return {
    ...out,
    unlocked: {
      profile: !!out.profile,
      retrieval: out.searches.length > 0,
      hypotheses: out.reviews || out.investigation,
      patches: patches.length > 0,
      verification: !!out.verification || !!out.finalVerification,
      accounting: true,
    },
  }
}

/** Index of the candidate (1-based) a patch event refers to, by digest, else by order. */
export function candidateFor(event: Event, order: number, digests: string[]): number | null {
  const byDigest = event.patch_digest ? digests.findIndex(d => d.startsWith(event.patch_digest ?? '') || (event.patch_digest ?? '').startsWith(d)) : -1
  if (byDigest >= 0) return byDigest + 1
  return order < digests.length ? order + 1 : null
}

// ---------- authority labels for the stream ----------

export type Authority = 'HOST' | 'SIE' | 'TOOL' | 'MODEL' | 'DENIED'

export function authorityOf(e: Event): Authority {
  switch (e.event) {
    case 'search': return 'SIE'
    case 'tool': return 'TOOL'
    case 'tool_denied': case 'candidate_denied': return 'DENIED'
    case 'model_response': case 'model_termination_claim': case 'hypothesis_reviews': case 'investigation': case 'candidate': return 'MODEL'
    default: return 'HOST'
  }
}
