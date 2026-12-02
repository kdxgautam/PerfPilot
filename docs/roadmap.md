# Approved roadmap

Updated December 2, 2026. Hackathon deadline: December 7, 2026.

| Milestone | Outcome | Review gate |
| --- | --- | --- |
| M0 | Feasibility validation with SWE-fficiency | Substantially completed before this repository was initialized |
| M1 | Deterministic asynchronous repository execution | Unit tests, Docker fixture tests, and real SymPy smoke test must pass; then user review |
| M2 | Benchmarking and correctness engine | Implemented and validated: 169 tests passed; awaiting user review |
| M3 and later | Further autonomous performance engineering capabilities | Not authorized until M2 review; detailed scope to be agreed |

PerfPilot's principle is: **LLMs propose changes; deterministic execution and
verification determine whether those changes are acceptable.**

The earlier SymPy reference speedups belong to human reference patches, not to
PerfPilot. M1 validates execution and isolation, not optimization effectiveness.

Milestone decisions, progress, evidence, and limitations are maintained in
`docs/milestones/M1.md` and `docs/milestones/M2.md`. Generated run artifacts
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
