# PerfPilot run report: tabulate-format

Run `6139b629150b4d6e9b1cc51c66708101`. Generated from persisted run artifacts; see `evidence.json` for source digests.

## Repository

- Repository: astanin/python-tabulate
- Revision: `3b4cd509820e4c45cd2aaba833aa585ea6308b94`
- Image: perfpilot-custom/tabulate:0.10.0 (`sha256:002ab18f2a96705e798d6ff2c1c376ac57db8add4be31cb6945e1b3a753c9dc9`)
- Config sha256: `cd983f96bff99aec4445cdc8e23c0101cfd703da19f5f9109801858206e44f65`
- Workload sha256: `f57e9956daa9ddaef6c1e6a954ba0822a3f836000e249a46fb5460c300cfddbb`
- Spec sha256: `ef7a60aa8a99923a8a3feca34aeafd422168ebed8a193e6b8d60b4f7c090a867`
- Minimum accepted speedup: 1.05×

## Host verdict (authoritative)

- Verdict: **accepted** (independent_confirmation)
- Independently verified: yes
- Workflow status / termination reason: `accepted` (exit classification: ok)

### Independent confirmation

- Host verdict (authoritative): **accepted**
- Speedup: 1.137×; observed band: 1.090×–1.201×
- Tests: 296 passed, 0 failed, 0 errors
- Baseline median 0.59538 s (CV 1.99%); candidate median 0.523813 s (CV 1.91%)

## Attempts

### Attempt 1 (hypothesis `H1`)

- Patch digest: `b5edadc649e8e6091816aee59601a43ce09a6706dd2812abc3f123bcf8df169a`
- Host verdict (authoritative): **accepted**
- Speedup: 1.182×; observed band: 1.064×–1.211×
- Tests: 296 passed, 0 failed, 0 errors
- Baseline median 0.59164 s (CV 2.70%); candidate median 0.50047 s (CV 3.05%)
- Host reason: Observed speedup band clears the configured minimum

## Model findings (model-generated, not authoritative)

