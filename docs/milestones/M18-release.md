# M18 experimental release summary

Branch `m18-superlinked-provider`, based on `main` at `2e5c64c`. Not merged and not deployed.
The dashboard and its evidence bundle are unchanged.

## What M18 adds

- A model-configurable Superlinked generation provider with operator model contracts bound to the
  live catalog, header-based settlement and a cross-ledger combined spending ceiling. See
  [Superlinked provider](../superlinked-provider.md).
- Line-array patch transport for Superlinked models, and workflow deadline gates sized from the
  provider's request timeout.
- `perfpilot models smoke`, a single-use synthetic compatibility test.
- Fresh baselines for new live manifests.

## Provider status

- **GPT-6.2 Sol, medium reasoning:** the default reference provider.
- **DeepSeek V4.1 Flash, high reasoning:** an experimental alternative. It completed the workflow
  at low cost but found a smaller improvement.
- **GLM-5.4:** deferred, because investigation requests timed out at 180 s.
- **GLM-5.3-Flash and Qwen:** deferred.

## Experiments (all preserved in [M18-evidence](M18-evidence/README.md))

| Id | What | Outcome |
| --- | --- | --- |
| Smoke 1–2 | Full synthetic smokes, three models | Tool use and investigation passed; patches failed (timeouts, DeepSeek newlines lost); key spend limit reached |
| Smoke 3 | Candidate smoke with `patch_lines` | DeepSeek passed; GLM-5.4 wrote a malformed hunk |
| E1 | DeepSeek, SymPy 26063 | 3 correct candidates, inconclusive (1.06–1.08×) |
| E2 | GLM-5.4 candidate smoke retry | Passed |
| E3 | GLM-5.4, SymPy 26063 | `TimeoutError`, 180 s request during investigation |
| E4 | GPT-6.2 Sol, SymPy 26063 | Candidate inconclusive (CV 5.85% > 5%); duplicate second candidate |
| E4 audit | Semantic review of E4 candidate 1 | Identical behavior in 27 differential cases and SymPy's own tests |
| E5 | Offline re-verification of E4 candidate 1 | **`baseline_invalid`** (baseline CV 5.0011%); candidate not measured |

## The E4 candidate

E4's patch skips free-parameter name generation in `_gauss_jordan_solve` when a system has no
free parameters. In its single verification it measured 0.042 s against a 6.219 s baseline
(about 148×) with all 457 tests passing. That is a **preliminary measurement**. The host verdict
was inconclusive, because candidate variation exceeded 5%.

The pre-registered re-verification (E5) did not reach the candidate: its fresh baseline varied by
5.0011%. Baseline samples rose from 6.65 s to 7.58 s while the host load average rose to 3.96
with desktop applications running. Host interference is a **possible** cause, not an established
one. The operator accepted `baseline_invalid` as E5's final verdict. **No verified improvement is
claimed for E4.**

## Cost

All M18 paid activity: LLM exposure grew from $2.212261 to $3.164938. Superlinked generation
accounts for $0.837529 of this ($0.238320 settled, 3 unresolved reservations kept). The rest is
GPT-6.2 Sol in E4 ($0.115149, an adapter estimate). SIE exposure grew from $1.111257 to
$1.116327. E5 used no inference.

## Release audit

See [M18 release audit](M18.md#m184--experimental-release-audit).
