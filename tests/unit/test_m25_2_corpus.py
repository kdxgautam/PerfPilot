"""Unit tests for M25.2 differential corpus construction and adversarial cases."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from perfpilot.differential.corpus import (
    build_adversarial_string_cases,
    build_adversarial_table_cases,
    build_json_compliance_corpus,
    freeze_corpus,
    merge_cases,
)
from perfpilot.differential.runner import (
    compare_observations,
    corpus_digest,
    observe_callable,
    run_differential,
)
from perfpilot.schemas.differential import CaseObservation, DifferentialCase, DifferentialSpec

REPO_ROOT = Path(__file__).resolve().parents[2]
M23_DIFF_SUMMARY = (
    REPO_ROOT / "docs" / "milestones" / "M23-evidence" / "differential" / "summary.json"
)
JMESPATH_BENCHMARKS = (
    REPO_ROOT / "repositories" / "jmespath.py" / "tests" / "compliance" / "benchmarks.json"
)


def _orig_format_table(
    rows: Any,
    headers: Any = None,
    stralign: str | None = "left",
    maxcolwidths: list[int | None] | None = None,
    tablefmt: str = "plain",
) -> str:
    """Reference formatter handling multiline cells, maxcolwidths, headers='keys', and stralign."""
    if headers == "keys":
        keys = list(rows[0].keys()) if rows else []
        norm_rows = [["" if r.get(k) is None else str(r.get(k)) for k in keys] for r in rows]
        hdr = [str(k) for k in keys]
    else:
        hdr = [str(h) for h in (headers or [])]
        norm_rows = [["" if cell is None else str(cell) for cell in r] for r in rows]

    def _split_cell(text: str, width_cap: int | None) -> list[str]:
        parts: list[str] = []
        for line in text.split("\n"):
            if width_cap is not None and len(line) > width_cap:
                parts.extend(line[i : i + width_cap] for i in range(0, len(line), width_cap))
            else:
                parts.append(line)
        return parts or [""]

    ncols = max([len(hdr), *(len(r) for r in norm_rows)], default=0)
    sep = "\t" if tablefmt == "tsv" else " | "
    align = stralign or "left"

    def _pad(text: str, width: int) -> str:
        if align == "right":
            return text.rjust(width)
        if align == "center":
            return text.center(width)
        return text.ljust(width)

    split_rows = [
        [
            _split_cell(
                r[c] if c < len(r) else "",
                maxcolwidths[c] if maxcolwidths and c < len(maxcolwidths) else None,
            )
            for c in range(ncols)
        ]
        for r in norm_rows
    ]
    widths = [0] * ncols
    for c in range(ncols):
        if c < len(hdr):
            widths[c] = max(widths[c], len(hdr[c]))
        for sr in split_rows:
            widths[c] = max(widths[c], *(len(ln) for ln in sr[c]))

    out_lines: list[str] = []
    if hdr:
        out_lines.append(
            sep.join(_pad(hdr[c] if c < len(hdr) else "", widths[c]) for c in range(ncols))
        )
    for sr in split_rows:
        height = max((len(col) for col in sr), default=1)
        for line_idx in range(height):
            out_lines.append(
                sep.join(
                    _pad(sr[c][line_idx] if line_idx < len(sr[c]) else "", widths[c])
                    for c in range(ncols)
                )
            )
    return "\n".join(out_lines)


def _buggy_first_cell_format_table(
    rows: Any,
    headers: Any = None,
    stralign: str | None = "left",
    maxcolwidths: list[int | None] | None = None,
    tablefmt: str = "plain",
) -> str:
    """Buggy optimization: computes column width only from first row's first line."""
    if headers == "keys":
        keys = list(rows[0].keys()) if rows else []
        norm_rows = [["" if r.get(k) is None else str(r.get(k)) for k in keys] for r in rows]
        hdr = [str(k) for k in keys]
    else:
        hdr = [str(h) for h in (headers or [])]
        norm_rows = [["" if cell is None else str(cell) for cell in r] for r in rows]

    ncols = max([len(hdr), *(len(r) for r in norm_rows)], default=0)
    sep = "\t" if tablefmt == "tsv" else " | "
    align = stralign or "left"

    def _pad(text: str, width: int) -> str:
        if align == "right":
            return text.rjust(width)
        if align == "center":
            return text.center(width)
        return text.ljust(width)

    # Bug: only inspects header and first line of the first row; ignores multiline expansion
    # and maxcolwidths wrapping.
    widths = [0] * ncols
    for c in range(ncols):
        if c < len(hdr):
            widths[c] = max(widths[c], len(hdr[c]))
        if norm_rows and c < len(norm_rows[0]):
            widths[c] = max(widths[c], len(norm_rows[0][c].split("\n")[0]))

    out_lines: list[str] = []
    if hdr:
        out_lines.append(
            sep.join(_pad(hdr[c] if c < len(hdr) else "", widths[c]) for c in range(ncols))
        )
    for r in norm_rows:
        out_lines.append(
            sep.join(_pad(r[c] if c < len(r) else "", widths[c]) for c in range(ncols))
        )
    return "\n".join(out_lines)


