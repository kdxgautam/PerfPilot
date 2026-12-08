# M16 sqlparse evidence

Two operator-approved live investigations of sqlparse 0.6.1 (`09dbe1ee…`) with the frozen
correctness selection. **Neither produced a candidate patch; no speedup is claimed.** Neither run
is part of the three-case evaluation, the evidence bundle or the dashboard.

| Run | Outcome | Evidence |
| --- | --- | --- |
| 1 `903bc68e…` | `TimeoutError`: an OpenAI generation request exceeded the 90 s per-request timeout | [run1-903bc68e](run1-903bc68e/) |
| 2 `7fb73bbb…` | `insufficient_evidence`: a hypothesis cited a malformed runtime identity, refused by the host | [run2-7fb73bbb](run2-7fb73bbb/) |

Each directory has its own `SHA256SUMS`. See [M16](../M16.md).