- Bottleneck: The cost is per-cell work repeated for every cell of every column on each of the 4 tabulate() calls (FN-6139b6-002: 4 calls, 1.5254s cumulative, 0.0167s self). Two per-cell passes dominate: (a) type deduction — _column_type (FN-6139b6-006, 32 calls, 0.7498s cumulative) calls _type (FN-6139b6-004) 96,000 times (3,000 per column call), and _type's cumulative 0.6170s is spent in regex/attribute probes (_isnumber_with_thousands_separator 76,368 calls / 0.2170s, _isint 80,184 / 0.1113s, _isnumber 56,184 / 0.0538s, _strip_ansi 58,908 / 0.0500s, 311,460 isinstance calls); (b) width measurement — wcswidth (FN-6139b6-009) is the top self-time function at 0.2334s (15.3% of total self time) over 192,064 calls, because each cell's width is measured twice: 96,000 calls from tabulate's minwidths genexpr (FN-6139b6-001, 0.1292s cumulative) and another 96,000 from _align_column (FN-6139b6-003, 0.1155s cumulative).
- Observation: tabulate (FN-6139b6-002) is called 4 times from the trusted workload (FN-6139b6-008) and has 1.5254s cumulative vs 0.0167s self; its dominant callees are _column_type (32 calls, 0.7498s) and _align_column (32 calls, 0.4058s).
- Observation: wcswidth (FN-6139b6-009) is the top self-time function: 192,064 calls, 0.2334s self (15.3% of total self time), 0.2448s cumulative, ~1.2us per call; it is third-party (wcwidth) and not editable.
- Observation: wcswidth has three callers: genexpr FN-6139b6-001 (96,000 calls, 0.1292s cumulative), _align_column FN-6139b6-003 (96,000 calls, 0.1155s cumulative) and tabulate FN-6139b6-002 (64 calls, 0.0001s).
- Observation: _column_type (FN-6139b6-006) makes 32 calls (8 per tabulate call) and calls _type 96,000 times (3,000 per call) plus _more_generic 32 times (0.1199s cumulative).
- Observation: _type (FN-6139b6-004) has exactly one caller (_column_type) and 96,000 calls: 0.1163s self, 0.6170s cumulative; its callees are _isnumber_with_thousands_separator 76,368 calls (0.2170s), _isint 80,184 (0.1113s), _isnumber 56,184 (0.0538s), _strip_ansi 58,908 (0.0500s), _isbool 92,184 (0.0296s) and 311,460 isinstance calls (0.0303s).
- Observation: re._compile (FN-6139b6-016) shows 88,372 calls and 0.0713s self, consistent with regex patterns being resolved on each numeric-detection call.
- Observation: _align_column (FN-6139b6-003) has 32 calls, 0.0284s self / 0.4058s cumulative; besides 96,000 wcswidth calls it calls _align_column_choose_padfn 32 times (0.1803s cumulative) and map/len helpers 48,000 times each.
- Observation: The workload is trusted infrastructure (FN-6139b6-008, 1 call, 1.5268s cumulative), so the 4 tabulate calls and the 3,000-values-per-column repetition are the caller's actual usage, not profiler artifacts.
- Hypothesis `H1`: tabulate first computes minwidths with max(width_fn(cl) for cl in c) over every cell of every column (SRC-6139b6-012), then _align_column recomputes the same per-cell widths with s_widths = list(map(width_fn, strings)) and takes max(max(_flat_list(s_widths)), minwidth) (SRC-6139b6-013). The identical width_fn is applied to the identical strings twice, so half of the 192,064 wcswidth calls recompute a value already known. (risk: Reuse must preserve the minwidth floor (max(minw, ...) in tabulate vs max(..., minwidth) in _align_column), the multiline/widechar correction branches, and the case where maxcolwidths/maxheadercolwidths alter minwidths; passing widths through changes an internal signature used by both single-line and multiline paths.)
- Hypothesis `H2`: For every cell, _type walks a fixed chain of probes: ANSI strip, None/empty check, isoformat, _isbool, then _isint and _isnumber_with_thousands_separator, then _isnumber and _isnumber_with_thousands_separator again (SRC-6139b6-014). _isnumber_with_thousands_separator performs re.match against a pattern string on each call (SRC-6139b6-017) and _isint falls through to _isconvertible(inttype, string) for str/bytes (SRC-6139b6-018), so each cell pays several regex/exception-based conversions whose results are only used to pick one of int/float/str. (risk: Any reordering, precompilation or fast-path must return exactly the same type for every input class the docstrings enumerate: None/empty string, bool, int, float, thousands-separated numbers, ANSI-colored numbers, bytes, isoformat objects, and numparse=False; a wrong fast path silently changes column alignment and formatting.)
- Hypothesis `H3`: _column_type materialises the type of every value in the column with types = [_type(s, ...) for s in strings] and only then reduces with reduce(_more_generic, types, bool) (SRC-6139b6-016). Because the reduction only needs the least generic type, once the accumulated type has degraded to str (the most generic outcome of _type, SRC-6139b6-014) the remaining per-cell _type calls cannot change the answer, yet all 3,000 are still evaluated. (risk: Correctness depends on _more_generic's ordering making str absorbing and on None/empty-string handling not being able to raise the result back to int/float; the short-circuit must be disabled or adjusted when numparse/disable_numparse or missingval semantics differ, and it must not change the returned type for columns that never reach str.)
- Uncertainty: The width_fn used by both passes is inferred to be wcswidth from the genexpr FN-6139b6-001 -> wcswidth edge and the _align_column -> wcswidth edge; the bodies of _align_column_choose_padfn (SRC-6139b6-005), _afterpoint (SRC-6139b6-019), _isconvertible (SRC-6139b6-020) and _more_generic (SRC-6139b6-021) were located but not read, so the exact absorbing order of _more_generic and the padfn/width_fn selection are unverified. The profile cannot show whether cell values repeat (which would make per-string width caching cheaper than per-cell recomputation), and edges aggregate all calls between two functions rather than individual source-level call sites.

## Inference accounting

- Provider/model: superlinked / deepseek-ai/DeepSeek-V4.1-Flash-1017
- Model requests: 8; tool calls: 19; denied operations: 0
- Tokens: {"input": 73598, "output": 27679, "thinking": 23008}
- LLM budget snapshot: {"estimated_exposure_usd": 3.4853389, "estimated_settled_usd": 2.0936108, "unknown_charges": 8}
- SIE budget snapshot: {"conservative_input_tokens": 78990995, "http_attempts": 1300, "settled_plus_reserved_usd": 1.126376815, "settled_usd": 0.99659, "unknown_charges": 26}
- Authorization `857430b811be4c3194773869be32f012`: {"llm_exposure_after_usd": 3.4853389, "llm_exposure_before_usd": 3.3841283, "llm_run_increase_usd": 0.10121059999999993, "llm_usage": [{"input": 7159, "output": 103, "thinking": 11}, {"input": 12234, "output": 418, "thinking": 185}, {"input": 19820, "output": 327, "thinking": 147}, {"input": 20615, "output": 6665, "thinking": 3482}, {"input": 2583, "output": 361, "thinking": 284}, {"input": 2801, "output": 85, "thinking": 0}, {"input": 3938, "output": 242, "thinking": 170}, {"input": 4448, "output": 19478, "thinking": 18729}], "note": "LLM charges are adapter estimates; unresolved reservations are not settlements", "sie_exposure_after_usd": 1.126376815, "sie_exposure_before_usd": 1.124556815, "sie_unresolved_after": 26}

## Candidate patch

`candidate.patch` is attempt 1 exactly as verified (digest `b5edadc649e8e6091816aee59601a43ce09a6706dd2812abc3f123bcf8df169a`, host verdict **accepted**, selected by independent_confirmation). It was not applied to the repository.

## Limitations

- Single workflow run: the numbers come from one baseline and one candidate measurement series, not repeated independent runs.
- One machine: timings were taken on the host that ran the workflow and may not transfer to other hardware, load or Python builds.
- The workload is operator-written: the speedup is measured only on that workload and the configured pytest selections, which may not represent real usage or full coverage.
- PerfPilot never applied the candidate patch to the operator's repository; review and apply it separately.
