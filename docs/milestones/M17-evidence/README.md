# M17 live validation evidence: sqlparse, no accepted candidate

Run `8120ba413db04eba9defe5fd7daafc2d` on sqlparse 0.6.1 with the M17 implementation (commit
`0f0ccd5`). **No speedup is claimed.** Candidate 1 was rejected because the patch did not apply;
candidate 2 passed all 512 tests and measured 0.998× (band 0.924–1.017), no significant
improvement. Not part of the three-case evaluation, the evidence bundle or the dashboard.

| File | Contents |
| --- | --- |
| `report.md`, `evidence.json`, `candidate.patch` | Standalone report; the patch is the measured candidate, for review only |
| `agent-trace.json` | Model-facing references with canonical ids, every tool call, denials and recovery events (none occurred), model responses and the request budget per phase |
| `sie-traces.json` | Both searches and the four SIE request rows |
| `accounting.json` | Fresh in-run baseline, per-request LLM reservations and settlements, live accounting |
| `terminal.cast`, `terminal.txt` | Recorded terminal session (asciicast v2) and plain transcript |
| `SHA256SUMS` | Digests of the files above |

The patch modifies sqlparse, which is BSD licensed; see [SQLPARSE-LICENSE.txt](SQLPARSE-LICENSE.txt).
Host paths are replaced with `<repo>` and `~`. See [M17](../M17.md).
