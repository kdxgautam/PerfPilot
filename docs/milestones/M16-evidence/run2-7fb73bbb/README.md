# M16 sqlparse run 2: no candidate (host refused an unsupported reference)

Run `7fb73bbb2cce4c72b56c3d017675287c`. **No candidate patch was produced and no speedup is
claimed.** The investigation proposed two hypotheses, but one cited a malformed runtime identity
that the host could not match to any exposed profile function, so the host ended the run as
`insufficient_evidence` before candidate generation.

Files: `report.md`, `evidence.json` (standalone report), `baseline.json` (the run's fresh
baseline), `sie-traces.json` (both searches and SIE request rows), `accounting.json` (per-request
LLM figures and every host denial), `terminal.cast`/`terminal.txt` (recorded session) and
`SHA256SUMS`. Host paths are replaced with `<repo>` and `~`. See [M16](../../M16.md).