def test_tabulate_regression_caught_by_adversarial_table_corpus() -> None:
    uniform_spec = DifferentialSpec(
        callable_module="tabulate",
        callable_name="tabulate",
        cases=[
            DifferentialCase(
                case_id="basic_uniform",
                args=[[["a", "b"], ["c", "d"]]],
                kwargs={"headers": ["h0", "h1"]},
                tags=["basic"],
            )
        ],
    )
    uniform_verdict = run_differential(
        uniform_spec,
        baseline_runner=lambda s: observe_callable(_orig_format_table, s.cases),
        candidate_runner=lambda s: observe_callable(_buggy_first_cell_format_table, s.cases),
    )
    assert uniform_verdict.status == "passed"

    adv_spec = DifferentialSpec(
        callable_module="tabulate",
        callable_name="tabulate",
        cases=build_adversarial_table_cases(seed=0, count=20),
    )
    adv_verdict = run_differential(
        adv_spec,
        baseline_runner=lambda s: observe_callable(_orig_format_table, s.cases),
        candidate_runner=lambda s: observe_callable(_buggy_first_cell_format_table, s.cases),
    )
    assert adv_verdict.status == "semantic_difference"
    assert adv_verdict.mismatches_total > 0
    seen_tags = {tag for m in adv_verdict.mismatches_sample for tag in m.tags}
    assert "multiline" in seen_tags
    assert "maxcolwidths" in seen_tags


def test_m23_tabulate_evidence_example_is_flagged_as_value_mismatch() -> None:
    assert M23_DIFF_SUMMARY.is_file()
    summary = json.loads(M23_DIFF_SUMMARY.read_text(encoding="utf-8"))
    example = summary["examples"][0]
    spec = DifferentialSpec(
        callable_module="tabulate",
        callable_name="tabulate",
        cases=[
            DifferentialCase(
                case_id="m23_example_0",
                args=[example["rows"]],
                kwargs=example["kwargs"],
                tags=["m23_evidence", "table"],
            )
        ],
    )
    base_obs = observe_callable(lambda *_a, **_kw: example["original"]["ok"], spec.cases)
    cand_obs = observe_callable(lambda *_a, **_kw: example["candidate"]["ok"], spec.cases)
    verdict = compare_observations(base_obs, cand_obs, spec)
    assert verdict.status == "semantic_difference"
    assert verdict.mismatches_total == 1
    assert verdict.mismatches_sample[0].kind == "value_mismatch"


def _simple_eval(expr: str, data: Any) -> Any:
    """Tiny dotted-path evaluator sufficient for compliance corpus unit tests."""
    if "||" in expr:
        for part in (p.strip() for p in expr.split("||")):
            val = _simple_eval(part, data)
            if val is not None and val is not False:
                return val
        return None
    cur: Any = data
    for key in expr.split("."):
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
    return cur


def _mutated_eval(expr: str, data: Any) -> Any:
    val = _simple_eval(expr, data)
    if val is None and "." in expr:
        return False
    return val


