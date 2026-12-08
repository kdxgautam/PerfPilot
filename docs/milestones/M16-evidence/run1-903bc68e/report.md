# PerfPilot run report: sqlparse-format

Run `903bc68e31494f779171d38e629eeb91`. Generated from persisted run artifacts; see `evidence.json` for source digests.

## Repository

- Repository: andialbrecht/sqlparse
- Revision: `09dbe1eec31ed1b3cd05366748865f11ba427d32`
- Image: perfpilot-custom/sqlparse:0.6.1 (`sha256:78ad0f198c78d3a672d1c68027ede387d4435b646a8e1dfe85f2f726163208f9`)
- Config sha256: `37d9639eac8c249aaff1f0d24c03eee96c748a5b1950a5893e5415f4a04c4465`
- Workload sha256: `d9e17db8db7907253bb11812688e3d9cce64acada498cfc3338715df41ce722e`
- Spec sha256: `f0e2dd58d6732c207849c5a76254b7b524bdddb84b89fc0f5eb99df59dc05091`
- Minimum accepted speedup: 1.05×

## Host verdict (authoritative)

- Verdict: **none (no candidate)** (no_candidate)
- Independently verified: no
- Workflow status / termination reason: `TimeoutError` (exit classification: infrastructure)
- Workflow error: TimeoutError: 
- No speedup is claimed: no candidate passed independent host confirmation.

## Attempts

No candidate was generated.
## Model findings (model-generated, not authoritative)

- Bottleneck: The profiled sqlparse.format call spent 1.190 s almost entirely consuming the formatting pipeline, not concatenating its output. Grouping was the largest measured stage across the mixed workload (1.263 s across format and parse), but the supplied call edges do not isolate its format-only time. Reindentation accounted for 0.217 s on the format path, and lexer regex dispatch was the largest self-time hotspot across the full profile.
- Observation: The single format call took 1.189883 s cumulative. Its direct str.join call took 1.189816 s cumulative but only 0.000122 s self; consuming FilterStack.run beneath that join accounted for 1.189694 s.
- Observation: FilterStack.run also served parse (0.902406 s) and split (0.247190 s). Its outgoing edges aggregate those callers: grouping took 1.262661 s over 360 calls, and statement splitting took 0.806530 s over 543 calls, including downstream lexing.
- Observation: The formatter installs ReindentFilter when reindent is enabled and enables grouping for that option. ReindentFilter.process took 0.217369 s over 180 calls; 0.201430 s was attributed to one direct child.
- Observation: Lexer.get_tokens took 0.197326 s self and 0.547099 s cumulative across the workload. Its direct re.Pattern.match edge recorded 1,204,839 calls and 0.276134 s, more than 99% of all measured regex match calls and time.
- Observation: The lexer source tries regex rules in order at each reached position that is not handled as a delimited span, continuing after a failed match and stopping at the first successful rule. The find_delimited_spans edge took only 0.000040 s over three calls.
- Observation: split_unquoted_newlines took 0.019334 s cumulative over 180 calls, including 0.001658 s in regex matching.
- Hypothesis `lexer-regex-dispatch`: Repeated failed rule probes likely explain a substantial share of lexing cost on this workload, rather than the delimiter pre-scan. The profile does not attribute probes or time to individual rules. (risk: Rule order determines which token wins when patterns overlap. Changing dispatch without preserving precedence could change tokenization and formatted output.)
- Uncertainty: The mixed profile does not partition shared grouping, splitting, or lexer costs by top-level caller, so it cannot establish a definitive format-only ranking for those stages. It also does not report per-rule regex success counts or timing, or establish which grouping pass accounts for the most format time.

## Inference accounting

- Provider/model: openai / gpt-6.2-sol
- Model requests: 7; tool calls: 23; denied operations: 2
- Tokens: {"input": 51726, "output": 2032, "thinking": 0}
- LLM budget snapshot: {"estimated_exposure_usd": 1.9722877, "estimated_settled_usd": 1.2256387, "unknown_charges": 4}
- SIE budget snapshot: {"conservative_input_tokens": 77104068, "http_attempts": 1252, "settled_plus_reserved_usd": 1.109442115, "settled_usd": 0.97971, "unknown_charges": 25}
- Authorization `cc52a6d79c4d4199a585ff1c4e1be97f`: {"llm_exposure_after_usd": 1.9722877, "llm_exposure_before_usd": 1.7108976, "llm_run_increase_usd": 0.26139010000000007, "llm_usage": [{"input": 4626, "output": 245, "thinking": 0}, {"input": 10795, "output": 418, "thinking": 0}, {"input": 14000, "output": 290, "thinking": 0}, {"input": 17201, "output": 784, "thinking": 0}, {"input": 1174, "output": 57, "thinking": 0}, {"input": 1873, "output": 51, "thinking": 0}, {"input": 2057, "output": 187, "thinking": 0}], "note": "LLM charges are adapter estimates; unresolved reservations are not settlements", "sie_exposure_after_usd": 1.109442115, "sie_exposure_before_usd": 1.108562115, "sie_unresolved_after": 25}

## Candidate patch

No host-verified candidate patch exists for this run; none is included.

## Limitations

- Single workflow run: the numbers come from one baseline and one candidate measurement series, not repeated independent runs.
- One machine: timings were taken on the host that ran the workflow and may not transfer to other hardware, load or Python builds.
- The workload is operator-written: the speedup is measured only on that workload and the configured pytest selections, which may not represent real usage or full coverage.
- PerfPilot never applied the candidate patch to the operator's repository; review and apply it separately.
