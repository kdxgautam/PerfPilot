# PerfPilot run report: sqlparse-format

Run `7fb73bbb2cce4c72b56c3d017675287c`. Generated from persisted run artifacts; see `evidence.json` for source digests.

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
- Workflow status / termination reason: `insufficient_evidence` (exit classification: not_accepted)
- No speedup is claimed: no candidate passed independent host confirmation.

## Attempts

No candidate was generated.
## Model findings (model-generated, not authoritative)

- Bottleneck: The measured format call spent 1.14624 of its 1.14642 seconds in FilterStack.run while the outer str.join consumed its generator. The bottleneck is work inside the statement pipeline, not string joining itself. Grouping is the largest measured stage across the shared pipeline; lexer regex dispatch is the clearest individual hotspot. The profile does not establish which of those costs dominates format alone.
- Observation: The format → str.join edge took 1.14635 s cumulatively but only 0.000110 s in join itself. The join → FilterStack.run edge accounted for 1.14624 s. Runtime IDs: 7213e5e5d30a2d29065fed228382afe05d44c6884ad21af700d1a62d0fc3c5a8, cb4396c64e7e24b20f604d58597f2fdb116993b02103730c684e004e9120652d, 084fb9f80bb61aa98500a580600ffad396a006be5d15e9d10d39a31b9ca8f14e.
- Observation: Across the shared FilterStack.run, grouping took 1.23552 s cumulatively over 360 calls, while StatementSplitter.process took 0.79690 s cumulatively over 543 calls, including time spent pulling upstream tokens. Those totals are not format-only. Runtime IDs: 084fb9f80bb61aa98500a580600ffad396a006be5d15e9d10d39a31b9ca8f14e, 0cef480c33ff6868dd25faf637bec7f3c5d00e4c7883f2812768bfc926d03fc4, 060659b885a4f8b825f43c4aefcf7e335a0b38e0e1dc024479cda3358a336714.
- Observation: Lexer.get_tokens directly accounted for 1,204,839 of the 1,207,359 re.Pattern.match calls and 0.27552 of their 0.27706 s. The other 2,520 calls came from split_unquoted_newlines, so newline splitting is not the source of the regex hotspot. Runtime IDs: 380dc9d2e7dfee370ef10ca0a29afecc8534a7d42a492ec0c1e13a0b00e8515d, 3b46210689f7e3d1b21d1e9fc5394ccfbf38b7f51ac69603f5016c9cf8a2b80e, 08b373c967ff026c0c3dc5b566b58e2bd15026ac90939f4caf666890478413b7.
- Hypothesis `lexer-regex-dispatch`: Repeated rule attempts before a token matches likely account for much of the lexer cost. The profile supports high call volume but does not identify individual patterns or show that any one pattern is unusually expensive. (risk: Rule order affects which token wins, and the delimiter-resolution path can bypass the regex loop. Aggregate timings do not show which attempts could be avoided without changing tokenization.)
- Hypothesis `repeated-grouping-traversals`: Multiple grouping passes likely revisit the same nested token lists. Repeated traversal, token scans, and predicate calls can accumulate substantial cost even when individual checks are cheap. (risk: The profile does not isolate the format-only share or establish that any pass is redundant. Earlier passes can change the token structure seen by later passes.)
- Uncertainty: The profile separates format, parse, and split at the entry to FilterStack.run, but its outgoing edges aggregate those callers. Cumulative times include nested work and cannot be added to estimate format time. The evidence identifies hotspots and plausible mechanisms, not a format-only ranking, a specific expensive regex, or an expected speedup.

## Inference accounting

- Provider/model: openai / gpt-6.2-sol
- Model requests: 4; tool calls: 23; denied operations: 3
- Tokens: {"input": 48957, "output": 2938, "thinking": 104}
- LLM budget snapshot: {"estimated_exposure_usd": 2.0869454, "estimated_settled_usd": 1.3402964, "unknown_charges": 4}
- SIE budget snapshot: {"conservative_input_tokens": 77223147, "http_attempts": 1257, "settled_plus_reserved_usd": 1.110376815, "settled_usd": 0.98059, "unknown_charges": 26}
- Authorization `68b2f111bfc44082af80c5c918783cd5`: {"llm_exposure_after_usd": 2.0869454, "llm_exposure_before_usd": 1.9722877, "llm_run_increase_usd": 0.11465769999999975, "llm_usage": [{"input": 4625, "output": 245, "thinking": 0}, {"input": 10843, "output": 523, "thinking": 0}, {"input": 14928, "output": 564, "thinking": 0}, {"input": 18561, "output": 1606, "thinking": 104}], "note": "LLM charges are adapter estimates; unresolved reservations are not settlements", "sie_exposure_after_usd": 1.110376815, "sie_exposure_before_usd": 1.109442115, "sie_unresolved_after": 26}

## Candidate patch

No host-verified candidate patch exists for this run; none is included.

## Limitations

- Single workflow run: the numbers come from one baseline and one candidate measurement series, not repeated independent runs.
- One machine: timings were taken on the host that ran the workflow and may not transfer to other hardware, load or Python builds.
- The workload is operator-written: the speedup is measured only on that workload and the configured pytest selections, which may not represent real usage or full coverage.
- PerfPilot never applied the candidate patch to the operator's repository; review and apply it separately.
