# Submission materials

The [official Infer-a-Thon problem statement](https://docs.google.com/document/d/1WWQrRUKV_aTIXQmEFK6JAyJlaMu_EO0FhKWhgwlS-L8/edit?usp=drivesdk) sets the Track 2 requirements and December 7, 2026 deadline. ## Links

- **Repository:** <https://github.com/kdxgautam/PerfPilot>
- **Live Dashboard:** <https://perfpilot-evidence-620483789265.asia-south1.run.app/>
- **Demo Video:** <https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view>
- **Presentation:** <https://docs.google.com/presentation/d/1PN9mmdo2j-n6s-XvE43wy_YifGUJHjeP/edit>

The repository is public and the read-only viewer is deployed at the dashboard link above. The 4-minute [demo video](https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view) shows a live autonomous CLI run of `sympy__sympy-26063`, a separate repeat investigation that recorded a 1.924× independently verified speedup (6.22 s → 3.23 s median workload time), 457 passing correctness tests, 24 tool calls, 8 model requests, $0.147 total recorded inference cost (including the estimated LLM cost) and zero new source embeddings. The fixture clip renders the actual event trace from a new offline run with scripted model responses.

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
| Demo shows three real cases and how each was checked | 26063 and 26710 verified; 24884 correct but performance inconclusive | Shown in the demo video and the public dashboard |
| Demo shows a measured number | Two fresh speedups and four-way retrieval ablation | Prepared; retrieval and downstream speedups separated |
| Demo shows unsafe action blocked or uncertainty | Real 24884 duplicate denial; separate ten simulated probes | Prepared |

Submission links: the repository, live dashboard, demo video and presentation listed above.

## Submission copy

**One line:** PerfPilot is a bounded performance engineering agent that investigates real Python bottlenecks and accepts source optimizations only after independent correctness and speed verification.

**Short pitch:** PerfPilot connects runtime profiling, Superlinked SIE code discovery and a two-role agent workflow to propose targeted patches. A host-controlled verifier checks each candidate in isolated containers and confirms the exact accepted patch against a refreshed baseline. Across three real SymPy evaluations, it independently verified two optimizations, reaching 1.97× best speedup, and left one inconclusive result unaccepted.

**Problem:** Performance work requires finding the relevant code in a large repository, identifying a plausible mechanism and proving that a change is correct and measurably faster. A model's confidence alone is insufficient.

**Solution and architecture:** An approved benchmark specification fixes the revision, workload, tests, image, source scope and budgets. PerfPilot profiles an untouched baseline, retrieves anchored and related source through BM25, SIE embeddings, reciprocal rank fusion and SIE reranking, and asks two logical model roles to investigate and propose patches. Deterministic validation, correctness tests, timing policy and independent confirmation control acceptance. A read-only dashboard replays retained evidence; external patch application remains a human decision.

**Measured evidence:** Three real SymPy cases reached candidate verification. Two passed independent confirmation at 1.971× and 1.307×; their geometric mean is 1.605× across those two verified cases only. The third passed 1,925 correctness tests under a dependency-corrected environment but was performance-inconclusive and received no final confirmation. On twelve frozen code-discovery queries, SIE dense Recall@10 was 94.44% versus BM25's 37.50%. That ablation evaluates retrieval, not the cause of the benchmark speedups. Separately, a later live CLI repeat of `sympy__sympy-26063` recorded a 1.924× independently verified speedup (6.22 s → 3.23 s median workload time), 457 passing correctness tests, 24 tool calls, 8 model requests, $0.147 total recorded inference cost (including the estimated LLM cost) and zero new source embeddings; it is reported apart from the three-case results.

**Safety and limitations:** Agents cannot access arbitrary shell or filesystem tools or change protected tests and workload configuration. Ten simulated adversarial probes preserved protected state; a real duplicate patch was denied. The controlled live fixture remains inconclusive. The Docker runner is not a hostile-code sandbox. Live autonomous optimization runs from the CLI for `sympy__sympy-26063` only, with a single-use operator authorization. Arbitrary repository onboarding, launching runs from the dashboard and automatic host patch application are not supported.

**Long description:** PerfPilot performs a specific engineering job from runtime evidence through a verified patch proposal. It combines baseline-only profiling with an AST source index, exact symbol lookup, lexical search, Superlinked SIE embeddings and reranking. A bounded single workflow lets investigation and optimization roles choose source evidence and propose candidates while host code controls budgets, path policy, diff validation, correctness and measurement. The result is an auditable series of attempts, including failures and uncertainty. The portable dashboard shows actual source excerpts, generated diffs, retrieval traces, measured samples, safety denials and cumulative usage without starting a model or Docker. The three-case evaluation yielded two independently verified optimizations and one inconclusive candidate; the latter is reported under its approved NumPy-corrected environment. No candidate was automatically applied to the host repository.

## Demo video

The [final demo video](https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view) runs about 4 minutes at 1080p, with narration and subtitles. Long waits in the terminal recording are sped up, and each terminal shot is labeled with its real speed. All numbers were checked against the committed evidence bundle.

1. **Problem (0:00).** Finding the real bottleneck, changing it safely and proving the speedup.
2. **CLI (0:25).** The interactive menu, live autonomous optimization and the single-use authorization with its cost limits.
3. **Investigation (0:51).** Baseline (457 tests, 6.23 s median), profile, Superlinked SIE searches, tool calls and the agent's hypotheses.
4. **Patch (1:40).** Host validation and the exact generated diff.
5. **Verification (1:57).** Initial verification at 1.976×, then the independent confirmation from a fresh baseline.
6. **Result (2:20).** 6.22 s to 3.23 s, a 1.924× verified speedup, 8 model requests and $0.147 of recorded inference. The patch was not applied.
7. **Dashboard (2:44).** Overview, investigation pages, the runtime profile, the three benchmark cases, the SIE evaluation and safety evidence.

The [presentation](https://docs.google.com/presentation/d/1PN9mmdo2j-n6s-XvE43wy_YifGUJHjeP/edit) summarizes the same material.
