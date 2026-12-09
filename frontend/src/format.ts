import type { Outcome } from './api'

export const fmt = (value: number | null | undefined, digits = 2) => value == null || Number.isNaN(value) ? 'Unavailable' : value.toFixed(digits)
export const times = (value: number | null | undefined, digits = 2) => value == null ? 'Unavailable' : `${value.toFixed(digits)}×`
export const pct = (value: number | null | undefined, digits = 2) => value == null ? 'Unavailable' : `${(value * 100).toFixed(digits)}%`
export const usd = (value: number | null | undefined, digits = 3) => value == null ? 'Unavailable' : `$${value.toFixed(digits)}`
export const count = (value: number | null | undefined) => value == null ? 'Unavailable' : value.toLocaleString('en-US')
export const short = (task: string) => task.replace('sympy__sympy-', '#')
export const words = (value: string) => value.replaceAll('_', ' ')

/** Human-readable duration: milliseconds below one second, seconds otherwise. */
export function seconds(value: number | null | undefined) {
  if (value == null) return 'Unavailable'
  if (value < 1) return `${(value * 1000).toFixed(2)} ms`
  if (value < 120) return `${value.toFixed(2)} s`
  return `${Math.floor(value / 60)} min ${Math.round(value % 60)} s`
}

export type Status = 'Verified' | 'Inconclusive' | 'Rejected'

/** Host verdict for an outcome. Inconclusive is never shown as verified. */
export const status = (outcome: Pick<Outcome, 'verified' | 'candidate_states'>): Status =>
  outcome.verified ? 'Verified' : outcome.candidate_states.includes('inconclusive') ? 'Inconclusive' : 'Rejected'

export const verdictStatus = (verdict: string): Status =>
  verdict === 'accepted' ? 'Verified' : verdict === 'inconclusive' ? 'Inconclusive' : 'Rejected'

export const environment = (label: string) =>
  label === 'original_official_image' ? 'Official benchmark image' : 'Dependency-corrected image (NumPy 1.26.4)'

/** Offset of an ISO timestamp from a start time, as +m:ss. */
export function offset(at: string | undefined, start: string | undefined) {
  if (!at || !start) return null
  const delta = (Date.parse(at) - Date.parse(start)) / 1000
  if (!Number.isFinite(delta) || delta < 0) return null
  return `+${Math.floor(delta / 60)}:${String(Math.floor(delta % 60)).padStart(2, '0')}`
}

const PROVIDERS: Record<string, string> = { openai: 'OpenAI', gemini: 'Google Gemini', superlinked: 'Superlinked SIE Serverless' }
export const provider = (name: string) => PROVIDERS[name] ?? name
/** A run's model cost is either settled from provider billing headers or estimated by the adapter. */
export const llmCharge = (types: Record<string, string> | undefined) =>
  types?.llm === 'provider_reported' ? 'settled from provider billing headers' : 'includes estimated model cost'
