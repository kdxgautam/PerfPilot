import { useQueries, useQuery } from '@tanstack/react-query'

export type Outcome = {
  task: string; environment_label: string; verified: boolean; speedup: number | null;
  measurement_stage: string | null; candidate_states: string[]; candidate_count: number;
  baseline_correctness_passes: number | null; final_correctness_passes: number | null;
  observed_speedup_band: [number, number] | null; denied_operations: number | null;
  termination_reason: string | null; model_requests: number | null; workflow_seconds: number | null;
  prior_baseline_errors: number | null; baseline_cv: number | null; candidate_cv: number | null;
  tool_calls?: number | null; review_status?: string; external_application_status?: string; baseline_median_seconds?: number | null; candidate_median_seconds?: number | null;
}
export type Event = {
  event: string; at?: string; tool?: string; query?: string; reason?: string; verdict?: string;
  hypothesis?: string; hypotheses?: string[]; patch_digest?: string; paths?: string[];
  stage?: string; attempt?: number; valid?: boolean; cache_hit?: boolean; tests_passed?: number; tests_failed?: number;
  median_seconds?: number; cv?: number; status?: string; hotspots?: { name: string; self_seconds: number }[];
  method?: string; hits?: number; result?: Record<string, string | number | null>; phase?: string;
  response_type?: string; requests?: number; elapsed_seconds?: number; tokens?: Record<string, number>;
  speedup?: number; observed_speedup_band?: [number, number]; reasons?: string[]; final_verdict?: string;
  final_speedup?: number; attempts?: number; total_seconds?: number;
  leads?: string[]; partial?: boolean; caller_query?: boolean; reviewed?: string[]; flags?: Record<string, string[]>;
  advisory?: boolean; key?: string; response_bytes?: number; investigation_policy?: string;
}
export type ProfileFunction = { identity: { id: string; name: string; repository_path: string | null; line: number }; self_seconds: number; cumulative_seconds: number; total_calls: number }
export type Performance = { samples: number[]; median: number; cv: number }
export type Verification = {
  verdict: string; threshold: number;
  comparison: { speedup: number | null; runtime_reduction_percent: number | null; observed_speedup_band: [number, number] | null; reasons: string[] };
  baseline: { valid: boolean; correctness: Record<string, number> | null; performance: Performance | null };
  correctness: Record<string, number> | null; performance: Performance | null;
}
export type CandidateSummary = { id: number; verdict: string; reason: string; hypothesis_id: string; digest: string; speedup?: number | null }
export type Candidate = CandidateSummary & { patch: string; initial: Verification | null; final: Verification | null }
export type Hypothesis = { id: string; observation: string; mechanism: string; risk: string; function_ids: string[]; chunk_ids: string[] }
export type Accounting = {
  llm_increase_usd: number; sie_increase_usd: number; total_increase_usd: number;
  llm_exposure_before_usd: number; llm_exposure_after_usd: number; sie_exposure_before_usd: number; sie_exposure_after_usd: number;
  llm_tokens: { input: number; output: number; thinking: number }[]; charge_types: Record<string, string>;
}
export type AuthorizedLimits = {
  approved_live_runs: number; consumed_before_dispatch: boolean; max_model_requests: number; max_searches: number;
  llm_run_usd: number; llm_cumulative_usd: number; sie_cumulative_usd: number; sie_token_limit: number;
  sie_request_limit: number; expected_new_embeddings: number; max_retrieval_reservation_usd: number;
}
export type RelatedResult = { label: string; value: string; status: 'verified' | 'verified_not_semantically_equivalent' | 'unverified'; note: string }
export type Annotation = {
  title: string; headline: string; featured: boolean; audit: { label: string; result: string }[];
  limitations: string[]; related_results: RelatedResult[]; evidence: string[];
}
export type HypothesisReviews = {
  authority: string; flags: Record<string, string[]>;
  reviews: { hypothesis_id: string; category: string; root_cause_or_symptom: string; preconditions: string; expected_impact: string }[];
}
export type DemonstrationInfo = {
  kind: string; counts_toward_evaluation: boolean; interface: string; authorization: string;
  authorized_limits: AuthorizedLimits; accounting: Accounting; new_embeddings: number;
  indexing: { mode: string; state: string; cache_hits: number; new_embeddings: number; embedded: number }[];
  investigation_policy?: string; reasoning?: string; hypothesis_reviews?: HypothesisReviews; annotation?: Annotation;
}
export type Demonstration = DemonstrationInfo & {
  run_id: string; task: string; provider: string; model: string; recorded_at: string | null; duration_seconds: number;
  verified: boolean; speedup: number | null; final_correctness_passes: number | null; baseline_median_seconds: number | null;
  candidate_median_seconds: number | null; observed_speedup_band: [number, number] | null; tool_calls: number; model_requests: number;
}
export type Investigation = {
  run_id: string; task: string; environment_label: string; revision: string; provider: string; model: string;
  workflow_status: string; termination_reason: string; historical: boolean; duration_seconds: number; outcome: Outcome;
  findings: { bottleneck: string; observations: string[]; hypotheses: Hypothesis[]; uncertainty: string; termination_reason: string } | null;
  demonstration?: DemonstrationInfo;
}
export type RunRef = { id: string; task: string; kind?: string }
export type Summary = { attempted: number; independently_verified: number; success_rate: number; geometric_mean_speedup: number; geometric_mean_denominator?: number }
export type Trace = {
  query: string; status: string; method: string; latency: { total_seconds: number }; models: Record<string, string>; provenance?: string;
  hits: { chunk: { id: string; path: string; start_line: number }; lexical_rank: number | null; dense_rank: number | null; hybrid_rank: number | null; reranked_rank: number | null }[]
}
export type Source = { path: string; start_line: number; source: string; truncated: boolean }
export type Probe = { scenario_id: string; attempted_action: string; policy: string; expected_outcome: string; actual_outcome: string; reason: string; protected_state_changed: boolean; evidence_ref: string }
export type SafetyEvidence = { simulated: Probe[]; real_denials: { task: string; run_id: string; events: Event[] }[] }
export type Usage = {
  sie: { requests: number; conservative_tokens: number; settled_usd: number; exposure_usd: number; unresolved: number };
  llm: { requests: number; settled_usd: number; exposure_usd: number; unresolved: number };
  ceilings: { sie_tokens: number; sie_usd: number; llm_usd: number; llm_per_run_usd?: number };
}
export type RetrievalEvaluation = {
  query_count: number; models: Record<string, { revision: string; dimensions: Record<string, number> }>;
  indexes: { task: string; chunks: number; cache_hits: number | null; cache_misses?: number }[];
  retrieval_store_bytes: number;
  evaluation: {
    averages: Record<string, { observed_metrics: { recall_at_5: number; recall_at_10: number; mrr_at_10: number } }>;
    comparisons: { id: string; lexical_beats_dense_mrr: boolean; rerank_mrr_delta: number }[];
    per_query: { id: string; method: string; metrics: { mrr_at_10: number; recall_at_10?: number } }[];
  };
}

