# M18 smoke-test evidence

Two approved, single-use compatibility smokes run on December 7, 2026 through the real
`SuperlinkedProvider` with `perfpilot models smoke`. Both used the same synthetic scenario
(`ac593fef1e862a64…`): a 10-line synthetic module, host tools with typed references, and the real
`InvestigationResult` and `CandidateProposal` schemas. No repository source, retrieval or Docker
work was involved, and no failure was induced.

| Directory | Models (in order) | Cap | Billed | Unresolved |
| --- | --- | --- | --- | --- |
| `smoke-1-be396525` | GLM-5.4 (90 s), DeepSeek V4.1 Flash high/high, GLM-5.3-Flash | $0.74 | $0.03929 (17 requests) | $0.17632 (2 timeouts) |
| `smoke-2-bd624153` | GLM-5.4 (180 s), DeepSeek V4.1 Flash high/none | $0.70 | $0.06327 (12 requests) | $0 (one 402 settled at $0) |

Together the two smokes added $0.27888 of LLM exposure ($0.10256 settled, $0.17632 unresolved),
below the operator's $1 limit. Historical ledger rows are unchanged.

Each directory holds:

- `authorization.json`: the approved manifest (contracts, caps, ledgers, scenario digest);
- `consumption.json`: the single-use consumption record;
- `evidence.json`: per-model results, host validation, tool trace and one sanitized billing
  record per physical request (status, latency, serialized input bytes, reservation, token usage,
  debited credits, settlement).

The evidence holds no credentials, no repository source and no reasoning text. None of the
models returned reasoning content; only reasoning token counts appear. Absolute local paths were
replaced with `.`. The structured outputs are the models' answers about the synthetic module.
