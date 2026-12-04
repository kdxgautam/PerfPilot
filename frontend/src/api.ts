export type Outcome = {
  task: string; environment_label: string; verified: boolean; speedup: number | null;
  measurement_stage: string | null; candidate_states: string[]; candidate_count: number;
  baseline_correctness_passes: number | null; final_correctness_passes: number | null;
  observed_speedup_band: [number, number] | null; denied_operations: number | null;
  termination_reason: string | null; model_requests: number | null; workflow_seconds: number | null;
  prior_baseline_errors: number | null; baseline_cv: number | null; candidate_cv: number | null;
}
export type Event = { event: string; at?: string; tool?: string; query?: string; reason?: string; verdict?: string; hypothesis?: string; hypotheses?: string[] }
export type ProfileFunction = { identity: { id: string; name: string; repository_path: string | null; line: number }; self_seconds: number; cumulative_seconds: number; total_calls: number }
export type Verification = { verdict: string; threshold: number; comparison: { speedup: number | null; runtime_reduction_percent: number | null; observed_speedup_band: [number, number] | null; reasons: string[] }; baseline: { valid: boolean; correctness: Record<string, number>; performance: { samples: number[]; median: number; cv: number } | null }; correctness: Record<string, number> | null; performance: { samples: number[]; median: number; cv: number } | null }
export type Candidate = { id: number; hypothesis_id: string; digest: string; verdict: string; reason: string; patch: string; initial: Verification | null; final: Verification | null }
export type Investigation = { run_id: string; task: string; environment_label: string; revision: string; model: string; workflow_status: string; termination_reason: string; historical: boolean; duration_seconds: number; outcome: Outcome; findings: { bottleneck: string; observations: string[]; hypotheses: { id: string; observation: string; mechanism: string; risk: string; function_ids: string[]; chunk_ids: string[] }[]; uncertainty: string; termination_reason: string } | null; candidates?: Candidate[] }

export async function get<T>(path: string): Promise<T> {
  const response = await fetch(`/api/v1${path}`)
  if (!response.ok) throw new Error(response.status === 404 ? 'Evidence was not found' : 'Evidence is unavailable or invalid')
  return response.json() as Promise<T>
}
