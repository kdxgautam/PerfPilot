# Approved roadmap

Updated December 1, 2026. Hackathon deadline: December 7, 2026.

| Milestone | Outcome | Review gate |
| --- | --- | --- |
| M0 | Feasibility validation with SWE-fficiency | Substantially completed before this repository was initialized |
| M1 | Deterministic asynchronous repository execution | Unit tests, Docker fixture tests, and real SymPy smoke test must pass; then user review |
| M2 and later | Further autonomous performance engineering capabilities | Not authorized until M1 review; detailed scope to be agreed |

PerfPilot's principle is: **LLMs propose changes; deterministic execution and
verification determine whether those changes are acceptable.**

The earlier SymPy reference speedups belong to human reference patches, not to
PerfPilot. M1 validates execution and isolation, not optimization effectiveness.

M1 decisions, progress, evidence, and limitations are maintained locally in
`docs/milestones/M1.md`, which is excluded from Git. SIE/retrieval, LLM integration,
optimization generation, profiling,
regression evaluation, deployment, APIs, databases, and frontend work are outside M1.

Only `sympy__sympy-26063` is authorized for benchmark download now. Preserve both
its original and prepared images. No other benchmark-image downloads or full
SWE-fficiency evaluations are authorized by this milestone.
