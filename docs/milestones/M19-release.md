# M19 release readiness summary

Branch `m19-root-cause-investigation` (from M18 `0be0eff`). Not pushed, merged or deployed.
`main`, the dashboard and the deployment are unchanged.

## Verified result

DeepSeek V4.1 Flash high, a Superlinked model, ran the whole workflow on SymPy 26063 under
`investigation_policy="m19"` (Stage 1). The host accepted its candidate and **independently
confirmed it at 2.106×** (band 2.007–2.219×) against a fresh baseline, with all 457 tests passing
both times. Retrieval used Superlinked SIE (cached embeddings and reranking). This is the first
verified real-repository optimization from a fully Superlinked-powered workflow in PerfPilot.

Limitations:
- **Single runs.** Stage 1 and one matched pair are too few to compare policies. In the pair
  both policies produced confirmed speedups (M18 2.569×, M19 1.881×), so **no M19 superiority is
  shown**.
- **The accepted patches are traversal and indexing optimizations.** Stage 1's patch is labeled
  with the `eliminate` hypothesis H1 but implements H2 (one name traversal) and H3 (a scalar fast
  path). The elimination hypothesis was not implemented, and no accepted patch skips the name scan
  the way M18's unverified E4 candidate did.
- **Correctness evidence:** the protected 457-test suite (twice per accepted patch), plus a
  diagnostic differential audit of the Stage 1 patch: 307 cases identical, and 655 additional
  SymPy tests identical on both sides. The M18-arm patch of the pair differs on non-`Basic` input
  (it no longer raises `AttributeError`). It was accepted by the host, but it is not audited as
  equivalent.
- **Tool history:** M19's larger tool views exhausted the unchanged 48 KiB tool history in the
  pair's M19 run. The exhaustion was explicit and bounded, but it limits evidence gathering.
- **Scope:** measurements come from one laptop, on AC power with the `performance` governor and
  desktop applications open. sqlparse (Stage 3) has not run.

## Experiments and cost

| Run | Policy | Outcome | LLM cost |
| --- | --- | --- | --- |
| Wire-schema smoke `ddd087e9` | m19 | passed | $0.00923 |
| Stage 1 `a37e969c` | m19 | accepted, confirmed 2.106× | $0.06724 |
| Pair 1 `6cad7950` | m18 | accepted, confirmed 2.569× | $0.09181 |
| Pair 1 `651f0229` | m19 | accepted, confirmed 1.881× | $0.04245 |

All Superlinked requests were settled from billing headers, with no new unresolved reservations.
LLM exposure is $3.333211, of which $3.174168 predates Stage 1. SIE retrieval cost about $0.002
per run.

## Validation and audit

- 831 unit tests and 38 Docker integration tests pass, the integration tests run alone after the
  follow-up fixes. Ruff, mypy, `uv build` and the 8 frontend tests pass.
- `investigation_policy="m18"` (the default) reproduces `0be0eff`'s prompts, tool outputs and
  events exactly.
- Audit of the 71 changed files: no credential values (5 checked, including the full branch
  history), tokens or private keys; no reasoning text; key, worker and execution-identity header
  values are not stored; no symlinks or binaries; host paths are sanitized; SymPy patches carry
  the BSD notice.
- Historical evidence and M1–M18 documents are unchanged, and all M17–M19 evidence checksums
  verify.

## Ready for

Operator review of the branch. Merging, pushing, sqlparse (Stage 3) and further pairs need
separate approval.
