# JMESPath self-service evaluation (M22.1) — sanitized evidence

This run is separate from the three-case SymPy evaluation. It does not change that evaluation's
2/3 success rate or its 1.605× geometric mean.

- **Repository:** `jmespath/jmespath.py` at `2812594e69d43098ef60f81f4efc404c071b0418`, onboarded
  by the operator through Studio (M22).
- **Run:** `92563f0d99044ce48fcf3c013cf3a5f4`, using Superlinked DeepSeek V4.1 Flash and the
  M19 policy.
- **Verdict (host):** accepted. Independent confirmation against a fresh baseline gave
  **1.129×**: 0.2757 s → 0.2442 s median, band 1.072–1.180×, an 11.43% runtime reduction, with
  991 tests passed, 0 failed and 1 skipped. The initial verification measured 1.140×.
- **Candidates:** candidate 1 was rejected as a malformed patch and never executed. Candidate 2
  is accepted and independently confirmed.
- **Cost recorded:** +$0.05091 LLM exposure (12 requests, adapter estimate) and +$0.00061 SIE,
  settled, with no unresolved reservation added. The run took 141.82 s.

## Files

| File | Content |
| --- | --- |
| `accepted.patch` | The exact independently confirmed candidate, sha256 `bb2930a12a552327b3dda198a5544560b0b1fa1a3db85c21c265ee57a29c39c2`. Never applied to the repository. |
| `report.md` | The engineering report from `perfpilot repo report`'s generator. |
| `report.json` | The Studio report data: verdicts, raw timing samples, hotspots, retrieval trace, candidates and source digests. Host paths are removed. |
| `differential/probe.py` | The read-only differential probe (network-disabled container, original against patched copy). |
| `differential/summary.json` | Its result: 6,908 expressions, 0 differences, plus subclass and thread checks. |
| `SHA256SUMS` | Digests of the files above. |

Raw ledgers, authorization and consumption files, verification reports with host paths, and
credentials are not published. They remain in the operator's git-ignored local artifacts.

## Semantic limitations of the accepted patch

The patch replaces the per-token `getattr(self, '_token_nud_%s' % type)` lookup in
`Parser._expression` with a dispatch table. The table is built once per class from `dir(cls)`
and cached on the class as `_nud_led_dispatch`. No difference was observed, but the behaviour
changes in these cases:

- **Instance attributes are ignored.** A handler attached to one parser instance is no longer
  used. Subclass overrides still work, because each class builds its own table.
- **The table can go stale.** Handlers added to or monkeypatched on a class after its first
  parse are not seen. The class also gains a new attribute.
- **Handlers must be plain methods.** A `staticmethod` or `classmethod` handler would receive the
  wrong arguments. All upstream handlers are plain methods.
- **Concurrent first use** can build the table twice. This is harmless, because the build is
  idempotent.

Full audit: [M22.1](../M22.1.md).
