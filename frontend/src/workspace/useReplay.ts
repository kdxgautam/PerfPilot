import { useCallback, useEffect, useMemo, useState } from 'react'
import type { Event } from '../api'
import { PACES, DEFAULT_PACE, START, advance, playbackElapsed, seekToStage, stagesOf, totalPlayback, waits, type Cursor, type StageId } from './replay'

/** Playback state for one recorded run. The clock only reveals events in recorded order. */
export function useReplay(events: Event[], autoplay = true) {
  const [paceId, setPaceId] = useState(DEFAULT_PACE.id)
  const [playing, setPlaying] = useState(autoplay && events.length > 0)
  const [cursor, setCursor] = useState<Cursor>(START)
  const pace = PACES.find(p => p.id === paceId) ?? DEFAULT_PACE
  const w = useMemo(() => waits(events, pace), [events, pace])
  const stages = useMemo(() => stagesOf(events), [events])
  const done = cursor.revealed >= events.length

  useEffect(() => {
    if (!playing || done) return
    let frame = 0
    let last = performance.now()
    const tick = (now: number) => {
      // A background tab can pause animation frames; never reveal a burst of events afterwards.
      const dt = Math.min((now - last) / 1000, 0.5)
      last = now
      setCursor(c => advance(c, dt, w))
      frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [playing, done, w])

  useEffect(() => { if (done) setPlaying(false) }, [done])

  const play = useCallback(() => { setCursor(c => (c.revealed >= events.length ? START : c)); setPlaying(true) }, [events.length])
  const pause = useCallback(() => setPlaying(false), [])
  const restart = useCallback(() => { setCursor(START); setPlaying(true) }, [])
  const choosePace = useCallback((id: string) => { setPaceId(id); setCursor(c => ({ revealed: c.revealed, waited: 0 })) }, [])
  const step = useCallback((delta: 1 | -1) => {
    setPlaying(false)
    setCursor(c => ({ revealed: Math.max(0, Math.min(events.length, c.revealed + delta)), waited: 0 }))
  }, [events.length])
  const seek = useCallback((id: StageId) => { const next = seekToStage(stages, id); if (next) setCursor(next) }, [stages])
  const toEnd = useCallback(() => { setPlaying(false); setCursor({ revealed: events.length, waited: 0 }) }, [events.length])

  return {
    cursor, revealedCount: cursor.revealed, playing, done, pace, paceId, stages, waits: w,
    total: totalPlayback(w), elapsed: playbackElapsed(cursor, w),
    play, pause, restart, setPace: choosePace, step, seek, toEnd,
  }
}
