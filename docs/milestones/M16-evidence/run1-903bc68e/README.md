# M16 sqlparse evidence: no candidate (provider TimeoutError)

Run `903bc68e31494f779171d38e629eeb91` on sqlparse 0.6.1 (`09dbe1ee…`). **No candidate patch was
produced and no speedup is claimed.** Not part of the three-case evaluation, the evidence bundle
or the dashboard.

| File | Contents |
| --- | --- |
| `report.md`, `evidence.json` | Standalone report from `perfpilot repo report` |
| `baselines.json` | Original invalid baseline (diagnostic, with the `xpass`) and the revised valid baseline |
| `sie-traces.json` | Both search traces (query, methods, status, latency, ranked hits) and every SIE request row for indexing and retrieval |
| `accounting.json` | Per-request LLM reservations and settlements, live and index accounting |
| `terminal.cast`, `terminal.txt` | Recorded terminal session (asciicast v2) and plain transcript |
| `SHA256SUMS` | Digests of the files above |

Host paths are replaced with `<repo>` and `~`. See [M16](../../M16.md).
