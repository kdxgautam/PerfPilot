# PerfPilot run report: tabulate-format

Run `0e700453ecdf4b65a0d727bf0f1f9ea6`. Generated from persisted run artifacts; see `evidence.json` for source digests.

## Repository

- Repository: astanin/python-tabulate
- Revision: `3b4cd509820e4c45cd2aaba833aa585ea6308b94`
- Image: perfpilot-custom/tabulate:0.10.0 (`sha256:002ab18f2a96705e798d6ff2c1c376ac57db8add4be31cb6945e1b3a753c9dc9`)
- Config sha256: `cd983f96bff99aec4445cdc8e23c0101cfd703da19f5f9109801858206e44f65`
- Workload sha256: `f57e9956daa9ddaef6c1e6a954ba0822a3f836000e249a46fb5460c300cfddbb`
- Spec sha256: `ef7a60aa8a99923a8a3feca34aeafd422168ebed8a193e6b8d60b4f7c090a867`
- Minimum accepted speedup: 1.05×

## Host verdict (authoritative)

- Verdict: **inconclusive** (independent_confirmation)
- Independently verified: no
- Workflow status / termination reason: `final_verification_failed` (exit classification: inconclusive)
- No speedup is claimed: no candidate passed independent host confirmation.

### Independent confirmation

- Host verdict (authoritative): **inconclusive**
- Speedup: 1.096×; observed band: 0.994×–1.146×
- Tests: 296 passed, 0 failed, 0 errors
- Baseline median 0.699056 s (CV 1.72%); candidate median 0.637849 s (CV 4.40%)

## Attempts

### Attempt 1 (hypothesis `numeric-type-probes`)

- Patch digest: `1fae58038e02b0b3f729b0cf68936023c1552323c87a4772d48e492a165af8cd`
- Host verdict (authoritative): **accepted**
- Speedup: 1.621×; observed band: 1.571×–1.714×
- Tests: 296 passed, 0 failed, 0 errors
- Baseline median 1.01412 s (CV 2.05%); candidate median 0.625682 s (CV 1.83%)
- Host reason: Observed speedup band clears the configured minimum

## Model findings (model-generated, not authoritative)

- Bottleneck: For the profiled tabulate-format workload, column type inference is the largest measured stage: _column_type accounts for 0.846 s of tabulate's 1.731 s cumulative time (49%). Column alignment is next at 0.458 s (26%), with a separate width scan before rendering. Per-value formatting and final table assembly are much smaller at 0.084 s and 0.047 s, respectively.
- Observation: Four tabulate calls took 1.731 s cumulative and 0.018 s self time; most of the measured cost is in callees.
- Observation: _column_type calls _type for every value before reducing the inferred types. The profile records 96,000 _type calls at 0.697 s cumulative, included in the 0.846 s for _column_type.
- Observation: _type called _isnumber_with_thousands_separator 76,368 times, accounting for 0.246 s cumulative within _type. The helper attempts decode and then calls re.match.
- Observation: _align_column made 96,000 direct wcswidth calls at 0.127 s cumulative. The later width generator at line 2493 made another 96,000 wcswidth calls at 0.152 s cumulative. Across all callers, wcswidth had the highest self time in the returned profile: 0.266 s.
- Observation: _align_column_choose_padfn accounted for 0.207 s cumulative within _align_column, of which 0.016 s was self time. Its largest child edge had 48,000 calls and 0.185 s cumulative.
- Hypothesis `numeric-type-probes`: When a string fails the integer checks and then the ordinary number check, type inference can run the same thousands-separator test twice for that value. Repeated regex calls on that path may explain part of the type-inference cost; the aggregate count does not identify how many were repeats. (risk: Changing the order or conditions of these checks could alter integer-versus-float inference or the handling of grouped numeric strings.)
- Hypothesis `second-display-width-pass`: The later pass may repeat width work that alignment has already done for cells whose display widths are unchanged or can be derived from the padding applied. Equal call counts establish the scale of the two passes, not that their inputs or results are identical. (risk: Reusing pre-padding widths as final widths could produce incorrect column sizes when padding or whitespace handling changes the measured strings, or when ANSI escapes, wide characters, or multiline content affect display width.)
- Uncertainty: These timings describe the profiled workload, not all tabulate inputs or formats. The supplied evidence does not show how often both thousands-separator checks ran for the same value, whether widths from the two passes are interchangeable, or how much time either change could save. Cumulative times for nested functions overlap and should not be added.

## Inference accounting

- Provider/model: openai / gpt-6.2-sol
- Model requests: 6; tool calls: 21; denied operations: 0
- Tokens: {"input": 54565, "output": 3822, "thinking": 798}
- LLM budget snapshot: {"estimated_exposure_usd": 1.5351531999999999, "estimated_settled_usd": 0.9445642, "unknown_charges": 3}
- SIE budget snapshot: {"conservative_input_tokens": 76407521, "http_attempts": 1231, "settled_plus_reserved_usd": 1.102782115, "settled_usd": 0.97305, "unknown_charges": 25}
- Authorization `69ab306131ab4c71a54c698a30023fc8`: {"llm_exposure_after_usd": 1.5351531999999999, "llm_exposure_before_usd": 1.4041401, "llm_run_increase_usd": 0.13101309999999988, "llm_usage": [{"input": 6099, "output": 297, "thinking": 0}, {"input": 12078, "output": 328, "thinking": 0}, {"input": 14405, "output": 368, "thinking": 0}, {"input": 17796, "output": 1395, "thinking": 84}, {"input": 1984, "output": 750, "thinking": 502}, {"input": 2203, "output": 684, "thinking": 212}], "note": "LLM charges are adapter estimates; unresolved reservations are not settlements", "sie_exposure_after_usd": 1.102782115, "sie_exposure_before_usd": 1.102782115, "sie_unresolved_after": 25}

## Candidate patch

`candidate.patch` is attempt 1 exactly as verified (digest `1fae58038e02b0b3f729b0cf68936023c1552323c87a4772d48e492a165af8cd`, host verdict **inconclusive**, selected by independent_confirmation). It was not applied to the repository.
This candidate was NOT accepted by the host; it is included for review only.

## Limitations

- Single workflow run: the numbers come from one baseline and one candidate measurement series, not repeated independent runs.
- One machine: timings were taken on the host that ran the workflow and may not transfer to other hardware, load or Python builds.
- The workload is operator-written: the speedup is measured only on that workload and the configured pytest selections, which may not represent real usage or full coverage.
- PerfPilot never applied the candidate patch to the operator's repository; review and apply it separately.
