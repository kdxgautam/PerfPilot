# M18 smoke-test evidence

Three approved, single-use compatibility smokes run on December 7, 2026 through the real
`SuperlinkedProvider` with `perfpilot models smoke`. Both used the same synthetic scenario
(`ac593fef1e862a64…`): a 10-line synthetic module, host tools with typed references, and the real
`InvestigationResult` and `CandidateProposal` schemas. No repository source, retrieval or Docker
work was involved, and no failure was induced.

| Directory | Models (in order) | Cap | Billed | Unresolved |
| --- | --- | --- | --- | --- |
| `smoke-1-be396525` | GLM-5.4 (90 s), DeepSeek V4.1 Flash high/high, GLM-5.3-Flash | $0.74 | $0.03929 (17 requests) | $0.17632 (2 timeouts) |
| `smoke-2-bd624153` | GLM-5.4 (180 s), DeepSeek V4.1 Flash high/none | $0.70 | $0.06327 (12 requests) | $0 (one 402 settled at $0) |
| `smoke-3-fbd7ca6b` | candidate only, `patch_lines`: GLM-5.4 (180 s), DeepSeek V4.1 Flash high/high | $1.03 | $0.01955 (6 requests) | $0 |

Smokes 1 and 2 added $0.27888 of LLM exposure ($0.10256 settled, $0.17632 unresolved), below
the operator's $1 limit. Smoke 3 ran after the key's spend restriction was removed and added
$0.01955, all settled, below the operator's $2 limit. Historical ledger rows are unchanged.
Smokes 1 and 2 used the original synthetic scenario; smoke 3 used the candidate-only scenario
(`f2751e62d27afea9…`) with a fixed synthetic hypothesis.

Each directory holds:

- `authorization.json`: the approved manifest (contracts, caps, ledgers, scenario digest);
- `consumption.json`: the single-use consumption record;
- `evidence.json`: per-model results, host validation, tool trace and one sanitized billing
  record per physical request (status, latency, serialized input bytes, reservation, token usage,
  debited credits, settlement).

The evidence holds no credentials, no repository source and no reasoning text. None of the
models returned reasoning content; only reasoning token counts appear. Absolute local paths were
replaced with `.`. The structured outputs are the models' answers about the synthetic module.

## SymPy 26063 comparative evaluation (M18.2)

| Directory | Experiment |
| --- | --- |
| `e1-528eea5e` | E1, DeepSeek V4.1 Flash high, autonomous run (3 inconclusive candidates) |
| `smoke-4-e8f039ae` | E2, GLM-5.4 candidate-only smoke (valid patch) |
| `e3-e2935fd4` | E3, GLM-5.4 autonomous run (180 s provider timeout) |
| `e4-16b6b8ac` | E4, GPT-6.2 Sol medium reference run (inconclusive, CV above 5%; duplicate) |
| `comparison.json` | Metrics extracted from all four, including per-experiment ledger deltas |

Each run directory holds `result.json`, `events.jsonl`, `terminal.txt`, the approved
`authorization.json`, `consumption.json`, `outcome.json`, every measured `candidate-N.patch`,
`verification.json` (samples, medians, CV, bands, tests and host identity), `accounting.json`
(the run's LLM ledger rows and SIE delta) and `SHA256SUMS`. Host paths are replaced with
`<repo>` and `~`. The patches modify SymPy, which is BSD licensed; see
[SYMPY-LICENSE.txt](SYMPY-LICENSE.txt). The patches are for review only; none was applied to the
host repository, and no speedup is claimed.

## E4 candidate review (M18.3)

| Directory | Contents |
| --- | --- |
| `e4-audit/` | Differential and SymPy-runner diagnostic scripts and outputs for E4 candidate 1 (identical behavior) |
| `e5-verification-design.md`, `e5_verify.py` | E5 design, written before measuring, and its operator script |
| `e5-verification/` | E5 image comparison, approval, pre-run state, full result and raw timing (`baseline_invalid`, CV 5.0011%) |

E5 is a fresh offline verification of an existing AI-generated candidate. It is not an autonomous
investigation and not an independent confirmation. No verified improvement is claimed.
