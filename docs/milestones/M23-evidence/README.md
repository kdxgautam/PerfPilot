# M23 authorized live run under a parent plan — sanitized evidence

This was one operator-authorized paid run (December 12, 2026) through the real one-click path:
bare `perfpilot studio`, the real orchestrator and the real CLI. It is separate from the
three-case SymPy evaluation and from the JMESPath evaluation.

- **Parent:** `21a8d5940c610cad87dba6df69b12ed9` for python-tabulate (built-in configuration).
  Ceilings were $0.05 indexing, $0.75 inference and $0.80 combined, with a 60-minute deadline.
  The model was Superlinked DeepSeek V4.1 Flash (high) with the M19 policy. There was one typed
  approval and no other approval.
- **Stages:**
  - **Skipped:** image (pinned by ID), register (built-in), derived images (all present) and
    source index (all cached).
  - **Completed or authorized:** inputs, `repo check` and live preflight. The parent approved
    the CLI-written live manifest after the identity checks.
  - **Then:** the live run and the report.
- **Reservation:** $0.749929 (LLM $0.4913 plus retrieval $0.2586), held at its maximum after
  consumption as designed.
- **Recorded spend:**
  - LLM exposure rose by $0.10121: $0.05534 settled across 8 attempts, plus one unresolved
    $0.04587 reservation that stays in the ledger.
  - SIE rose by $0.00182, settled, with no unresolved reservation added.
  - The run took 255.0 s.
- **Host verdict:** accepted and independently confirmed at **1.137×**. The fresh baseline median
  was 0.5954 s against 0.5238 s for the candidate, with a band of 1.090–1.201× and an 11.95%
  runtime reduction. 296 tests passed, 0 failed and 16 were skipped.

## The accepted patch is not semantically equivalent

`accepted.patch` changes `tabulate/__init__.py` so that the header-width pass measures only the
first non-empty cell of each column. Its comment assumes `_align_column` has already padded every
cell to the same width.

The differential probe (`differential/probe.py`, network-disabled run image, original against
patched copy) rendered 4,000 generated tables. **129 render differently**: 103 contain multiline
cells, 12 use `maxcolwidths`, and 21 have neither. An example of the last group is
`headers="keys", stralign=None` with cells of different lengths. In these cases the cells are
not padded to a common width, so table borders and column widths shrink.

The protected test selection does not cover these cases, and the patch passed it. The host
verdict is correct for the tests it ran, but this patch **should not be applied**. The result
shows that the host's correctness gate is only as strong as the selected tests.

## Files

`accepted.patch`, `report.md`, `report.json`, `parent-plan.json`, `parent-ledger.json`,
`parent-stages.json`, `differential/probe.py` and `differential/summary.json`. Raw ledgers,
authorization and consumption files, and host paths are not published.
