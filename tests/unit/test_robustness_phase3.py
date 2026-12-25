"""Unit tests for Robustness Phase 3: paired interleaved A/B timing."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from perfpilot.adapters.custom import load_custom
from perfpilot.benchmarking.comparison import (
    compare_performance,
    compare_performance_paired,
    summarize,
)
from perfpilot.benchmarking.engine import VerificationEngine
from perfpilot.schemas.benchmarking import (
    PROTOCOL,
    BaselineResult,
    BenchmarkSpec,
    CorrectnessResult,
    Overhead,
    PerformanceConfig,
    RunEvidence,
    Verdict,
    VerificationPolicy,
)
from perfpilot.schemas.execution import EnvironmentConfig, ExecutionResult, ExecutionStatus

CONDITIONS = {"python": "3.12.12", "gc_enabled": False}


def _spec(
    tmp_path: Path, *, warmups: int = 1, min_samples: int = 5, max_samples: int = 8
) -> BenchmarkSpec:
    return BenchmarkSpec(
        benchmark_id="bench-interleaved",
        repository="example/repo",
        revision="a" * 40,
        environment=EnvironmentConfig(
            image="sha256:" + "b" * 64,
            repository_dir="/workspace/repo",
            writable_paths=["pkg"],
            artifact_dir=tmp_path / "artifacts",
        ),
        workload_source="def workload():\n    return 1\n",
        test_commands=[["tests"]],
        performance=PerformanceConfig(
            warmups=warmups,
            min_samples=min_samples,
            max_samples=max_samples,
            max_cv=0.05,
        ),
        policy=VerificationPolicy(minimum_speedup=1.05),
    )


def _ok_run(seconds: float, *, error: str | None = None) -> RunEvidence:
    now = datetime.now(UTC)
    return RunEvidence(
        execution=ExecutionResult(
            execution_id="e" * 32,
            args=["python"],
            status=ExecutionStatus.FAILED if error else ExecutionStatus.SUCCEEDED,
            exit_code=1 if error else 0,
            stdout="",
            stderr="",
            started_at=now,
            completed_at=now,
            duration_seconds=seconds,
        ),
        report={
            "protocol": PROTOCOL,
            "mode": "performance",
            "seconds": seconds,
            "conditions": CONDITIONS,
        },
        error=error,
        overhead=Overhead(cleanup_confirmed=True, total_seconds=seconds),
    )


def test_paired_comparison_cancels_linear_host_drift() -> None:
    cfg = PerformanceConfig(min_samples=5, max_samples=5, max_cv=0.05)
    policy = VerificationPolicy(minimum_speedup=1.05)
    # Host slows by +2% per pair (+8% total) while candidate is consistently 1.12x faster.
    base_samples = [1.00, 1.02, 1.04, 1.06, 1.08]
    cand_samples = [b / 1.12 for b in base_samples]
    base = summarize(base_samples, cfg)
    cand = summarize(cand_samples, cfg)

    unpaired = compare_performance(base, cand, policy, cfg)
    assert unpaired.verdict == Verdict.INCONCLUSIVE

    paired = compare_performance_paired(base, cand, policy, cfg)
    assert paired.verdict == Verdict.ACCEPTED
    assert paired.speedup is not None and abs(paired.speedup - 1.12) < 1e-9
    assert paired.observed_speedup_band is not None
    assert abs(paired.observed_speedup_band[0] - 1.12) < 1e-9
    assert abs(paired.observed_speedup_band[1] - 1.12) < 1e-9


def test_paired_comparison_preserves_all_m2_guards() -> None:
    cfg = PerformanceConfig(min_samples=5, max_samples=5, max_cv=0.05)
    policy = VerificationPolicy(minimum_speedup=1.05)

    # Regression
    b = summarize([1.0] * 5, cfg)
    c_slow = summarize([1.1] * 5, cfg)
    assert compare_performance_paired(b, c_slow, policy, cfg).verdict == (
        Verdict.PERFORMANCE_REGRESSION
    )

    # Below minimum speedup
    c_small = summarize([1.0 / 1.02] * 5, cfg)
    assert compare_performance_paired(b, c_small, policy, cfg).verdict == (
        Verdict.NO_SIGNIFICANT_IMPROVEMENT
    )

    # Crossing band -> inconclusive
    c_cross = summarize([1.0 / 1.02, 1.0 / 1.04, 1.0 / 1.06, 1.0 / 1.08, 1.0 / 1.05], cfg)
    assert compare_performance_paired(b, c_cross, policy, cfg).verdict == Verdict.INCONCLUSIVE

    # High CV (unreliable) -> still inconclusive (never weakens CV <= 5%)
    b_noisy = summarize([1.0, 1.2, 0.8, 1.15, 0.85], cfg)
    c_noisy = summarize([0.5, 0.6, 0.4, 0.575, 0.425], cfg)
    assert compare_performance_paired(b_noisy, c_noisy, policy, cfg).verdict == Verdict.INCONCLUSIVE

    # Mismatched sample lengths -> inconclusive
    cfg_short = PerformanceConfig(min_samples=4, max_samples=5, max_cv=0.05)
    b4 = summarize([1.0] * 4, cfg_short)
    c5 = summarize([0.8] * 5, cfg_short)
    res_mismatch = compare_performance_paired(b4, c5, policy, cfg_short)
    assert res_mismatch.verdict == Verdict.INCONCLUSIVE
    assert "counts" in res_mismatch.reasons[0]


async def test_engine_interleaved_alternates_order_stops_early_and_cancels_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec(tmp_path, warmups=1, min_samples=5, max_samples=8)
    engine = VerificationEngine()
    monkeypatch.setattr("perfpilot.benchmarking.engine.valid_conditions", lambda _s, _c: True)
    monkeypatch.setattr("perfpilot.benchmarking.engine.timing_error", lambda r, _s, _c: r.error)

    async def _fake_identity(s: BenchmarkSpec):
        return s, {"k": "v"}

    base_obj = BaselineResult(
        baseline_id="a" * 32,
        benchmark_id=spec.benchmark_id,
        fingerprint="f" * 64,
        created_at=datetime.now(UTC),
        valid=True,
        reasons=[],
        correctness=CorrectnessResult(passed=4, complete=True),
        performance=summarize([1.0] * 5, spec.performance),
        identity={"k": "v"},
        conditions=CONDITIONS,
        cache_hit=True,
    )

    async def _fake_baseline(_s, _id, _force):
        return base_obj

    async def _fake_correctness(_s, _patch):
        return CorrectnessResult(passed=4, complete=True)

    calls: list[tuple[str | None, float]] = []
    pair_idx = {"n": 0}
    seen_in_pair = {"n": 0}

    async def _fake_run(_s, _mode, selection=0, patch=None):
        drift = 1.0 + 0.02 * max(0, pair_idx["n"] - 1)
        sec = drift if patch is None else drift / 1.12
        calls.append((patch, sec))
        seen_in_pair["n"] += 1
        if seen_in_pair["n"] == 2:
            seen_in_pair["n"] = 0
            pair_idx["n"] += 1
        return _ok_run(sec)

    monkeypatch.setattr(engine, "_identity", _fake_identity)
    monkeypatch.setattr(engine, "_baseline", _fake_baseline)
    monkeypatch.setattr(engine, "_correctness", _fake_correctness)
    monkeypatch.setattr(engine, "_run", _fake_run)

    result = await engine.verify_candidate(spec, "diff-text", interleaved=True)
    # 1 warmup pair + 5 measured pairs (early stop at min_samples=5) = 12 runs
    assert len(calls) == 12
    # Order alternates every pair: (None, patch), (patch, None), ...
    pairs = [(calls[i][0], calls[i + 1][0]) for i in range(0, len(calls), 2)]
    assert pairs == [
        (None, "diff-text"),
        ("diff-text", None),
        (None, "diff-text"),
        ("diff-text", None),
        (None, "diff-text"),
        ("diff-text", None),
    ]
    assert result.baseline.cache_hit is False
    assert result.comparison.verdict == Verdict.ACCEPTED
    assert result.comparison.speedup is not None
    assert abs(result.comparison.speedup - 1.12) < 1e-9


async def test_engine_interleaved_propagates_mid_run_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec(tmp_path, warmups=0, min_samples=5, max_samples=5)
    engine = VerificationEngine()
    monkeypatch.setattr("perfpilot.benchmarking.engine.valid_conditions", lambda _s, _c: True)
    monkeypatch.setattr("perfpilot.benchmarking.engine.timing_error", lambda r, _s, _c: r.error)

    async def _fake_identity(s: BenchmarkSpec):
        return s, {"k": "v"}

    async def _fake_baseline(_s, _id, _force):
        return BaselineResult(
            baseline_id="a" * 32,
            benchmark_id=spec.benchmark_id,
            fingerprint="f" * 64,
            created_at=datetime.now(UTC),
            valid=True,
            reasons=[],
            correctness=CorrectnessResult(passed=4, complete=True),
            performance=summarize([1.0] * 5, spec.performance),
            identity={"k": "v"},
            conditions=CONDITIONS,
        )

    async def _fake_correctness(_s, _patch):
        return CorrectnessResult(passed=4, complete=True)

    count = {"n": 0}

    async def _failing_run(_s, _mode, selection=0, patch=None):
        count["n"] += 1
        if count["n"] == 3:
            return _ok_run(1.0, error="container crashed")
        return _ok_run(1.0)

    monkeypatch.setattr(engine, "_identity", _fake_identity)
    monkeypatch.setattr(engine, "_baseline", _fake_baseline)
    monkeypatch.setattr(engine, "_correctness", _fake_correctness)
    monkeypatch.setattr(engine, "_run", _failing_run)

    result = await engine.verify_candidate(spec, "diff-text", interleaved=True)
    assert result.comparison.verdict == Verdict.EXECUTION_ERROR


def test_verification_section_interleaved_ab_default_and_spec_preservation(tmp_path: Path) -> None:
    def _write(name: str, extra: str = "") -> Path:
        d = tmp_path / name
        d.mkdir()
        (d / "workload.py").write_text("def workload():\n    return 1\n")
        (d / "perfpilot.toml").write_text(
            f"""schema_version = 1

[task]
id = "demo-ab"
repository = "example/demo"
revision = "{"b" * 40}"

[image]
reference = "perfpilot-custom/demo:1"
id = "sha256:{"a" * 64}"
repository_dir = "/workspace/repo"

[workload]
file = "workload.py"

[correctness]
selections = [["test"]]

[paths]
writable = ["pkg"]
{extra}"""
        )
        return d / "perfpilot.toml"

    t_off = load_custom(_write("off"), artifact_root=tmp_path / "art")
    t_on = load_custom(
        _write("on", "\n[verification]\ninterleaved_ab = true\n"),
        artifact_root=tmp_path / "art",
    )
    assert t_off.config.verification.interleaved_ab is False
    assert t_on.config.verification.interleaved_ab is True
    assert t_on.spec.model_dump(exclude={"provenance"}) == t_off.spec.model_dump(
        exclude={"provenance"}
    )
