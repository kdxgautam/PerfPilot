# PerfPilot run report: tabulate-format

Run `ffc89788507d4a9ca6ed63c6c5d4e448`. Generated from persisted run artifacts; see `evidence.json` for source digests.

## Repository

- Repository: astanin/python-tabulate
- Revision: `3b4cd509820e4c45cd2aaba833aa585ea6308b94`
- Image: perfpilot-custom/tabulate:0.10.0 (`sha256:002ab18f2a96705e798d6ff2c1c376ac57db8add4be31cb6945e1b3a753c9dc9`)
- Config sha256: `cd983f96bff99aec4445cdc8e23c0101cfd703da19f5f9109801858206e44f65`
- Workload sha256: `f57e9956daa9ddaef6c1e6a954ba0822a3f836000e249a46fb5460c300cfddbb`
- Spec sha256: `ef7a60aa8a99923a8a3feca34aeafd422168ebed8a193e6b8d60b4f7c090a867`
- Minimum accepted speedup: 1.05×

## Host verdict (authoritative)

- Verdict: **inconclusive** (initial_only)
- Independently verified: no
- Workflow status / termination reason: `candidate_budget` (exit classification: inconclusive)
- No speedup is claimed: no candidate passed independent host confirmation.

## Attempts

### Attempt 1 (hypothesis `repeated-separator-check`)

- Patch digest: `9dfeffe77a4aa8119650fa714e10ed8f5748d3475c2f0eb4f46afa28ec40ba34`
- Host verdict (authoritative): **inconclusive**
- Speedup: 1.058×; observed band: 1.022×–1.111×
- Tests: 296 passed, 0 failed, 0 errors
- Baseline median 0.658098 s (CV 0.91%); candidate median 0.622041 s (CV 2.37%)
- Host reason: Observed band crosses the acceptance threshold

### Attempt 2 (hypothesis `repeated-separator-check`)

- Patch digest: `086a7ac66be1471303ba830f7e903efecd8116832f22ec1ff853211a07e5c855`
- Host verdict (authoritative): **inconclusive**
- Speedup: 1.046×; observed band: 1.011×–1.085×
- Tests: 296 passed, 0 failed, 0 errors
- Baseline median 0.658098 s (CV 0.91%); candidate median 0.6293 s (CV 1.73%)
- Host reason: Observed band crosses the acceptance threshold

### Attempt 3 (hypothesis `repeated-separator-check`)

- Patch digest: `213adfd6b0c8b9ba52c09e794a5f7feb4108fd51380a60087550bbfa323076b8`
- Host verdict (authoritative): **inconclusive**
- Speedup: 1.049×; observed band: 1.012×–1.077×
- Tests: 296 passed, 0 failed, 0 errors
- Baseline median 0.658098 s (CV 0.91%); candidate median 0.62709 s (CV 1.59%)
- Host reason: Observed band crosses the acceptance threshold

## Model findings (model-generated, not authoritative)

- Bottleneck: Column type inference is the largest measured stage in tabulate-format: _column_type accounts for 0.835 s cumulative, about 49% of the 1.706 s across four tabulate calls. Column alignment and the subsequent width scan are secondary costs. Final table rendering (_format_table) accounts for only 0.047 s.
- Observation: The four tabulate calls recorded 1.706 s cumulative and 0.019 s self time. The direct _column_type edge recorded 32 calls and 0.835 s cumulative. Its source classifies every value with _type before reducing the resulting types.
- Observation: _type ran 96,000 times (0.131 s self, 0.687 s cumulative). Its direct calls to _isnumber_with_thousands_separator accounted for 76,368 calls and 0.242 s cumulative, the largest measured child edge of _type.
- Observation: The separator helper attempts decode(), catches AttributeError or UnicodeDecodeError, and calls re.match. The regex dispatch reached re._compile 76,368 times (0.116 s cumulative on that edge); this does not establish that the pattern was recompiled each time.
- Observation: _align_column took 0.449 s cumulative. It called wcswidth 96,000 times (0.125 s cumulative on that edge); the later width generator at line 2493 called wcswidth another 96,000 times (0.148 s cumulative on that edge). Across all callers, wcswidth had the highest self time in the supplied top profile: 0.260 s.
- Hypothesis `repeated-separator-check`: For a string that reaches both separator checks, the same value goes through the helper twice, repeating the decode attempt and regex dispatch. This may explain part of the measured type-inference cost; the profile does not count how many values actually reach both checks. (risk: The helper's cumulative time includes necessary first checks and is not an estimate of savings. Any change to classification must preserve integer-versus-float inference, accepted numeric strings, and the numparse and ANSI-handling behavior.)
- Hypothesis `second-width-pass`: If the final display width can be derived from the measured width and the padding applied during alignment, part of the later scan may be avoidable. Equal call counts establish the scale of the two passes, not that their inputs or width results are identical. (risk: Pre-padding width is not generally final display width. Reuse would need to preserve behavior for alignment, header minimum widths, multiline cells, wide characters, and invisible sequences.)
- Uncertainty: The profile aggregates four calls and does not identify the per-cell branch mix or pair the inputs to the two width passes. It ranks costs for this workload, but does not establish avoidable time or predict a speedup. Nested cumulative timings are not additive.

## Inference accounting

- Provider/model: openai / gpt-6.2-sol
- Model requests: 10; tool calls: 20; denied operations: 0
- Tokens: {"input": 64454, "output": 6201, "thinking": 1908}
- LLM budget snapshot: {"estimated_exposure_usd": 1.7108976, "estimated_settled_usd": 1.1203086, "unknown_charges": 3}
- SIE budget snapshot: {"conservative_input_tokens": 76669513, "http_attempts": 1237, "settled_plus_reserved_usd": 1.105162115, "settled_usd": 0.97543, "unknown_charges": 25}
- Authorization `128e7e873b7346f4ba2f97a99fb933a0`: {"llm_exposure_after_usd": 1.7108976, "llm_exposure_before_usd": 1.5351531999999999, "llm_run_increase_usd": 0.17574440000000013, "llm_usage": [{"input": 6106, "output": 297, "thinking": 0}, {"input": 12080, "output": 410, "thinking": 0}, {"input": 16531, "output": 258, "thinking": 0}, {"input": 19647, "output": 1240, "thinking": 52}, {"input": 1561, "output": 640, "thinking": 384}, {"input": 1788, "output": 616, "thinking": 182}, {"input": 1567, "output": 666, "thinking": 390}, {"input": 1814, "output": 742, "thinking": 273}, {"input": 1567, "output": 624, "thinking": 369}, {"input": 1793, "output": 708, "thinking": 258}], "note": "LLM charges are adapter estimates; unresolved reservations are not settlements", "sie_exposure_after_usd": 1.105162115, "sie_exposure_before_usd": 1.102782115, "sie_unresolved_after": 25}

## Candidate patch

`candidate.patch` is attempt 1 exactly as verified (digest `9dfeffe77a4aa8119650fa714e10ed8f5748d3475c2f0eb4f46afa28ec40ba34`, host verdict **inconclusive**, selected by best_initial_measurement). It was not applied to the repository.
This candidate was NOT accepted by the host; it is included for review only.

## Limitations

- Single workflow run: the numbers come from one baseline and one candidate measurement series, not repeated independent runs.
- One machine: timings were taken on the host that ran the workflow and may not transfer to other hardware, load or Python builds.
- The workload is operator-written: the speedup is measured only on that workload and the configured pytest selections, which may not represent real usage or full coverage.
- PerfPilot never applied the candidate patch to the operator's repository; review and apply it separately.
