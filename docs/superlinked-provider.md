# Superlinked generation provider (experimental, M18)

PerfPilot can run its investigation and optimization roles on Superlinked (SIE Serverless)
generation models. This is an **experimental** alternative to the reference provider,
OpenAI `gpt-6.2-sol` at medium reasoning. Evidence and decisions are in
[M18](milestones/M18.md).

## Provider status

| Model | Status | Contract | Basis |
| --- | --- | --- | --- |
| OpenAI `gpt-6.2-sol`, medium reasoning | **Default reference provider** for comparisons | built in (`--provider openai`) | M14 1.924× verified run; M18 E4 found the largest candidate effect (unverified) |
| `deepseek-ai/DeepSeek-V4.1-Flash-1017`, high reasoning | **Experimental alternative** | [`examples/models/deepseek-v4.1-flash-high.json`](../examples/models/deepseek-v4.1-flash-high.json) | Passed the candidate smoke; E1 completed the workflow ($0.048), 3 correct candidates, all inconclusive (≈1.08×) |
| `zai-org/GLM-5.4` | **Deferred**: investigation requests time out | [`examples/models/glm-5.4.json`](../examples/models/glm-5.4.json) | Candidate smoke passed on retry; E3 ended with a 180 s request timeout during investigation |
| `zai-org/GLM-5.3-Flash:relay` | Deferred | [`examples/models/glm-5.3-flash.json`](../examples/models/glm-5.3-flash.json) | Smoke only; 90 s timeouts |
| `Qwen/Qwen3.8-27B-FP8:h100-256k-batch-no-spec` | Deferred | [`examples/models/qwen3.8-27b-256k.json`](../examples/models/qwen3.8-27b-256k.json) | Not tested; no reasoning phase |

[`deepseek-v4.1-flash-high-structured-none.json`](../examples/models/deepseek-v4.1-flash-high-structured-none.json)
is a diagnostic contract used once in smoke 2 (no reasoning on the structured call). It is not a
recommended configuration.

The CLI's `--provider` flag still defaults to `gemini`, as in M14. Choose GPT-6.2 Sol with
`--provider openai`.

## Architecture

```text
perfpilot optimize --live --provider superlinked --model-contract F   (free preflight)
  └─ cli/live.py, cli/custom_live.py: model_terms()
       load_contract(F) → fetch the catalog entry (free GET /v1/models) → catalog_failures()
       → combined-ceiling check → pending single-use LiveAuthorization embedding the contract
perfpilot optimize --live --approval M                                (paid, single use)
  └─ every identity, catalog, digest and budget check again → consume M → workflow
       agents/workflow.py  gates sized by provider.request_timeout_seconds
       agents/superlinked_provider.py  SuperlinkedProvider.respond()
         bounded tool loop → final strict json_schema request (tool_choice "none")
         _reserve(): CombinedCeiling.admit (file lock) → reserve_request (LLM ledger)
         POST /v1/chat/completions (AsyncOpenAI, max_retries=0, with_raw_response)
         settle from X-SIE-Credits-Debited; otherwise $0 if documented not-run; else unresolved
       agents/patch_lines.py  CandidateProposalLines → canonical CandidateProposal
       M2 verification (unchanged) decides every verdict
```

- **Model contract** (`agents/model_contract.py`). One JSON file per model binds:
  - the model id;
  - `reasoning_effort` for tool rounds and `structured_reasoning_effort` for the final
    structured request (`null` means the model default);
  - the minimum context and the output allowance;
  - the physical request timeout (90, 150 or 180 s);
  - `price_basis` (`published` or `operator_ceiling`), the per-million prices and their source;
  - a sha256 digest of the catalog entry's contract fields.

  Any catalog change, missing tool or `json_schema` support, an unsupported effort or a smaller
  context refuses the contract. An unpublished price is never treated as zero. It must be an
  operator ceiling, labeled as such, and the provider's billing header is authoritative.
- **Accounting.** Each physical request is reserved before sending, at
  `(serialized request bytes + 4096) × input price + max_output_tokens × output price`.
  - Generation is recorded only in the LLM ledger (`provider = "superlinked"`); SIE retrieval stays
    in the retrieval store. Nothing is counted twice.
  - Every SIE and generation reservation passes the combined Superlinked ceiling ($20) under one
    `flock` on `artifacts/.superlinked-combined.lock`, so concurrent requests cannot jointly
    overrun it.
  - Settlement uses only `X-SIE-Credits-Debited` (1 credit = $0.00001). Documented not-run refusals
    (400, 401, 402, 403, 404, 413, 422, 429; and 503 provisioning, loading or key-state errors
    without `X-SIE-Fallback-Error`) settle at $0. Everything else, including timeouts and
    responses without billing information, stays unresolved at the full reservation.
  - A charge above the reservation, or above the contract price, is recorded and stops live work.
- **Retries.** One transport retry for timeouts, connection errors, 500/502/504 and Retry-After
  503s. It honors `Retry-After` up to 60 s and rechecks the deadline. It never retries 429, other
  4xx, `MODEL_OUTPUT_PARSE_ERROR`, a 503 after a relay attempt, budget refusals or cancellation.
- **Patch transport.** Superlinked models return candidates as `patch_lines`, an ordered array of
  diff lines. The host rebuilds the canonical patch exactly and never repairs it. Every existing
  patch rule then applies unchanged. OpenAI and Gemini keep the single `patch` string.
- **Privacy.** Reasoning text returned by a model is replayed only to the provider within the same
  tool loop and is never stored. Evidence keeps token counts and field lengths. Billing evidence
  keeps the credit, unit, upstream and request-id headers, and only the names of other `x-sie-*`
  headers.
- **Fresh baselines.** New live manifests set `fresh_baseline: true`. Superlinked manifests require
  it.

## Compatibility smoke

`perfpilot models smoke --model-contract F [...] [--candidate-only]` is a free preflight that
writes a single-use manifest with a per-model and a total cap. `--approval M` runs a synthetic
fixture (no repository source) through the real adapter and records tool use, schema and
reference validation, host patch validation and exact application, latency, tokens and the
billing headers.
