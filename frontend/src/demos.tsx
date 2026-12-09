import { CheckCircle2, AlertTriangle, XCircle } from 'lucide-react'
import type { Annotation, Demonstration, HypothesisReviews, RelatedResult } from './api'
import { words } from './format'

/** The featured live run is chosen by its reviewed annotation, never by position. */
export function featured(items: Demonstration[] | undefined): Demonstration | undefined {
  return items?.find(d => d.annotation?.featured) ?? items?.at(-1)
}

const RELATED: Record<RelatedResult['status'], { label: string; tone: string; Icon: typeof CheckCircle2 }> = {
  verified: { label: 'Independently verified', tone: 'verified', Icon: CheckCircle2 },
  verified_not_semantically_equivalent: { label: 'Verified by the host · not semantically equivalent', tone: 'inconclusive', Icon: AlertTriangle },
  unverified: { label: 'Unverified · no speedup claimed', tone: 'rejected', Icon: XCircle },
}

export function AnnotationPanel({ note }: { note: Annotation }) {
  return <div className="annotation">
    {note.audit.length > 0 && <div>
      <h4>Correctness audit</h4>
      <ul className="audit">{note.audit.map(item => <li key={item.label}><CheckCircle2 size={15} aria-hidden /><span><strong>{item.label}:</strong> {item.result}</span></li>)}</ul>
    </div>}
    {note.limitations.length > 0 && <div>
      <h4>Limitations</h4>
      <ul className="bullets">{note.limitations.map(text => <li key={text}>{text}</li>)}</ul>
    </div>}
    {note.related_results.length > 0 && <div>
      <h4>Related results, reported separately</h4>
      <ul className="related">{note.related_results.map(item => {
        const s = RELATED[item.status]
        return <li key={item.label}>
          <div className="related-head"><span className={`pill pill-${s.tone}`}><s.Icon size={14} aria-hidden />{s.label}</span><strong>{item.value}</strong><span>{item.label}</span></div>
          <p className="muted small">{item.note}</p>
        </li>
      })}</ul>
    </div>}
    {note.evidence.length > 0 && <p className="muted small">Evidence in the repository: {note.evidence.map((path, i) => <span key={path}>{i ? ', ' : ''}<a className="text-link" href={`https://github.com/kdxgautam/PerfPilot/blob/main/${path}`} target="_blank" rel="noopener noreferrer">{path}</a></span>)}</p>}
  </div>
}

export function ReviewTable({ reviews }: { reviews: HypothesisReviews }) {
  const flagged = Object.values(reviews.flags).flat().length
  return <div className="stack">
    <p className="muted small">Model-written and advisory. Reviews never decide a verdict; only host verification does. Host review flags: {flagged ? flagged : 'none'}.</p>
    <div className="table-wrap"><table className="table">
      <thead><tr><th>Hypothesis</th><th>Category</th><th>Root cause or symptom</th><th>Stated preconditions</th></tr></thead>
      <tbody>{reviews.reviews.map(r => <tr key={r.hypothesis_id}><td><strong>{r.hypothesis_id}</strong></td><td>{words(r.category)}</td><td>{words(r.root_cause_or_symptom)}</td><td className="small">{r.preconditions}</td></tr>)}</tbody>
    </table></div>
  </div>
}
