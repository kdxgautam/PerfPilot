# Submission materials

The [official Infer-a-Thon problem statement](https://docs.google.com/document/d/1WWQrRUKV_aTIXQmEFK6JAyJlaMu_EO0FhKWhgwlS-L8/edit?usp=drivesdk) sets the Track 2 requirements and December 7, 2026 deadline. The repository is public and the read-only viewer is deployed at <https://perfpilot-evidence-620483789265.asia-south1.run.app>. The demo recordings are kept locally outside the repository; none has been uploaded or submitted. They include a live autonomous CLI run of `sympy__sympy-26063`, a separate repeat investigation that recorded a 1.924× independently verified speedup (6.22 s → 3.23 s median workload time), 457 passing correctness tests, 24 tool calls, 8 model requests, $0.147 total recorded inference cost (including the estimated LLM cost) and zero new source embeddings. The fixture clip renders the actual event trace from a new offline run with scripted model responses.

## Requirement-to-evidence checklist

| Official requirement | Release evidence | Status for M12A |
| --- | --- | --- |
| README starts with Workflow, Input, Action, Proof | First four README lines | Done |
| Public repository and MIT or Apache 2.0 license | Public `kdxgautam/PerfPilot`; root MIT `LICENSE` | Done |
| Exact Superlinked republication sentence | Last README paragraph | Done |
| Real engineering work on a 50,000+ line repository | Three specified SymPy revisions; the 26063 index covers 793 files and reaches at least 473,956 source lines through the last indexed definitions | Evidence available; not general repository support |
| SIE used for a supporting capability | Qwen3 embeddings and reranking in code discovery; twelve-query frozen ablation | Demonstrated |
| Agent acts through tools and checks its work | Search/source tools, isolated patch verification, correctness tests and fresh confirmation | Demonstrated |
| Controlled actions, human approval and action log | Protected paths, bounded tool/model budgets, retained event logs; no host patch application | Demonstrated within stated limits |
| Demo shows three real cases and how each was checked | 26063 and 26710 verified; 24884 correct but performance inconclusive | Historical playback live; local video created |
| Demo shows a measured number | Two fresh speedups and four-way retrieval ablation | Prepared; retrieval and downstream speedups separated |
| Demo shows unsafe action blocked or uncertainty | Real 24884 duplicate denial; separate ten simulated probes | Prepared |

Remaining before submitting: review and upload the demo video, then submit the repository URL, live viewer URL and video link through the official form.

## Submission copy

**One line:** PerfPilot is a bounded performance engineering agent that investigates real Python bottlenecks and accepts source optimizations only after independent correctness and speed verification.

**Short pitch:** PerfPilot connects runtime profiling, Superlinked SIE code discovery and a two-role agent workflow to propose targeted patches. A host-controlled verifier checks each candidate in isolated containers and confirms the exact accepted patch against a refreshed baseline. Across three real SymPy evaluations, it independently verified two optimizations, reaching 1.97× best speedup, and left one inconclusive result unaccepted.

**Problem:** Performance work requires finding the relevant code in a large repository, identifying a plausible mechanism and proving that a change is correct and measurably faster. A model's confidence alone is insufficient.

**Solution and architecture:** An approved benchmark specification fixes the revision, workload, tests, image, source scope and budgets. PerfPilot profiles an untouched baseline, retrieves anchored and related source through BM25, SIE embeddings, reciprocal rank fusion and SIE reranking, and asks two logical model roles to investigate and propose patches. Deterministic validation, correctness tests, timing policy and independent confirmation control acceptance. A read-only dashboard replays retained evidence; external patch application remains a human decision.

**Measured evidence:** Three real SymPy cases reached candidate verification. Two passed independent confirmation at 1.971× and 1.307×; their geometric mean is 1.605× across those two verified cases only. The third passed 1,925 correctness tests under a dependency-corrected environment but was performance-inconclusive and received no final confirmation. On twelve frozen code-discovery queries, SIE dense Recall@10 was 94.44% versus BM25's 37.50%. That ablation evaluates retrieval, not the cause of the benchmark speedups. Separately, a later live CLI repeat of `sympy__sympy-26063` recorded a 1.924× independently verified speedup (6.22 s → 3.23 s median workload time), 457 passing correctness tests, 24 tool calls, 8 model requests, $0.147 total recorded inference cost (including the estimated LLM cost) and zero new source embeddings; it is reported apart from the three-case results.

**Safety and limitations:** Agents cannot access arbitrary shell or filesystem tools or change protected tests and workload configuration. Ten simulated adversarial probes preserved protected state; a real duplicate patch was denied. The controlled live fixture remains inconclusive. The Docker runner is not a hostile-code sandbox. The release supports three approved SymPy tasks and a historical offline demo; arbitrary repository onboarding, live dashboard launch and automatic host patch application are deferred.

**Long description:** PerfPilot performs a specific engineering job from runtime evidence through a verified patch proposal. It combines baseline-only profiling with an AST source index, exact symbol lookup, lexical search, Superlinked SIE embeddings and reranking. A bounded single workflow lets investigation and optimization roles choose source evidence and propose candidates while host code controls budgets, path policy, diff validation, correctness and measurement. The result is an auditable series of attempts, including failures and uncertainty. The portable dashboard shows actual source excerpts, generated diffs, retrieval traces, measured samples, safety denials and cumulative usage without starting a model or Docker. The three-case evaluation yielded two independently verified optimizations and one inconclusive candidate; the latter is reported under its approved NumPy-corrected environment. No candidate was automatically applied to the host repository.

## Demo video script

> This script describes the earlier M11 dashboard (five pages, timeline playback, Usage page) and the existing 2:25 recording. The M14.1 dashboard has four sections; revise the script during video production.

The current video runs 2:25, assembled from audited [public viewer](https://perfpilot-evidence-620483789265.asia-south1.run.app) captures with Gnani narration. Every number below appears on screen; the outline's original three-minute timestamps are approximate.

1. **Problem (0:00–0:20), Overview page.** Performance work needs three things: finding the slow code in a large repository, a plausible fix, and proof that the fix is correct and faster. A model's confidence is not proof. PerfPilot accepts a patch only after host-controlled verification.
2. **Results (0:20–0:45), Overview.** Three real SymPy tasks. Two independently verified: 1.971× and 1.307×, a 1.605× geometric mean over those two. The third is shown as inconclusive, because its range crossed the 1.05× threshold.
3. **One case end to end (0:45–1:45), Investigations → #26063.**
   - Runtime profile: the hot functions the agent started from.
   - Retrieval: source chunks found through SIE embeddings and reranking.
   - Candidate diff: the actual generated patch.
   - Timeline replay: step through tool calls; the first candidate failed and the second passed.
   - Initial versus final verification: 457 tests passing, then a fresh rerun of the exact patch against a refreshed baseline, 5.987 s → 3.037 s.
4. **Honest uncertainty (1:45–2:10), Investigations → #24884.** 1,925 tests passed, point estimate 1.049×, observed range 0.978–1.142×. Not accepted, no final confirmation, and the corrected NumPy environment is labeled.
5. **SIE (2:10–2:35), SIE evaluation page.** Twelve frozen discovery queries: Recall@10 rises from 37.5% with BM25 to 94.4% with SIE. This measures code discovery, not the cause of the speedups.
6. **Safety (2:35–2:55), Safety page.** Ten simulated probes blocked with protected state unchanged, plus one real duplicate patch denied during the 24884 run. No patch is ever applied to the host repository.
7. **Close (2:55–3:00), Usage page.** $1.64 of recorded charges for the whole evaluation. Browsing the viewer makes no model calls and starts no containers.
