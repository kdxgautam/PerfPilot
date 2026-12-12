# PerfPilot run report: local-jmespath-py-6dda38

Run `92563f0d99044ce48fcf3c013cf3a5f4`. Generated from persisted run artifacts; see `evidence.json` for source digests.

## Repository

- Repository: jmespath/jmespath.py
- Revision: `2812594e69d43098ef60f81f4efc404c071b0418`
- Image: perfpilot-local/local-jmespath-py-6dda38:2812594e69d4 (`sha256:62e6c3a86b733add414678a1b120794e7c928c516d7d4e87fb49c2837d590db5`)
- Config sha256: `cca016e805691df9d5963f9004ce42b667ae26beccbda4b757155f7b9e2c7718`
- Workload sha256: `e6c0b529f104ecb1e56f2307d6dedcbb86ae633216d213cd084b66c106550553`
- Spec sha256: `59ccac3671858064cef476bfd8a9b3a6d4c6144cfa13951ba629a55aa3dbdbb2`
- Minimum accepted speedup: 1.05×

## Host verdict (authoritative)

- Verdict: **accepted** (independent_confirmation)
- Independently verified: yes
- Workflow status / termination reason: `accepted` (exit classification: ok)

### Independent confirmation

- Host verdict (authoritative): **accepted**
- Speedup: 1.129×; observed band: 1.072×–1.180×
- Tests: 991 passed, 0 failed, 0 errors
- Baseline median 0.275745 s (CV 1.86%); candidate median 0.244238 s (CV 2.07%)

## Attempts

### Attempt 1 (hypothesis `H1`)

- Patch digest: `e7ad1c97d830954d581c607112426b6b4a7fbd525c7c5d95680c41447e30156a`
- Host verdict (authoritative): **invalid_patch** (not measured)
- Host reason: Malformed patch hunk

### Attempt 2 (hypothesis `H1`)

- Patch digest: `bb2930a12a552327b3dda198a5544560b0b1fa1a3db85c21c265ee57a29c39c2`
- Host verdict (authoritative): **accepted**
- Speedup: 1.140×; observed band: 1.063×–1.191×
- Tests: 991 passed, 0 failed, 0 errors
- Baseline median 0.281287 s (CV 3.57%); candidate median 0.246803 s (CV 1.22%)
- Host reason: Observed speedup band clears the configured minimum

## Model findings (model-generated, not authoritative)

- Bottleneck: Parsing dominates this run: parse (FN-92563f-006) has 0.702s cumulative out of a 0.813s workload, and the cost is spread over per-token/per-character work rather than one deep function. _expression (FN-92563f-001) is the top self-time entry (0.1473s, 18.1% of profile) over 87000 calls, followed by the lexer generator tokenize (FN-92563f-011, 0.1436s, 17.7%), _next (FN-92563f-008, 0.0429s), _current_token (FN-92563f-012, 0.0351s over 446000 calls) and builtin getattr (FN-92563f-015, 0.0287s over 164200 calls). The parse cache in SRC-92563f-020 provides no reuse here: 3200 parse calls produce 3200 _do_parse calls and 3200 _parse calls, so every expression is fully re-lexed and re-parsed. The remaining cost is therefore inherent per token, and the tractable part is the per-token dispatch overhead (dynamic getattr with '%' string building, tiny accessor methods called hundreds of thousands of times).
- Observation: parse (FN-92563f-006): 3200 calls, 0.0028s self, 0.7021s cumulative; its only callee chain is _do_parse (FN-92563f-007, 3200 calls) -> _parse (FN-92563f-002, 3200 calls). One _do_parse per parse call means the _CACHE lookup in SRC-92563f-020 never hit in this run.
- Observation: _expression (FN-92563f-001): 87000 total calls but 3200 primitive calls (recursive descent), 0.1473s self (18.1% of profile), 0.4451s cumulative, 10 callers / 16 callees.
- Observation: _expression -> builtin getattr edge: 160000 calls, 0.0277s cumulative; getattr totals 164200 calls / 0.0287s self (3.5%). SRC-92563f-015 builds the attribute name with '_token_nud_%s' / '_token_led_%s' string formatting on every loop iteration.
- Observation: _current_token (FN-92563f-012): 446000 calls, 0.0351s self (4.3%), body is a single dict-index expression (SRC-92563f-022). Inbound edges include _expression 160000 calls/0.0130s, _parse_dot_rhs 37200/0.0032s, _parse_multi_select_list 20400/0.0016s.
- Observation: tokenize (FN-92563f-011): 274600 generator resumptions, 0.1436s self (17.7%), 0.2154s cumulative; its dominant callee is _next (FN-92563f-008) with 324200 calls / 0.0344s of _next's 0.0429s self (5.3% of profile).
- Observation: _match (FN-92563f-013): 98200 calls, 0.0332s self, 0.0479s cumulative; called 16600 times from _expression (0.0507s cumulative) and 20400 times from _parse_multi_select_list (FN-92563f-017). Its source (SRC-92563f-023) comments that _current_token is 'inline'd' but still calls self._current_token().
- Observation: _parse self time is 0.0368s over 3200 calls (11.5us/call); SRC-92563f-016 shows it materializes the whole token stream with list(self.tokenizer), i.e. it drives the generator 274600 times before parsing starts.
- Observation: Entry point workload (FN-92563f-009, trusted infrastructure, 1 call) issues 3200 parse calls (0.7021s) and 2000 search calls (FN-92563f-010, 0.0996s cumulative, of which visit FN-92563f-014 is 0.0950s).
- Hypothesis `H1`: The parser resolves its nud/led handlers by name at runtime instead of by a precomputed table. Because _expression is the recursive-descent core and runs 50 getattr calls per primitive call, the same small set of token types is re-formatted and re-resolved tens of thousands of times. Replacing the dynamic lookup with a dict keyed by token type (built once, mapping to the same bound methods, with the existing _error_nud_token default and the led-is-None error path preserved) removes the string formatting and the attribute resolution from the inner loop while producing identical handler selection. (risk: The dispatch table must stay in sync with the _token_nud_*/_token_led_* method names and must be built after the class body; a class-level table would bypass subclass overrides of individual handlers, and the led-miss branch must still raise the same parse error via _error_led_token.)
- Hypothesis `H2`: A one-line accessor is invoked once or twice per token in the parser's inner loops, so the Python call overhead is paid hundreds of thousands of times for a single list index plus dict key. Reading self._tokens[self._index]['type'] directly at the hot sites in _expression's while condition and in _match's comparison keeps the same values and the same control flow but removes the per-token function call. (risk: The indexing expression gets duplicated across several methods, so any future change to token representation or bounds handling must be applied in each place; behavior is only preserved while _tokens/_index are the sole state and no subclass overrides _current_token.)
- Hypothesis `H3`: The lexer advances one character at a time through a method call, so per-character Python call overhead is paid for every character of every expression. Inlining the advance (position increment plus self._chars[self._position] fetch, with the same EOF rule that sets _current to None at _length - 1) into the character-scanning loops of tokenize removes the call from the dominant path while leaving the token stream identical. (risk: _next is also used by _match_or_else (FN-92563f-027, 42000 calls) and _consume_until (FN-92563f-028, 30600 calls), which must keep the method; duplicating the EOF/position logic risks off-by-one errors at end of input and divergence between the inlined and method versions.)
- Uncertainty: The profile shows 3200 parse calls with zero cache hits (3200 _do_parse calls), but the supplied source does not include the value of _MAX_SIZE or the workload's expression set, so it cannot be determined whether the misses come from distinct expressions (cost inherent) or from eviction of a small cache (potentially eliminable work); no hypothesis is offered for that. Source for _advance, _lookahead_token, _parse_index_expression and the lexer's _initialize_for_expression was not supplied, so their share of the remaining time is unknown. Edge measurements aggregate all calls between two functions and are not individual call sites, and the cost of the '%' string formatting inside _expression is not measured separately from the getattr edge.