def test_json_compliance_corpus_synthetic_and_symlink_skip(tmp_path: Path) -> None:
    grouped = tmp_path / "grouped.json"
    grouped.write_text(
        json.dumps(
            [
                {
                    "given": {"a": {"b": True}, "c": 1},
                    "cases": [
                        {"expression": "a.b", "result": True},
                        {"expression": "a.missing", "result": None},
                        {"expression": "missing || c", "result": 1},
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    flat = tmp_path / "flat.json"
    flat.write_text(
        json.dumps([{"expression": "c", "given": {"c": 42}, "result": 42}]),
        encoding="utf-8",
    )
    link = tmp_path / "symlink.json"
    os.symlink(grouped, link)

    spec_1 = build_json_compliance_corpus(
        [grouped, flat, link],
        callable_module="fake_mod",
        callable_name="search",
        seed=7,
    )
    spec_2 = build_json_compliance_corpus(
        [link, flat, grouped],
        callable_module="fake_mod",
        callable_name="search",
        seed=7,
    )
    assert len(spec_1.cases) == 4
    assert all("upstream_compliance" in c.tags for c in spec_1.cases)
    assert [c.case_id for c in spec_1.cases] == [
        "upstream_0000",
        "upstream_0001",
        "upstream_0002",
        "upstream_0003",
    ]
    assert corpus_digest(spec_1) == corpus_digest(spec_2)

    pass_verdict = run_differential(
        spec_1,
        baseline_runner=lambda s: observe_callable(_simple_eval, s.cases),
        candidate_runner=lambda s: observe_callable(_simple_eval, s.cases),
    )
    assert pass_verdict.status == "passed"

    fail_verdict = run_differential(
        spec_1,
        baseline_runner=lambda s: observe_callable(_simple_eval, s.cases),
        candidate_runner=lambda s: observe_callable(_mutated_eval, s.cases),
    )
    assert fail_verdict.status == "semantic_difference"
    assert fail_verdict.mismatches_total == 1


def test_real_jmespath_compliance_benchmarks_corpus() -> None:
    if not JMESPATH_BENCHMARKS.is_file():
        pytest.skip("jmespath.py compliance benchmarks.json not present")
    spec = build_json_compliance_corpus(
        [JMESPATH_BENCHMARKS],
        callable_module="jmespath",
        callable_name="search",
        max_cases=50,
        seed=0,
    )
    assert len(spec.cases) > 0
    assert spec.cases[0].case_id == "upstream_0000"
    assert "upstream_compliance" in spec.cases[0].tags
    assert corpus_digest(spec) == corpus_digest(
        build_json_compliance_corpus(
            [JMESPATH_BENCHMARKS],
            callable_module="jmespath",
            callable_name="search",
            max_cases=50,
            seed=0,
        )
    )
    # Run equivalence and subtle mutation on first 5 cases (all dotted/|| expressions).
    small = spec.model_copy(update={"cases": spec.cases[:5]})
    assert (
        run_differential(
            small,
            baseline_runner=lambda s: observe_callable(_simple_eval, s.cases),
            candidate_runner=lambda s: observe_callable(_simple_eval, s.cases),
        ).status
        == "passed"
    )
    assert (
        run_differential(
            small,
            baseline_runner=lambda s: observe_callable(_simple_eval, s.cases),
            candidate_runner=lambda s: observe_callable(_mutated_eval, s.cases),
        ).status
        == "semantic_difference"
    )


def test_adversarial_string_corpus_determinism_and_coverage() -> None:
    c1 = build_adversarial_string_cases(seed=42, count=24)
    c2 = build_adversarial_string_cases(seed=42, count=24)
    c3 = build_adversarial_string_cases(seed=99, count=24)
    assert c1 == c2
    assert c1[:12] == c3[:12]
    assert c1[12:] != c3[12:]
    assert len(c1) == 24
    values = [c.args[0] for c in c1]
    assert "" in values
    assert "a" in values
    assert any(v.isspace() and len(v) > 1 for v in values)
    assert any(v.startswith(" ") and v.endswith(" ") and v.strip() for v in values)
    assert any("\n" in v for v in values)
    assert any("日本語" in v for v in values)
    assert any("\u0301" in v for v in values)
    assert any("\U0001f600" in v for v in values)
    assert any("\x1b[" in v for v in values)
    assert "0042" in values


def test_merge_cases_deduplicates_and_handles_collisions() -> None:
    a = [
        DifferentialCase(case_id="c0", args=["x"], kwargs={}),
        DifferentialCase(case_id="c1", args=["y"], kwargs={"k": 1}),
    ]
    b = [
        DifferentialCase(case_id="dup", args=["x"], kwargs={}),
        DifferentialCase(case_id="c0", args=["z"], kwargs={}),
        DifferentialCase(case_id="c2", args=["w"], kwargs={}),
    ]
    merged = merge_cases(a, b, max_cases=3)
    assert len(merged) == 3
    assert [c.args[0] for c in merged] == ["x", "y", "z"]
    assert merged[2].case_id != "c0"
    assert len({c.case_id for c in merged}) == 3


def test_freeze_corpus_gate_passes_and_rejects_bad_baselines() -> None:
    spec = DifferentialSpec(
        callable_module="builtins",
        callable_name="len",
        cases=build_adversarial_string_cases(seed=0, count=5),
    )
    frozen_spec, digest, obs = freeze_corpus(
        spec,
        baseline_runner=lambda s: observe_callable(len, s.cases),
    )
    assert frozen_spec is spec
    assert digest == corpus_digest(spec)
    assert len(obs) == 5

    # Flaky baseline must raise ValueError.
    calls = {"n": 0}

    def _flaky(s: DifferentialSpec) -> list[CaseObservation]:
        calls["n"] += 1
        offset = calls["n"]
        return observe_callable(lambda x: len(x) + offset, s.cases)

    with pytest.raises(ValueError, match="not repeatable"):
        freeze_corpus(spec, baseline_runner=_flaky)

    # Unserializable baseline output must raise ValueError.
    with pytest.raises(ValueError, match="unserializable"):
        freeze_corpus(
            spec,
            baseline_runner=lambda s: observe_callable(lambda _x: object(), s.cases),
        )

    # Oversized baseline output must raise ValueError.
    tiny = spec.model_copy(update={"max_output_bytes": 256})
    with pytest.raises(ValueError, match="oversized"):
        freeze_corpus(
            tiny,
            baseline_runner=lambda s: observe_callable(
                lambda _x: "a" * 512,
                s.cases,
                max_output_bytes=s.max_output_bytes,
            ),
        )

    # Timed-out baseline output must raise ValueError.
    with pytest.raises(ValueError, match="timeout"):
        freeze_corpus(
            spec,
            baseline_runner=lambda s: [
                CaseObservation(case_id=c.case_id, status="timeout") for c in s.cases
            ],
        )
