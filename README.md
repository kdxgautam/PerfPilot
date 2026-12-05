Workflow: Performance engineers profile Python code, locate hot paths, propose changes, and rerun tests and benchmarks by hand.<br>
Input: An operator-approved repository snapshot, reproducible workload, covering tests, and execution and inference budgets.<br>
Action: PerfPilot investigates runtime evidence, retrieves source with Superlinked SIE, and proposes bounded source patches for isolated verification and human review.<br>
Proof: Three real SymPy evaluations reached candidate verification; two optimizations passed independent confirmation, while the third was inconclusive and was not accepted.

# PerfPilot

PerfPilot is a bounded autonomous performance engineering agent for approved Python benchmarks. Its two model roles investigate a bottleneck and propose patches; deterministic code checks, correctness tests, performance measurements, and a fresh final confirmation decide whether a candidate is accepted. No candidate is applied to the host repository automatically.

| Recorded result | Evidence |
| --- | --- |
| Real autonomous engineering evaluations | **3** SymPy cases |
| Independently verified optimizations | **2 of 3** intended cases |
| Best verified speedup | **1.97×** on `sympy__sympy-26063` |
| Source discovery Recall@10 | **37.50% BM25 → 94.44% dense SIE**, across 12 frozen queries |
| Product validation | **326 passing tests** at M12A: 290 unit, 33 Docker integration, 3 frontend (up from **324** at M11) |

The retrieval comparison measures code discovery on a frozen query set. It does **not** establish that SIE alone caused the downstream benchmark speedups. The four-way ablation, including lexical wins and ranking regressions, is in the [evaluation report](docs/evaluation.md).

## What the agent does

1. The operator fixes the benchmark revision, Docker image, workload, tests, protected paths, budgets, and approved source scope.
2. PerfPilot establishes a correctness and timing baseline, profiles it, and builds an AST-aware source index. BM25, SIE embeddings, reciprocal rank fusion, and SIE reranking support code discovery; exact source lookup keeps runtime identities anchored.
3. One LangGraph workflow lets an investigation role form evidence-linked hypotheses and an optimization role propose up to three patches. The host validates tool arguments and diffs and blocks prohibited operations.
4. Each candidate is checked in a fresh container. Acceptance requires correctness, stable measurements, a conservative observed speedup band above the 1.05× minimum, and independent confirmation of the exact patch against a refreshed baseline. Rejection feedback may return to investigation or candidate generation.
5. The result and complete verdict remain available for human review. External application is a separate decision.

See the [architecture diagram](docs/architecture.md), [measurement and case results](docs/evaluation.md), and [reproduction guide](docs/reproduction.md).

## Real benchmark outcomes

| Case | Environment | Correctness | Performance verdict |
| --- | --- | ---: | --- |
| `sympy__sympy-26063` — symbolic matrix solve | Official image | 457 passing tests | **1.971×**, independently verified; 49.28% runtime reduction |
| `sympy__sympy-26710` — prime counting | Official image | 12 passing tests | **1.307×**, independently verified; 23.48% runtime reduction |
| `sympy__sympy-24884` — assumptions inference | **Dependency-corrected NumPy 1.26.4** image | 1,925 passing tests | **1.049× initial point estimate only**; observed band 0.978–1.142× crosses the threshold, so **inconclusive**. No independent confirmation. |

The geometric mean is **1.605× across the two independently verified cases only**. The third case remains in the denominator for the **2/3** real-task success rate. Its original official image failed the untouched baseline; the corrected evaluation is labeled separately. A controlled live fixture also remains inconclusive. No historical reference solution was used as a PerfPilot result.

## Explore the historical evidence offline

The read-only dashboard is also available at [the public historical viewer](https://perfpilot-evidence-620483789265.asia-south1.run.app). It serves the same sanitized bundle and does not start benchmarks, providers or the optimization workflow.

The repository includes a sanitized, hashed [demo bundle](demo/evidence/). Historical replay starts no benchmark, Docker container, or paid inference request. After the first dependency installation, browsing needs no network access or credentials.

Prerequisites: Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js 24, and pnpm 10.

```sh
uv sync --locked
uv run python examples/dashboard_demo.py serve --bundle demo/evidence
```

In a second terminal:

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

Open [http://127.0.0.1:5173](http://127.0.0.1:5173). The API listens on `127.0.0.1:8000`; Vite proxies `/api` to it. Inspect the three investigations, runtime profiles, attributed retrieval traces, actual generated diffs, separate initial and final verification, SIE evaluation, ten simulated safety probes, one observed duplicate-candidate denial, and cumulative usage. The bundle is a historical snapshot, not a live optimization session. See [demo provenance](demo/README.md), [reproduction instructions](docs/reproduction.md) and [deployment preparation](docs/deployment.md).

Actual release-bundle captures: [overview](docs/assets/overview.png), [generated candidate diff](docs/assets/candidate-diff.png), [independent final verification](docs/assets/final-verification.png), and [SIE evaluation](docs/assets/sie-evaluation.png).

![PerfPilot historical overview with two verified cases and one inconclusive case](docs/assets/overview.png)

## Safety and limits

Agents receive bounded search and source tools, not an arbitrary shell or filesystem. Candidate patches can change approved existing source files only inside isolated evaluation environments. Tests, trusted workload configuration, evaluation resources, and host repository files are protected. Model findings are labeled as model generated; host workflow state supplies authoritative verdicts and termination reasons. Ten simulated adversarial probes exercised specific denials, and the 24884 run recorded a real duplicate-patch denial. These controls do not establish comprehensive malicious-code or prompt-injection resistance. The Docker runner is not a public hostile-code sandbox.

Current scope is the approved SymPy benchmarks and controlled fixture, not arbitrary repository onboarding or production deployment. Live workflow launch in the dashboard is deferred. New source transmission, inference spending, external patch application, public deployment, and submission require separate operator decisions.

## Repository guide

- `src/perfpilot/`: execution, benchmarking, profiling, retrieval, agents, evidence evaluation, and read-only API.
- `frontend/`: React investigation workspace.
- `demo/evidence/`: portable recorded evidence with manifest hashes and SymPy license.
- `tests/`: unit and Docker integration suites.
- `docs/`: [architecture](docs/architecture.md), [evaluation](docs/evaluation.md), [reproduction](docs/reproduction.md), [submission materials](docs/submission.md), [roadmap](docs/roadmap.md), and milestone evidence.

PerfPilot is [MIT licensed](LICENSE). Exported SymPy excerpts and generated diffs are accompanied by the [SymPy license](demo/evidence/SYMPY-LICENSE.txt) and [third-party notices](THIRD_PARTY_NOTICES.md).

Superlinked has permission to republish this project as an example.
