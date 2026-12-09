# Superlinked model contracts

Operator contracts for `--provider superlinked --model-contract FILE` and for
`perfpilot models smoke`. Each one is bound to a catalog digest taken on December 7, 2026. A
catalog change refuses the contract until it is reviewed and its digest updated. See
[docs/superlinked-provider.md](../../docs/superlinked-provider.md).

| File | Status |
| --- | --- |
| `deepseek-v4.1-flash-high.json` | Experimental alternative (published price) |
| `deepseek-v4.1-flash-high-structured-none.json` | Diagnostic only (smoke 2) |
| `glm-5.4.json` | Deferred: investigation requests timed out at 180 s. The $3 / $9 price is a provisional operator ceiling; measured billing was $1.40 / $4.40 |
| `glm-5.3-flash.json` | Deferred |
| `qwen3.8-27b-256k.json` | Deferred, untested; the price is a provisional operator ceiling |
