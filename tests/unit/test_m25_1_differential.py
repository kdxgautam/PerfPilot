"""M25.1 differential verification contract and runner tests (100% offline)."""

from __future__ import annotations

import pytest

from perfpilot.differential.runner import (
    MAX_MISMATCH_SAMPLES,
    compare_observations,
    corpus_digest,
    observe_callable,
    run_differential,
)
from perfpilot.schemas.differential import (
    CaseObservation,
    DifferentialCase,
    DifferentialSpec,
    NormalizationConfig,
)


def _spec(cases: list[DifferentialCase], **kwargs) -> DifferentialSpec:
    return DifferentialSpec(
        callable_module="sample",
        callable_name="transform",
        seed=42,
        cases=cases,
        **kwargs,
    )


def test_exact_equivalence_passes_with_stable_digest():
    spec = _spec(
        [
            DifferentialCase(case_id="c1", args=[1, 2]),
            DifferentialCase(case_id="c2", args=["hi"]),
        ]
    )
    assert corpus_digest(spec) == corpus_digest(spec)

    def fn(x, y=None):
        return [x, y] if y is not None else f"{x}!"

    verdict = run_differential(
        spec,
        baseline_runner=lambda s: observe_callable(
            fn, s.cases, max_output_bytes=s.max_output_bytes
        ),
        candidate_runner=lambda s: observe_callable(
            fn, s.cases, max_output_bytes=s.max_output_bytes
        ),
    )
    assert verdict.status == "passed"
    assert verdict.mismatches_total == 0
    assert verdict.cases_compared == 2
    assert verdict.baseline_repeatable is True


def test_value_whitespace_and_ordering_mismatches_are_caught():
    spec = _spec([DifferentialCase(case_id="ws"), DifferentialCase(case_id="ord")])
    base = observe_callable(lambda: "a ", [spec.cases[0]]) + observe_callable(
        lambda: [1, 2], [spec.cases[1]]
    )
    cand = observe_callable(lambda: "a", [spec.cases[0]]) + observe_callable(
        lambda: [2, 1], [spec.cases[1]]
    )
    verdict = compare_observations(base, cand, spec)
    assert verdict.status == "semantic_difference"
    assert verdict.mismatches_total == 2
    assert [m.kind for m in verdict.mismatches_sample] == ["value_mismatch", "value_mismatch"]


def test_strict_type_mismatches_are_caught():
    spec = _spec(
        [
            DifferentialCase(case_id="bool_int"),
            DifferentialCase(case_id="list_tuple"),
            DifferentialCase(case_id="int_float"),
        ]
    )
    base = (
        observe_callable(lambda: 1, [spec.cases[0]])
        + observe_callable(lambda: [1, 2], [spec.cases[1]])
        + observe_callable(lambda: 1, [spec.cases[2]])
    )
    cand = (
        observe_callable(lambda: True, [spec.cases[0]])
        + observe_callable(lambda: (1, 2), [spec.cases[1]])
        + observe_callable(lambda: 1.0, [spec.cases[2]])
    )
    verdict = compare_observations(base, cand, spec)
    assert verdict.status == "semantic_difference"
    assert verdict.mismatches_total == 3
    assert all(m.kind == "type_mismatch" for m in verdict.mismatches_sample)


def test_exception_handling_and_float_tolerance():
    spec = _spec(
        [
            DifferentialCase(case_id="same_exc"),
            DifferentialCase(case_id="diff_exc"),
            DifferentialCase(case_id="ok_vs_exc"),
        ]
    )

    def raise_val():
        raise ValueError("bad")

    def raise_type():
        raise TypeError("bad")

    base = (
        observe_callable(raise_val, [spec.cases[0]])
        + observe_callable(raise_val, [spec.cases[1]])
        + observe_callable(lambda: 1, [spec.cases[2]])
    )
    cand = (
        observe_callable(raise_val, [spec.cases[0]])
        + observe_callable(raise_type, [spec.cases[1]])
        + observe_callable(raise_val, [spec.cases[2]])
    )
    verdict = compare_observations(base, cand, spec)
    assert verdict.status == "semantic_difference"
    assert verdict.mismatches_total == 2
    assert {m.case_id: m.kind for m in verdict.mismatches_sample} == {
        "diff_exc": "exception_mismatch",
        "ok_vs_exc": "status_mismatch",
    }

    # float_abs_tol allows small drift and rejects larger drift
    fspec = _spec(
        [DifferentialCase(case_id="f1")],
        normalization=NormalizationConfig(float_abs_tol=1e-6),
    )
    ok_v = compare_observations(
        observe_callable(lambda: 1.0, fspec.cases),
        observe_callable(lambda: 1.0 + 5e-7, fspec.cases),
        fspec,
    )
    assert ok_v.status == "passed"
    bad_v = compare_observations(
        observe_callable(lambda: 1.0, fspec.cases),
        observe_callable(lambda: 1.0 + 1e-4, fspec.cases),
        fspec,
    )
    assert bad_v.status == "semantic_difference"


def test_flaky_unserializable_oversized_and_timeout_oracles():
    spec = _spec([DifferentialCase(case_id="c1")])
    counter = {"n": 0}
    candidate_called = {"called": False}

    def flaky(s):
        counter["n"] += 1
        return observe_callable(lambda: counter["n"], s.cases)

    def cand(s):
        candidate_called["called"] = True
        return observe_callable(lambda: 1, s.cases)

    flaky_v = run_differential(spec, baseline_runner=flaky, candidate_runner=cand)
    assert flaky_v.status == "oracle_invalid" and flaky_v.baseline_repeatable is False
    assert candidate_called["called"] is False

    # Unserializable baseline
    uns_v = run_differential(
        spec,
        baseline_runner=lambda s: observe_callable(lambda: object(), s.cases),
        candidate_runner=cand,
    )
    assert uns_v.status == "oracle_invalid"
    assert candidate_called["called"] is False

    # Oversized baseline
    ovr_v = run_differential(
        _spec([DifferentialCase(case_id="c1")], max_output_bytes=256),
        baseline_runner=lambda s: observe_callable(
            lambda: "x" * 1000, s.cases, max_output_bytes=s.max_output_bytes
        ),
        candidate_runner=cand,
    )
    assert ovr_v.status == "oracle_invalid"

    # Timeout
    t_v = compare_observations(
        observe_callable(lambda: 1, spec.cases),
        [CaseObservation(case_id="c1", status="timeout")],
        spec,
    )
    assert t_v.status == "timed_out"


def test_mismatch_sample_cap_and_max_cases_enforcement():
    cases = [DifferentialCase(case_id=f"c{i}", args=[i]) for i in range(40)]
    spec = _spec(cases)
    verdict = run_differential(
        spec,
        baseline_runner=lambda s: observe_callable(lambda x: x, s.cases),
        candidate_runner=lambda s: observe_callable(lambda x: x + 1, s.cases),
    )
    assert verdict.status == "semantic_difference"
    assert verdict.mismatches_total == 40
    assert len(verdict.mismatches_sample) == MAX_MISMATCH_SAMPLES

    too_many = _spec(cases, max_cases=10)
    with pytest.raises(ValueError, match="exceeding max_cases"):
        run_differential(
            too_many,
            baseline_runner=lambda s: observe_callable(lambda x: x, s.cases),
            candidate_runner=lambda s: observe_callable(lambda x: x, s.cases),
        )