## Inference accounting

- Provider/model: superlinked / deepseek-ai/DeepSeek-V4.1-Flash-1017
- Model requests: 12; tool calls: 33; denied operations: 12
- Tokens: {"input": 83073, "output": 21592, "thinking": 15216}
- LLM budget snapshot: {"estimated_exposure_usd": 3.3841283, "estimated_settled_usd": 2.0382708, "unknown_charges": 7}
- SIE budget snapshot: {"conservative_input_tokens": 78795990, "http_attempts": 1296, "settled_plus_reserved_usd": 1.124556815, "settled_usd": 0.99477, "unknown_charges": 26}
- Authorization `3473143cc2ae46e1a94b02d53d9509e9`: {"llm_exposure_after_usd": 3.3841283, "llm_exposure_before_usd": 3.3332183, "llm_run_increase_usd": 0.05091000000000001, "llm_usage": [{"input": 4644, "output": 773, "thinking": 427}, {"input": 18093, "output": 887, "thinking": 516}, {"input": 20909, "output": 1001, "thinking": 558}, {"input": 23299, "output": 6674, "thinking": 3719}, {"input": 1548, "output": 118, "thinking": 42}, {"input": 1954, "output": 782, "thinking": 704}, {"input": 2169, "output": 108, "thinking": 30}, {"input": 2264, "output": 2154, "thinking": 1387}, {"input": 1552, "output": 122, "thinking": 43}, {"input": 1964, "output": 123, "thinking": 43}, {"input": 2247, "output": 115, "thinking": 33}, {"input": 2430, "output": 8735, "thinking": 7714}], "note": "LLM charges are adapter estimates; unresolved reservations are not settlements", "sie_exposure_after_usd": 1.124556815, "sie_exposure_before_usd": 1.123946815, "sie_unresolved_after": 26}

## Candidate patch

`candidate.patch` is attempt 2 exactly as verified (digest `bb2930a12a552327b3dda198a5544560b0b1fa1a3db85c21c265ee57a29c39c2`, host verdict **accepted**, selected by independent_confirmation). It was not applied to the repository.

## Limitations

- Single workflow run: the numbers come from one baseline and one candidate measurement series, not repeated independent runs.
- One machine: timings were taken on the host that ran the workflow and may not transfer to other hardware, load or Python builds.
- The workload is operator-written: the speedup is measured only on that workload and the configured pytest selections, which may not represent real usage or full coverage.
- PerfPilot never applied the candidate patch to the operator's repository; review and apply it separately.
