import type { ReactNode } from 'react'
import { AlertTriangle, CheckCircle2, ChevronRight, Loader2, XCircle } from 'lucide-react'
import type { Status } from './format'
import { times } from './format'

export function StatusPill({ status, label }: { status: Status; label?: string }) {
  const Icon = status === 'Verified' ? CheckCircle2 : status === 'Inconclusive' ? AlertTriangle : XCircle
  return <span className={`pill pill-${status.toLowerCase()}`}><Icon size={14} aria-hidden />{label ?? status}</span>
}

export function QueryState({ error, label = 'Loading recorded evidence…' }: { error?: Error | null; label?: string }) {
  return <div className="state" role={error ? 'alert' : 'status'}>{error ? error.message : <><Loader2 size={16} className="spin" aria-hidden />{label}</>}</div>
}

export function PageHeader({ eyebrow, title, lead, children }: { eyebrow?: ReactNode; title: ReactNode; lead?: ReactNode; children?: ReactNode }) {
  return <header className="page-header">
    {eyebrow && <div className="eyebrow">{eyebrow}</div>}
    <h1>{title}</h1>
    {lead && <p className="lead">{lead}</p>}
    {children}
  </header>
}

export function Section({ id, title, description, aside, children }: { id?: string; title: ReactNode; description?: ReactNode; aside?: ReactNode; children: ReactNode }) {
  return <section className="section" id={id} aria-labelledby={id ? `${id}-title` : undefined}>
    <div className="section-header">
      <div><h2 id={id ? `${id}-title` : undefined}>{title}</h2>{description && <p>{description}</p>}</div>
      {aside}
    </div>
    {children}
  </section>
}

/** Native details element: keyboard and screen-reader accessible progressive disclosure. */
export function Disclosure({ summary, hint, children, open }: { summary: ReactNode; hint?: ReactNode; children: ReactNode; open?: boolean }) {
  return <details className="disclosure" open={open}>
    <summary><ChevronRight size={16} className="chevron" aria-hidden /><span className="disclosure-title">{summary}</span>{hint && <span className="disclosure-hint">{hint}</span>}</summary>
    <div className="disclosure-body">{children}</div>
  </details>
}

export function Metric({ label, value, note, tone }: { label: ReactNode; value: ReactNode; note?: ReactNode; tone?: 'good' | 'accent' }) {
  return <div className="metric">
    <div className="metric-label">{label}</div>
    <div className={`metric-value${tone ? ` tone-${tone}` : ''}`}>{value}</div>
    {note && <div className="metric-note">{note}</div>}
  </div>
}

/** Two horizontal bars on one scale: recorded baseline and candidate medians. */
export function BeforeAfter({ before, after, format, caption, confirmed = true }: { before: number; after: number; format: (v: number) => string; caption?: ReactNode; confirmed?: boolean }) {
  const max = Math.max(before, after)
  const speedup = after > 0 ? before / after : null
  return <figure className={`before-after${confirmed ? '' : ' unconfirmed'}`}>
    <div className="ba-row">
      <span className="ba-label">Before</span>
      <div className="ba-track"><div className="ba-bar ba-before" style={{ width: `${before / max * 100}%` }} /></div>
      <span className="ba-value">{format(before)}</span>
    </div>
    <div className="ba-row">
      <span className="ba-label">After</span>
      <div className="ba-track"><div className="ba-bar ba-after" style={{ width: `${after / max * 100}%` }} /></div>
      <span className="ba-value">{format(after)}</span>
    </div>
    <figcaption>{speedup !== null && <strong>{speedup >= 1 ? `${times(speedup)} faster` : `${times(1 / speedup)} slower`}{confirmed ? '' : ' (not confirmed)'}</strong>}{caption && <span>{caption}</span>}</figcaption>
  </figure>
}

/** Each timed repetition as a dot on one shared axis. */
export function SampleStrip({ baseline, candidate, format }: { baseline: number[]; candidate: number[]; format: (v: number) => string }) {
  const all = [...baseline, ...candidate]
  if (!all.length) return null
  const lo = Math.min(...all) * 0.95
  const hi = Math.max(...all) * 1.02
  const x = (v: number) => 4 + (v - lo) / (hi - lo || 1) * 92
  const row = (label: string, values: number[], kind: string) => <div className="strip-row">
    <span className="strip-label">{label}</span>
    <div className="strip" role="img" aria-label={`${label}: ${values.map(format).join(', ')}`}>
      {values.map((v, i) => <span key={i} className={`strip-dot ${kind}`} style={{ left: `${x(v)}%` }} />)}
    </div>
  </div>
  return <div className="strips">
    {row('Before', baseline, 'before')}
    {row('After', candidate, 'after')}
    <div className="strip-scale"><span>{format(lo)}</span><span>{format(hi)}</span></div>
  </div>
}

/** Observed speedup range against the acceptance threshold. Not a confidence interval. */
export function BandChart({ band, point, threshold }: { band: [number, number]; point: number | null; threshold: number }) {
  const lo = Math.min(band[0], threshold, point ?? band[0]) - 0.1
  const hi = Math.max(band[1], threshold, point ?? band[1]) + 0.1
  const x = (v: number) => (v - lo) / (hi - lo) * 100
  const clears = band[0] >= threshold
  return <figure className="band">
    <div className="band-track" role="img" aria-label={`Observed speedups from ${times(band[0], 3)} to ${times(band[1], 3)}; threshold ${times(threshold)}`}>
      <div className={`band-range ${clears ? 'clears' : 'crosses'}`} style={{ left: `${x(band[0])}%`, width: `${x(band[1]) - x(band[0])}%` }} />
      {point !== null && <div className="band-point" style={{ left: `${x(point)}%` }} />}
      <div className="band-threshold" style={{ left: `${x(threshold)}%` }}><span>{times(threshold)} needed</span></div>
    </div>
    <figcaption>
      Observed range {times(band[0], 3)} – {times(band[1], 3)}. {clears ? 'The whole range is above the threshold.' : 'The range crosses the threshold, so the result is inconclusive.'}
      <span className="fine"> This is the spread of measured speedups, not a statistical confidence interval.</span>
    </figcaption>
  </figure>
}

export function HBars({ rows, format, max = 1 }: { rows: { label: string; value: number; highlight?: boolean; note?: string }[]; format: (v: number) => string; max?: number }) {
  return <div className="hbars">
    {rows.map(row => <div className={`hbar-row${row.highlight ? ' highlight' : ''}`} key={row.label}>
      <span className="hbar-label">{row.label}{row.note && <small>{row.note}</small>}</span>
      <div className="hbar-track"><div className="hbar-fill" style={{ width: `${row.value / max * 100}%` }} /></div>
      <span className="hbar-value">{format(row.value)}</span>
    </div>)}
  </div>
}
