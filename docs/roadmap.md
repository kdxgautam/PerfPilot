# Approved roadmap

Updated December 3, 2026. Hackathon deadline: December 7, 2026.

| Milestone | Outcome | Review gate |
| --- | --- | --- |
| M0 | Feasibility validation with SWE-fficiency | Substantially completed before this repository was initialized |
| M1 | Deterministic asynchronous repository execution | Unit tests, Docker fixture tests, and real SymPy smoke test must pass; then user review |
| M2 | Benchmarking and correctness engine | Reviewed and approved; 169 product tests passed |
| M3 | Baseline performance profiling | Reviewed and approved; 229 tests passed, real SymPy profile validated |
| M4 | SIE-powered source retrieval | Reviewed and approved; 284 tests passed, full SymPy index and live retrieval validated |
| M5–M7 | Autonomous optimization workflow | Software provisionally approved; fresh SymPy optimization accepted, fixture validation remains inconclusive |

PerfPilot's principle is: **LLMs propose changes; deterministic execution and
verification determine whether those changes are acceptable.**

The earlier SymPy reference speedups belong to human reference patches, not to
PerfPilot. M1 validates execution and isolation, not optimization effectiveness.

Milestone decisions, progress, evidence, and limitations are maintained in
`docs/milestones/M1.md`, `docs/milestones/M2.md`, `docs/milestones/M3.md`, and `docs/milestones/M4.md`. Generated run artifacts
are excluded from Git. SIE/retrieval, LLM integration,
optimization generation, profiling,
regression evaluation, deployment, APIs, databases, and frontend work are outside M1.

Only `sympy__sympy-26063` is authorized for benchmark download now. Preserve both
its original and prepared images. No other benchmark-image downloads or full
SWE-fficiency evaluations are authorized by this milestone.

M2 uses fresh containers, structured pytest evidence, median-based timing, a
conservative observed speedup band, and a lightweight baseline cache. Trusted
verification configuration stays operator-controlled. README documents the
operating protocol; the M2 report records measurements and acceptance evidence.

M3 profiles trusted baseline callables with cProfile, retaining complete identities,
source classifications, bounded caller/callee context and explicit truncation. It
uses M2's execution lease but never updates its measurements, cache or verdicts.

M4 safely exports the reviewed public source corpus, resolves AST identities, and
combines BM25, SIE dense retrieval, RRF and SIE reranking. SQLite/NumPy storage,
a cumulative $5 API ceiling, resumable batches, frozen four-way evaluation and
bounded runtime-guided context are approved. Evaluation-only resources remain
operator-controlled. Only the cached SymPy benchmark and public fixtures are in scope.

M8–M9 implementation and the authorized live evaluation are complete. The 26063 and 26710 runs are independently verified. Task 24884 reached autonomous candidate verification under a NumPy 1.26.4 dependency-corrected image, but its measured speedup was inconclusive and its duplicate revision was denied; no final optimization was verified. Its original official-image baseline failure remains preserved. The real-task outcome is two independently verified optimizations out of three intended cases. The controlled fixture remains inconclusive; details are in `docs/milestones/M8-M9.md`.

M9 closure fixes termination provenance and validates preserved evidence without further live runs. M10 remains deferred.

M11 adds a local, read-only investigation workspace over sanitized M4–M9 evidence. Its API and frontend present the three historical runs, actual diffs and verification records, SIE evaluation, safety probes and cumulative usage. Historical playback never launches a model or benchmark. General onboarding, live workflow launch and M12 remain deferred; see `docs/milestones/M11.md`.
