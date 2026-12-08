# PerfPilot run report: sqlparse-format

Run `8120ba413db04eba9defe5fd7daafc2d`. Generated from persisted run artifacts; see `evidence.json` for source digests.

## Repository

- Repository: andialbrecht/sqlparse
- Revision: `09dbe1eec31ed1b3cd05366748865f11ba427d32`
- Image: perfpilot-custom/sqlparse:0.6.1 (`sha256:78ad0f198c78d3a672d1c68027ede387d4435b646a8e1dfe85f2f726163208f9`)
- Config sha256: `37d9639eac8c249aaff1f0d24c03eee96c748a5b1950a5893e5415f4a04c4465`
- Workload sha256: `d9e17db8db7907253bb11812688e3d9cce64acada498cfc3338715df41ce722e`
- Spec sha256: `f0e2dd58d6732c207849c5a76254b7b524bdddb84b89fc0f5eb99df59dc05091`
- Minimum accepted speedup: 1.05×

## Host verdict (authoritative)

- Verdict: **no_significant_improvement** (initial_only)
- Independently verified: no
- Workflow status / termination reason: `investigation_budget` (exit classification: not_accepted)
- No speedup is claimed: no candidate passed independent host confirmation.

## Attempts

### Attempt 1 (hypothesis `lexer-regex-dispatch`)

- Patch digest: `d2eae10789c6f60b9bf9631327e6cb64ff12bcb9fb385a64482cf3ba2e2644f2`
- Host verdict (authoritative): **patch_rejected**
- Speedup: n/a; observed band: n/a
- Tests: 0 passed, 0 failed, 0 errors
- Baseline median 1.2475 s (CV 0.58%); candidate median n/a (CV n/a)
- Host reason: Missing required report fields; Malformed collection evidence; Patch does not apply; Incomplete pytest session, collection error or deselection; Missing collection or phase evidence

### Attempt 2 (hypothesis `lexer-regex-dispatch`)

- Patch digest: `63a8d7c2589d3e49490c4e0e852b7b3c8ab5c2270e9bb4d5875640ade7dfc986`
- Host verdict (authoritative): **no_significant_improvement**
- Speedup: 0.998×; observed band: 0.924×–1.017×
- Tests: 512 passed, 0 failed, 0 errors
- Baseline median 1.2475 s (CV 0.58%); candidate median 1.24979 s (CV 3.30%)
- Host reason: Observed band does not reach minimum speedup

## Model findings (model-generated, not authoritative)

- Bottleneck: The measured sqlparse.format call took 1.7823 s, of which 1.7821 s was spent consuming FilterStack.run. Grouping is the largest measured stage across the combined format and parse paths, and lexer regex dispatch is the largest self-time hotspot across the full run. The profile does not establish which of those two costs is larger within format alone. Reindentation accounts for 0.3221 s on the format path, about 18% of its total.
- Observation: The profile includes one format call (1.7823 s cumulative), one parse call (1.3569 s), and one split call (0.3857 s). Their costs should not be conflated.
- Observation: FilterStack.run recorded 1.8991 s in grouping across 360 calls and 1.2171 s in statement splitting across 543 generator calls. The splitter consumes the upstream token stream, so its cumulative time includes lexing.
- Observation: Native regex matching recorded 1,207,359 calls and 0.4208 s self time across the run. Lexer.get_tokens issued 1,204,839 of those calls, accounting for 0.4186 s. The lexer itself recorded 0.3029 s self time and 0.8283 s cumulative time.
- Observation: Grouping dispatches a fixed sequence of passes per statement. Across the run, _group recorded 65,664 total calls (3,960 primitive) and 0.2764 s self time; imt recorded 399,256 calls and 0.2437 s self time; _token_matching recorded 88,020 calls and 0.2129 s self time.
- Observation: Reindentation took 0.3221 s cumulative over 180 calls. split_unquoted_newlines took 0.0289 s cumulative over 180 calls, including just 0.0022 s in regex matching. The lexer's delimiter pre-scan took about 53 microseconds over three calls.
- Hypothesis `lexer-regex-dispatch`: At each position not handled by a resolved delimiter span, the lexer tries regex rules in order until one matches. The high match-call count is consistent with repeated failed rule probes being a substantial cost, rather than the delimiter pre-scan. (risk: The profile does not show which rules are expensive or how often each fails. Rule precedence and delimiter handling affect tokenization semantics, so a lower call count would not by itself demonstrate equivalent behavior.)
- Hypothesis `grouping-traversal`: Successive grouping passes may revisit the same token lists and sublists. Repeated token searches and predicate checks can make traversal a substantial cost even when an individual check is cheap. (risk: Aggregate counts do not identify which passes dominate format alone. Later passes see the token tree produced by earlier passes, so repeated traversal is not necessarily redundant.)
- Uncertainty: The supplied call edges isolate format at FilterStack.run and identify its reindentation cost, but do not apportion shared grouping or regex time to format alone. Cumulative timings include descendants and must not be added to their children's timings. No rule-level timings or workload comparison were supplied.

## Inference accounting

- Provider/model: openai / gpt-6.2-sol
- Model requests: 12; tool calls: 30; denied operations: 0
- Tokens: {"input": 44766, "output": 5155, "thinking": 2569}
- LLM budget snapshot: {"estimated_exposure_usd": 2.2122612, "estimated_settled_usd": 1.4656122, "unknown_charges": 4}
- SIE budget snapshot: {"conservative_input_tokens": 77341481, "http_attempts": 1261, "settled_plus_reserved_usd": 1.111256815, "settled_usd": 0.98147, "unknown_charges": 26}
- Authorization `54d9ab14cae943048cf52736ccc19cf3`: {"llm_exposure_after_usd": 2.2122612, "llm_exposure_before_usd": 2.0869454, "llm_run_increase_usd": 0.1253158000000001, "llm_usage": [{"input": 3461, "output": 123, "thinking": 0}, {"input": 7335, "output": 188, "thinking": 0}, {"input": 9551, "output": 175, "thinking": 0}, {"input": 11390, "output": 982, "thinking": 42}, {"input": 1082, "output": 53, "thinking": 26}, {"input": 1719, "output": 65, "thinking": 0}, {"input": 2017, "output": 62, "thinking": 0}, {"input": 3186, "output": 2525, "thinking": 1873}, {"input": 1112, "output": 20, "thinking": 0}, {"input": 1197, "output": 25, "thinking": 0}, {"input": 1366, "output": 69, "thinking": 48}, {"input": 1350, "output": 868, "thinking": 580}], "note": "LLM charges are adapter estimates; unresolved reservations are not settlements", "sie_exposure_after_usd": 1.111256815, "sie_exposure_before_usd": 1.110376815, "sie_unresolved_after": 26}

## Candidate patch

`candidate.patch` is attempt 2 exactly as verified (digest `63a8d7c2589d3e49490c4e0e852b7b3c8ab5c2270e9bb4d5875640ade7dfc986`, host verdict **no_significant_improvement**, selected by best_initial_measurement). It was not applied to the repository.
This candidate was NOT accepted by the host; it is included for review only.

## Limitations

- Single workflow run: the numbers come from one baseline and one candidate measurement series, not repeated independent runs.
- One machine: timings were taken on the host that ran the workflow and may not transfer to other hardware, load or Python builds.
- The workload is operator-written: the speedup is measured only on that workload and the configured pytest selections, which may not represent real usage or full coverage.
- PerfPilot never applied the candidate patch to the operator's repository; review and apply it separately.
