# E5 — Offline re-verification of E4 candidate 1 (design, written before measuring)

E4 (`16b6b8ac`) candidate 1 was **inconclusive**: 457 tests passed, but its 10 single-invocation
samples (median 0.042 s) had a 5.85% coefficient of variation, above the 5% limit. That result is
preserved unchanged. E5 is a separate, operator-authorized, offline experiment: one verification
of the exact same patch, with no paid inference.

## Patch

`e4-16b6b8ac/candidate-1.patch`, sha256 recorded in `e4-16b6b8ac/SHA256SUMS` and re-checked by
the E5 script before measuring. Nothing is applied to the host repository; the engine applies it
only inside its verification containers.

## Why a different measurement configuration

The M2 engine already supports repeated invocations per sample (`PerformanceConfig.iterations`):
the runner times `iterations` consecutive calls of the workload callable with `timeit` and
reports their mean as one sample. Baseline and candidate always use the same configuration,
because the engine compares both under `spec.performance`. SymPy 26710 already uses this
mechanism. A single 42 ms call is close to scheduler and allocator noise: in a diagnostic
container, consecutive candidate calls were mostly 40–45 ms with occasional 50–92 ms outliers,
while baseline calls were 5.96–6.25 s (`e4-audit/output2.txt`).

## Configuration (the only fields that differ from the recorded evaluation)

| Field | Recorded (E1–E4) | E5 | Reason |
| --- | --- | --- | --- |
| `iterations` | 1 | **10** | Average 10 identical invocations per sample on both sides. 10 is the largest value whose baseline sample (≈10 × 6.1 s ≈ 61 s plus import) fits the unchanged 120 s per-run timeout with margin. |
| `min_samples` / `max_samples` | 5 / 10 | **10 / 10** | A fixed sample count, equal to the recorded maximum. The engine stops early once results are reliable; fixing the count removes that optional stopping on both sides. |
| `budget` (per performance phase, seconds) | 900 | **1,500** | 12 baseline runs at about 65 s each (≈780 s) would leave little margin under 900 s. The budget only aborts slow measurements; it is not an acceptance criterion. |

Unchanged: `warmups` 2, `max_cv` 0.05, `minimum_speedup` 1.05, `method` callable,
`gc_enabled` false, `setup_each_iteration` false, per-run `timeout` 120 s, correctness suite (all
selections, 457 expected passes), policy, image, prepared image and workload source.

## Workload reset semantics

The workload has no setup callable. Each call runs `clear_cache()` and then builds new
`eye(1000)` and `ones(1000, 1)` matrices before `solve`, and only rebinds the global `sol`. So every
invocation does the full computation from an empty SymPy cache. The diagnostic showed no warming
trend across consecutive calls on either side (baseline 6.25, 6.00, 5.96, 6.09 s). Each sample
still runs in a fresh container process, as in the recorded evaluation.

## Procedure and decision rule

1. Check that the prepared verification image is present (no image is built) and that the
   patch digest matches.
2. Run `verify_candidate(spec, patch, refresh_baseline=True)` **once**: a fresh baseline and the
   candidate under the E5 configuration, in the existing engine, with a separate baseline cache
   directory and artifact directory.
3. Report the engine's verdict as is. Acceptance needs the whole observed band
   (min baseline / max candidate) at or above 1.05 and both sides at or below 5% CV. If the result
   is inconclusive or fails, it is reported as such. E5 is not repeated to seek a different result.
4. E5 is a separate experiment. It does not replace or edit E4's inconclusive verdict, and it is
   not an independent confirmation of an accepted workflow result.

## Status: blocked before measurement (image preparation needs approval)

The free check (`e5_verify.py check`, written to `e5_verify.py` here) found that the measurement
settings are part of the prepared verification image. The engine bakes `settings.json`, which
includes `spec.performance`, into the image, and the prepared key is derived from it. The E5
configuration therefore needs a new prepared image (key `2849c7f3…`, absent), while the recorded
configuration's image (`e890b668…`) is present. Changing only the artifact root does not change
the key; changing only the performance fields does.

The operator authorized offline verification, not SymPy image preparation, so **nothing was
built and nothing was measured**. The pending request is at
`artifacts/cli/e5-verification/approvals/verify-image-2849c7f3.json`. With that approval, E5
would run once exactly as designed above.

## Outcome (run once, December 9, 2026; evidence in `e5-verification/`)

The operator approved the image request. The new prepared image `sha256:83aad4d9…` (key
`2849c7f3…`) differs from the previous one (`e890b668…`) only in
`/opt/perfpilot-verification/settings.json`, and only in `performance.iterations` 1 → 10,
`min_samples` 5 → 10 and `budget` 900 → 1500. The runner, workload (`8f307876…`), helper, helper
configuration, base layers and `/testbed` (HEAD `93ceab17…`, clean, identical tree and file
digests) are identical. The candidate digest `1620a4ed…` matched before execution.

**Host verdict: `baseline_invalid`** ("Coefficient of variation exceeds configured maximum"). The
fresh baseline passed all 457 tests, but its 10 fixed samples had a CV of **5.0011%**, just above
the 5% limit. The engine does not measure a candidate against an invalid baseline, so the
candidate was neither tested nor timed, and **no speedup band exists**. E5 is not repeated.
