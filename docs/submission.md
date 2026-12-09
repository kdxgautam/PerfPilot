# Submission materials

The [official Infer-a-Thon problem statement](https://docs.google.com/document/d/1WWQrRUKV_aTIXQmEFK6JAyJlaMu_EO0FhKWhgwlS-L8/edit?usp=drivesdk) sets the Track 2 requirements and December 7, 2026 deadline.

## Links

- **Repository:** <https://github.com/kdxgautam/PerfPilot>
- **Live Dashboard:** <https://perfpilot-evidence-620483789265.asia-south1.run.app/>
- **Demo Video:** <https://drive.google.com/file/d/167lqCnS36zlpYyjoqu2-arPn5NMb6d47/view>
- **Presentation:** <https://docs.google.com/presentation/d/1_3oR7t5N9x8glFvBLQ4ekKcMZMwxdWK8/edit>
- **Original M14 video:** <https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view>

The repository is public and the read-only viewer is deployed at the dashboard link above. The original 4-minute [M14 video](https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view) shows a live autonomous CLI run of `sympy__sympy-26063`, a separate repeat investigation that recorded a 1.924× independently verified speedup (6.22 s → 3.23 s median workload time), 457 passing correctness tests, 24 tool calls, 8 model requests, $0.147 total recorded inference cost (including the estimated LLM cost) and zero new source embeddings. The fixture clip renders the actual event trace from a new offline run with scripted model responses.

Since that video, the dashboard serves the versioned `demo/evidence-m19/` bundle (Cloud Run revision `00007-qed`). It features the M19 Stage 1 run, the strongest result audited after the evaluation: on `sympy__sympy-26063`, DeepSeek V4.1 Flash with high reasoning, served by Superlinked SIE Serverless, ran the whole workflow with SIE retrieval. The host confirmed **2.106×** against a fresh baseline (6.159 s → 2.924 s; band 2.007–2.219×), with 457 tests passing, 307 differential cases matching the original, 655 upstream tests and 28 doctests passing, and **$0.06941** total recorded inference. Like the M14 repeat, it is a separate demonstration and not a fourth evaluation task. Dashboard captures are in [`docs/assets/m19/`](assets/m19/).

## Requirement-to-evidence checklist

| Official requirement | Release evidence | Status for M12A |
| --- | --- | --- |
| README starts with Workflow, Input, Action, Proof | First four README lines | Done |
| Public repository and MIT or Apache 2.0 license | Public `kdxgautam/PerfPilot`; root MIT `LICENSE` | Done |
| Exact Superlinked republication sentence | Last README paragraph | Done |
| Real engineering work on a 50,000+ line repository | Three specified SymPy revisions; the 26063 index covers 793 files and reaches at least 473,956 source lines through the last indexed definitions | Evidence available; not general repository support |
| SIE used for a supporting capability | Qwen3 embeddings and reranking in code discovery; twelve-query frozen ablation | Demonstrated |
| Superlinked generation (beyond retrieval) | M19 Stage 1: DeepSeek V4.1 Flash high on SIE Serverless for both model roles, under a pinned model contract and the combined Superlinked ceiling; 2.106× independently verified | Demonstrated in one run; shown on the dashboard |
| Agent acts through tools and checks its work | Search/source tools, isolated patch verification, correctness tests and fresh confirmation | Demonstrated |
| Controlled actions, human approval and action log | Protected paths, bounded tool/model budgets, retained event logs; no host patch application | Demonstrated within stated limits |
| Demo shows three real cases and how each was checked | 26063 and 26710 verified; 24884 correct but performance inconclusive | Shown in the public dashboard and both demo videos |
| Demo shows a measured number | Two fresh speedups and four-way retrieval ablation | Prepared; retrieval and downstream speedups separated |
| Demo shows unsafe action blocked or uncertainty | Real 24884 duplicate denial; separate ten simulated probes | Prepared |

Submission links: the repository, live dashboard, demo video and presentation listed above.

## Submission copy

**One line:** PerfPilot is a bounded performance engineering agent that investigates real Python bottlenecks and accepts source optimizations only after independent correctness and speed verification.

**Short pitch:** PerfPilot connects runtime profiling, Superlinked SIE code discovery and a two-role agent workflow to propose targeted patches. A host-controlled verifier checks each candidate in isolated containers and confirms the exact accepted patch against a refreshed baseline. Across three real SymPy evaluations, it independently verified two optimizations, reaching 1.97× best speedup, and left one inconclusive result unaccepted. A later fully Superlinked-powered run, with generation and retrieval both on Superlinked, reached an audited 2.106× independently verified speedup on the same matrix-solve task.

**Problem:** Performance work requires finding the relevant code in a large repository, identifying a plausible mechanism and proving that a change is correct and measurably faster. A model's confidence alone is insufficient.

**Solution and architecture:** An approved benchmark specification fixes the revision, workload, tests, image, source scope and budgets. PerfPilot profiles an untouched baseline, retrieves anchored and related source through BM25, SIE embeddings, reciprocal rank fusion and SIE reranking, and asks two logical model roles to investigate and propose patches. Deterministic validation, correctness tests, timing policy and independent confirmation control acceptance. A read-only dashboard replays retained evidence; external patch application remains a human decision.

**Measured evidence:** Three real SymPy cases reached candidate verification. Two passed independent confirmation at 1.971× and 1.307×; their geometric mean is 1.605× across those two verified cases only. The third passed 1,925 correctness tests under a dependency-corrected environment but was performance-inconclusive and received no final confirmation. On twelve frozen code-discovery queries, SIE dense Recall@10 was 94.44% versus BM25's 37.50%. That ablation evaluates retrieval, not the cause of the benchmark speedups. Separately, a later live CLI repeat of `sympy__sympy-26063` recorded a 1.924× independently verified speedup (6.22 s → 3.23 s median workload time), 457 passing correctness tests, 24 tool calls, 8 model requests, $0.147 total recorded inference cost (including the estimated LLM cost) and zero new source embeddings; it is reported apart from the three-case results.

**Best results, by scope:** 1.971× is the best verified speedup in the original three-case evaluation. 2.106× is the strongest result audited afterwards: the M19 Stage 1 run of `sympy__sympy-26063` with DeepSeek V4.1 Flash high through Superlinked SIE Serverless and SIE retrieval, independently confirmed from a fresh baseline (6.159 s → 2.924 s; band 2.007–2.219×). It passed 457 protected tests; in a separate audit, all 307 differential cases matched the original and 655 upstream SymPy tests and 28 doctests passed on both versions. Total recorded inference was $0.06941. It is one stochastic run, and it does not change the three-case statistics or the unique-task count. Its patch is labeled with an `eliminate` hypothesis but implements a single name traversal and a scalar indexing fast path, so the elimination hypothesis was not implemented. Other later results are reported with their status: a 2.569× candidate was independently confirmed but is **not semantically equivalent** (two differential cases differ, which the protected tests do not cover), and an earlier ~148× measurement is **unverified** and claimed as no speedup.

**Safety and limitations:** Agents cannot access arbitrary shell or filesystem tools or change protected tests and workload configuration. Ten simulated adversarial probes preserved protected state; a real duplicate patch was denied. The controlled live fixture remains inconclusive. The Docker runner is not a hostile-code sandbox. Live autonomous optimization runs from the CLI for `sympy__sympy-26063` only, with a single-use operator authorization. Arbitrary repository onboarding, launching runs from the dashboard and automatic host patch application are not supported.

**Long description:** PerfPilot performs a specific engineering job from runtime evidence through a verified patch proposal. It combines baseline-only profiling with an AST source index, exact symbol lookup, lexical search, Superlinked SIE embeddings and reranking. A bounded single workflow lets investigation and optimization roles choose source evidence and propose candidates while host code controls budgets, path policy, diff validation, correctness and measurement. The result is an auditable series of attempts, including failures and uncertainty. The portable dashboard shows actual source excerpts, generated diffs, retrieval traces, measured samples, safety denials and cumulative usage without starting a model or Docker. The three-case evaluation yielded two independently verified optimizations and one inconclusive candidate; the latter is reported under its approved NumPy-corrected environment. No candidate was automatically applied to the host repository. Generation can also run on Superlinked: a later DeepSeek V4.1 Flash run with an opt-in, host-computed caller-chain investigation policy produced the audited 2.106× result, reported separately from the evaluation.

## Demo video

The current [demo video](https://drive.google.com/file/d/167lqCnS36zlpYyjoqu2-arPn5NMb6d47/view) runs 3:12 at 1080p, with narration and captions. It features the fully Superlinked-powered M19 Stage 1 run (`a37e969c`). That run has no screen recording, so its terminal scenes show lines of the committed CLI transcript verbatim, labeled "Recorded transcript of run a37e969c · not a screen capture", with the real time span each covers. Dashboard scenes are captures of the deployed revision `00007-qed`. Every figure was checked against `demo/evidence-m19` and the M19 evidence files.

1. **Problem (0:00).** Finding the real bottleneck, changing it safely and proving the speedup.
2. **Authorization (0:16).** DeepSeek V4.1 Flash high on Superlinked SIE Serverless for both roles, SIE retrieval, and the single-use limits ($2 model spend, zero new embeddings).
3. **Baseline and profile (0:40).** 457 tests and a 6.18 s median; matrix element access is the hottest function.
4. **Investigation (0:54).** M19 caller-chain analysis, SIE searches including a caller-context query, call-context tools and three hypotheses with advisory self-reviews.
5. **Patch (1:22).** The first patch is refused as malformed; the second validates. The accepted diff.
6. **Verification (1:39).** 2.160× initially, then independent confirmation from a fresh baseline: 6.16 s → 2.92 s, **2.106×**, band 2.007–2.219×.
7. **Audit and limits (2:11).** 307 differential cases identical, 655 upstream tests and 28 doctests; the hypothesis-to-patch alignment limitation; related results with their status; $0.069 total recorded inference; nothing applied to the repository.
8. **Evaluation and SIE (2:37).** The separate three-task evaluation (2 of 3 verified, 1.971× and 1.307×, one inconclusive) and SIE Recall@10 of 94.44% against 37.50% for BM25.

The [presentation](https://docs.google.com/presentation/d/1_3oR7t5N9x8glFvBLQ4ekKcMZMwxdWK8/edit) summarizes the same material.

### Original M14 video

The [original demo video](https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view) runs about 4 minutes at 1080p, with narration and subtitles. Long waits in the terminal recording are sped up, and each terminal shot is labeled with its real speed. All numbers were checked against the committed evidence bundle.

1. **Problem (0:00).** Finding the real bottleneck, changing it safely and proving the speedup.
2. **CLI (0:25).** The interactive menu, live autonomous optimization and the single-use authorization with its cost limits.
3. **Investigation (0:51).** Baseline (457 tests, 6.23 s median), profile, Superlinked SIE searches, tool calls and the agent's hypotheses.
4. **Patch (1:40).** Host validation and the exact generated diff.
5. **Verification (1:57).** Initial verification at 1.976×, then the independent confirmation from a fresh baseline.
6. **Result (2:20).** 6.22 s to 3.23 s, a 1.924× verified speedup, 8 model requests and $0.147 of recorded inference. The patch was not applied.
7. **Dashboard (2:44).** Overview, investigation pages, the runtime profile, the three benchmark cases, the SIE evaluation and safety evidence.

The [original presentation](https://docs.google.com/presentation/d/1PN9mmdo2j-n6s-XvE43wy_YifGUJHjeP/edit) accompanied it. The current video follows the [M19 video plan](video-plan-m19.md).