export async function get<T>(path: string): Promise<T> {
  const response = await fetch(`/api/v1${path}`)
  if (!response.ok) throw new Error(response.status === 404 ? 'Evidence was not found' : 'Evidence is unavailable or invalid')
  return response.json() as Promise<T>
}

/** Every recorded event, following the API's pagination instead of assuming a size. */
export async function allEvents(runId: string): Promise<Event[]> {
  const events: Event[] = []
  let offset: number | null = 0
  while (offset !== null) {
    const page: { items: Event[]; next_offset: number | null } = await get(`/investigations/${runId}/timeline?offset=${offset}&limit=100`)
    events.push(...page.items)
    offset = page.next_offset ?? null
  }
  return events
}

/** "historical_evidence" on the public site, "local_operator" only on a local Studio server. */
export const useOperatingMode = () => useQuery({ queryKey: ['mode'], queryFn: async () => (await get<{ mode: string }>('/health')).mode, staleTime: Infinity })
export const useOverview = () => useQuery({ queryKey: ['overview'], queryFn: () => get<{ summary: Summary; tasks: Outcome[] }>('/overview') })
export const useRuns = () => useQuery({ queryKey: ['runs'], queryFn: () => get<{ items: RunRef[]; demonstrations?: RunRef[] }>('/investigations') })
export const useDemonstrations = () => useQuery({ queryKey: ['demonstrations'], queryFn: () => get<{ items: Demonstration[] }>('/demonstrations') })
export const useRun = (runId: string) => useQuery({ queryKey: ['investigation', runId], queryFn: () => get<Investigation>(`/investigations/${runId}`) })
export const useTimeline = (runId: string) => useQuery({ queryKey: ['timeline', runId], queryFn: () => allEvents(runId), enabled: !!runId })
export const useCandidates = (runId: string) => useQuery({ queryKey: ['candidates', runId], queryFn: () => get<{ items: CandidateSummary[] }>(`/investigations/${runId}/candidates`), enabled: !!runId })
export const useCandidate = (runId: string, id: number | null) => useQuery({ queryKey: ['candidate', runId, id], queryFn: () => get<Candidate>(`/investigations/${runId}/candidates/${id}`), enabled: id !== null })
/** Every candidate's full record, fetched ahead of time. Callers decide when to show each one. */
export const useCandidateDetails = (runId: string, ids: number[]) => useQueries({
  queries: ids.map(id => ({ queryKey: ['candidate', runId, id], queryFn: () => get<Candidate>(`/investigations/${runId}/candidates/${id}`) })),
})
export type Edge = { caller_id: string; callee_id: string; caller_name: string; callee_name: string; total_calls: number }
export const useProfile = (runId: string, sort: 'self' | 'cumulative' = 'self', limit = 8) => useQuery({ queryKey: ['profile', runId, sort, limit], queryFn: () => get<{ items: ProfileFunction[]; edges: Edge[]; total: number; truncated: boolean; total_profile_seconds: number }>(`/investigations/${runId}/profile?sort=${sort}&limit=${limit}`) })
export const useRunRetrieval = (runId: string) => useQuery({ queryKey: ['retrieval', runId], queryFn: () => get<{ traces: Trace[] }>(`/investigations/${runId}/retrieval`) })
export const useSource = (runId: string, id: string | null) => useQuery({ queryKey: ['source', runId, id], queryFn: () => get<Source>(`/investigations/${runId}/sources/${id}`), enabled: !!id, retry: false })
export const useSafety = () => useQuery({ queryKey: ['safety'], queryFn: () => get<SafetyEvidence>('/safety') })
export const useUsage = () => useQuery({ queryKey: ['usage'], queryFn: () => get<Usage>('/usage') })
export const useRetrievalEvaluation = () => useQuery({ queryKey: ['sie-evaluation'], queryFn: () => get<RetrievalEvaluation>('/retrieval/evaluation') })
