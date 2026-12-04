import asyncio
import copy
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from perfpilot.benchmarking import runner
from perfpilot.benchmarking.comparison import (
    baseline_errors,
    compare_correctness,
    compare_performance,
    correctness,
    summarize,
)
from perfpilot.benchmarking.engine import VerificationEngine, digest
from perfpilot.benchmarking.storage import MeasurementLease, read_cache, write_cache
from perfpilot.execution.artifacts import ArtifactManager
from perfpilot.execution.docker import DockerExecutionEnvironment
from perfpilot.schemas.benchmarking import (
    PROTOCOL,
    PUBLIC_ENV,
    BenchmarkSpec,
    CorrectnessResult,
    Outcome,
    Overhead,
    PerformanceConfig,
    RunEvidence,
    Verdict,
    VerificationPolicy,
)
from perfpilot.schemas.benchmarking import (
    TestResult as CaseResult,
)
from perfpilot.schemas.execution import EnvironmentConfig, ExecutionResult


def spec(tmp_path):
    return BenchmarkSpec(
        benchmark_id="fixture",
        repository="fixture",
        revision="v1",
        environment=EnvironmentConfig(image="fixture", artifact_dir=tmp_path),
        workload_source="def workload(): pass\n",
        test_commands=[["tests/test_a.py"]],
        cache_dir=tmp_path / "cache",
    )


def run_report(events=None):
    now = datetime.now(UTC)
    report = {
        "protocol": PROTOCOL,
        "conditions": {},
        "mode": "correctness",
        "complete": True,
        "exit_code": 0,
        "collected": ["tests/test_a.py::test_a"],
        "collection_errors": [],
        "deselected": [],
        "events": events
        or [
            {"node_id": "tests/test_a.py::test_a", "phase": p, "outcome": "pass"}
            for p in ("setup", "call", "teardown")
        ],
    }
    return RunEvidence(
        report=report,
        overhead=Overhead(cleanup_confirmed=True),
        execution=ExecutionResult(
            execution_id="a",
            args=["python"],
            exit_code=0,
            stdout="",
            stderr="",
            started_at=now,
            completed_at=now,
            duration_seconds=1,
            status="succeeded",
        ),
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_samples": 11},
        {"warmups": -1},
        {"timeout": 0},
        {"timeout": float("nan")},
        {"budget": float("inf")},
        {"max_cv": -1},
        {"iterations": 0},
    ],
)
def test_invalid_configuration(kwargs):
    with pytest.raises(ValidationError):
        PerformanceConfig(**kwargs)


def test_defaults_and_paths(tmp_path):
    config = PerformanceConfig()
    assert (
        config.warmups,
        config.min_samples,
        config.max_samples,
        config.max_cv,
        config.timeout,
        config.budget,
    ) == (2, 5, 10, 0.05, 120, 900)
    assert VerificationPolicy().minimum_speedup == 1.05
    for selection in [["../x"], ["-k"], ["/tmp/x"], []]:
        with pytest.raises(ValidationError):
            spec(tmp_path).model_copy().test_commands = [selection]


@pytest.mark.parametrize(
    "samples",
    [[], [0] * 5, [-1] * 5, [float("nan")] * 5, [float("inf")] * 5, [True] * 5, [1] * 4, [1] * 11],
)
def test_invalid_timings(samples):
    assert not summarize(samples, PerformanceConfig()).valid


@pytest.mark.parametrize(
    "candidate, verdict",
    [
        ([0.5] * 5, Verdict.ACCEPTED),
        ([2] * 5, Verdict.PERFORMANCE_REGRESSION),
        ([1] * 5, Verdict.NO_SIGNIFICANT_IMPROVEMENT),
        ([0.93, 0.94, 0.95, 0.96, 0.97], Verdict.INCONCLUSIVE),
        ([0.1, 0.2, 0.3, 0.4, 0.5], Verdict.INCONCLUSIVE),
    ],
)
def test_statistical_verdicts(candidate, verdict):
    config = PerformanceConfig()
    baseline = summarize([1] * 5, config)
    result = compare_performance(baseline, summarize(candidate, config), VerificationPolicy())
    assert result.verdict == verdict
    if verdict == Verdict.ACCEPTED:
        assert result.speedup == 2 and result.runtime_reduction_percent == 50
        assert result.observed_speedup_band == (2, 2)


def test_threshold_and_median():
    config = PerformanceConfig()
    result = compare_performance(
        summarize([1.05] * 5, config), summarize([1] * 5, config), VerificationPolicy()
    )
    assert result.verdict == Verdict.ACCEPTED
    result = summarize([1, 1, 1, 1, 1.01], config)
    assert result.median == 1 and result.mean == 1.002 and result.stdev > 0


def test_observed_fixture_outliers_keep_baseline_invalid():
    config = PerformanceConfig()
    samples = [8.19, 10.30, 8.11, 8.25, 8.25, 8.18, 8.06, 10.72, 8.31, 8.18]
    baseline = summarize(samples, config)
    assert baseline.valid
    assert not baseline.reliable
    assert baseline.cv > 0.05
    assert "Coefficient of variation exceeds configured maximum" in baseline.reasons
    result = compare_performance(baseline, summarize([5.5] * 5, config), VerificationPolicy())
    assert result.verdict == Verdict.INCONCLUSIVE


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.report.pop("collection_errors"),
        lambda r: r.report.update(collection_errors=""),
        lambda r: r.report["events"][0].update(node_id=[]),
        lambda r: r.report["events"][0].update(outcome=[]),
        lambda r: r.report["events"][2].update(outcome="skip"),
        lambda r: r.report.update(exit_code=False),
        lambda r: r.report.update(complete=False),
        lambda r: r.report.update(protocol="old"),
        lambda r: r.report.update(events=[]),
        lambda r: r.report["events"].pop(),
        lambda r: r.report["events"].append(r.report["events"][0]),
        lambda r: r.report["collected"].append(r.report["collected"][0]),
        lambda r: r.report.update(collection_errors=["bad collection"]),
        lambda r: r.report.update(deselected=["hidden"]),
        lambda r: r.report.update(exit_code=2),
        lambda r: r.report.update(collected=[]),
        lambda r: setattr(r, "report", None),
        lambda r: setattr(r.overhead, "cleanup_confirmed", False),
        lambda r: setattr(r.execution, "timed_out", True),
        lambda r: r.report["events"][1].update(outcome="unknown"),
    ],
)
def test_incomplete_reports(mutate):
    run = run_report()
    mutate(run)
    result = correctness([run], [])
    assert not result.complete
    assert compare_correctness(correctness([run_report()], []), result).verdict != Verdict.ACCEPTED


def test_full_report_survives_stdout_truncation():
    run = run_report()
    run.execution.output_truncated = True
    result = correctness([run], ["tests/test_a.py::test_a"])
    assert result.complete and result.passed == 1
    assert result.reconciliation["historical_outcomes"] == {"tests/test_a.py::test_a": "pass"}
    assert not correctness([run], ["tests/test_a.py::missing"]).complete


def test_bare_historical_ids_expand_conservatively():
    run = run_report()
    original = "tests/test_a.py::test_a"
    duplicate = "tests/test_b.py::test_a"
    run.report["collected"].append(duplicate)
    run.report["events"].extend(
        {**event, "node_id": duplicate}
        for event in list(run.report["events"])
        if event["node_id"] == original
    )
    result = correctness([run], ["test_a"])
    assert result.complete
    assert result.reconciliation["historical_expansion"]["test_a"] == [
        original,
        duplicate,
    ]
    assert result.reconciliation["ambiguous_historical"] == ["test_a"]
    assert result.reconciliation["additional_collected"] == []
    assert not correctness([run], ["unknown_test"]).complete


def correct(outcome, fingerprint=None, node="test"):
    return CorrectnessResult(
        complete=True,
        tests=[CaseResult(node_id=node, outcome=outcome, fingerprint=fingerprint)],
        collected=[node],
    )


@pytest.mark.parametrize(
    "outcome", [Outcome.FAIL, Outcome.ERROR, Outcome.SKIP, Outcome.XFAIL, Outcome.XPASS]
)
def test_passing_test_regression(outcome):
    assert (
        compare_correctness(correct(Outcome.PASS), correct(outcome)).verdict
        == Verdict.CORRECTNESS_REGRESSION
    )


def test_missing_extra_and_preexisting():
    assert (
        compare_correctness(correct(Outcome.PASS), correct(Outcome.PASS, node="other")).verdict
        == Verdict.CORRECTNESS_REGRESSION
    )
    failing = correct(Outcome.FAIL, "a" * 64)
    policy = VerificationPolicy(allowed_baseline_failures={"test"})
    assert baseline_errors(failing, VerificationPolicy())
    assert not baseline_errors(failing, policy)
    assert compare_correctness(failing, failing) is None
    assert (
        compare_correctness(failing, correct(Outcome.FAIL, "b" * 64)).verdict
        == Verdict.CORRECTNESS_REGRESSION
    )
    assert compare_correctness(failing, correct(Outcome.PASS)) is None
    assert baseline_errors(correct(Outcome.ERROR), policy)
    assert baseline_errors(correct(Outcome.XPASS), policy)


@pytest.mark.parametrize(
    "source, expected",
    [
        ("def test_pass(): assert True", ("pass",)),
        ('def test_fail(): assert False, "fingerprint"', ("fail",)),
        ('def test_error(): raise RuntimeError("bad")', ("error",)),
        (
            "import pytest\n@pytest.mark.xfail(strict=True)\ndef test_xpass(): assert True",
            ("xpass",),
        ),
        (
            "import pytest\n@pytest.mark.xfail(strict=False)\ndef test_xpass(): assert True",
            ("xpass",),
        ),
        ("import pytest\n@pytest.mark.xfail\ndef test_xfail(): assert False", ("xfail",)),
        ("import pytest\n@pytest.mark.skip\ndef test_skip(): assert True", ("skip",)),
        ('raise RuntimeError("collection")', ()),
        (
            'import pytest\n@pytest.fixture\ndef bad(): raise RuntimeError("setup")\n'
            "def test_error(bad): pass",
            ("error",),
        ),
    ],
)
def test_real_pytest_reporter_without_docker(tmp_path, source, expected):
    (tmp_path / "runner.py").write_text(Path(runner.__file__).read_text())
    (tmp_path / "settings.json").write_text(
        json.dumps({"environment": PUBLIC_ENV, "tests": [["test_case.py"]]})
    )
    (tmp_path / "test_case.py").write_text(source + "\n")
    completed = subprocess.run(
        [
            sys.executable,
            "-B",
            "-s",
            str(tmp_path / "runner.py"),
            "correctness",
            str(tmp_path / "report.json"),
            "0",
        ],
        cwd=tmp_path,
        env={**os.environ, **PUBLIC_ENV},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert completed.returncode == 0, completed.stderr
    run = run_report()
    run.report = json.loads((tmp_path / "report.json").read_text())
    result = correctness([run], [])
    assert tuple(t.outcome.value for t in result.tests) == expected
    assert result.complete == bool(expected)
    if expected == ("fail",):
        assert len(result.tests[0].fingerprint) == 64
    assert run.report["conditions"]["flags"]["ignore_environment"] == 0


async def test_structured_redaction(tmp_path):
    manager = ArtifactManager(tmp_path, "a" * 32, ["1", "secret"])
    path = await manager.write_json(
        "b" * 32, {"number": 120, "text": "secret1", "nested": [1, "secret"]}
    )
    assert json.loads(Path(path).read_text()) == {
        "number": 120,
        "text": "[REDACTED][REDACTED]",
        "nested": [1, "[REDACTED]"],
    }


def test_cache_storage_and_identity(tmp_path):
    key = digest({"version": 1})
    write_cache(tmp_path, key, {"value": 1})
    assert read_cache(tmp_path, key) == {"value": 1}
    write_cache(tmp_path, key, {"value": 2})
    assert read_cache(tmp_path, key) == {"value": 2}
    assert digest({"version": 2}) != key
    (tmp_path / (key + ".json")).write_text("{")
    assert read_cache(tmp_path, key) is None
    (tmp_path / (key + ".json")).unlink()
    (tmp_path / (key + ".json")).symlink_to("/etc/passwd")
    assert read_cache(tmp_path, key) is None
    linked = tmp_path / "linked"
    linked.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        write_cache(linked, key, {})


async def test_lease_serializes_and_cancellation_releases():
    entered = asyncio.Event()

    async def waiter():
        async with MeasurementLease():
            entered.set()

    async with MeasurementLease():
        task = asyncio.create_task(waiter())
        await asyncio.sleep(0.1)
        assert not entered.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await asyncio.wait_for(waiter(), 2)
    assert entered.is_set()


def test_bundle_and_private_environment(tmp_path):
    with pytest.raises(ValueError):
        DockerExecutionEnvironment(
            spec(tmp_path).environment, verification_bundle={"../bad.py": "bad"}
        )
    s = spec(tmp_path)
    s.environment.environment = {"TOKEN": "secret"}
    env = VerificationEngine()._environment(s)
    assert env.artifacts.secrets == ["secret"]
    assert "1" not in env.artifacts.secrets
    assert not copy.deepcopy(s).environment.public_environment_keys


def condition_for(s):
    return {
        "environment": PUBLIC_ENV,
        "flags": {
            "ignore_environment": 0,
            "isolated": 0,
            "no_user_site": 1,
            "dont_write_bytecode": 1,
        },
        "executable": s.environment.python_executable,
        "hash_probe": 123,
        "python": "test-python",
    }


def performance_run(s, seconds=1.0):
    run = run_report()
    run.report = {
        "protocol": PROTOCOL,
        "mode": "performance",
        "complete": True,
        "conditions": condition_for(s),
        "seconds": seconds,
        "method": s.performance.method,
        "iterations": s.performance.iterations,
        "gc_enabled": s.performance.gc_enabled if s.performance.method == "callable" else None,
    }
    return run


@pytest.mark.parametrize(
    "raw", ["[]", '{"a":1,"a":2}', '{"seconds":NaN}', '{"seconds":Infinity}', "{"]
)
def test_malformed_json_evidence(raw):
    from perfpilot.benchmarking.engine import load_report

    with pytest.raises(ValueError):
        load_report(raw)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.report.update(seconds=0),
        lambda r: r.report.update(seconds=float("nan")),
        lambda r: r.report.update(seconds=True),
        lambda r: r.report.update(complete=False),
        lambda r: r.report.update(iterations=2),
        lambda r: r.report.update(gc_enabled=True),
        lambda r: r.report["conditions"]["flags"].update(ignore_environment=1),
        lambda r: r.report["conditions"]["environment"].update(PYTHONHASHSEED="42"),
        lambda r: setattr(r.execution, "timed_out", True),
        lambda r: setattr(r.overhead, "cleanup_confirmed", False),
    ],
)
async def test_performance_rejects_invalid_evidence(tmp_path, monkeypatch, mutate):
    s = spec(tmp_path)
    run = performance_run(s)
    run.report = copy.deepcopy(run.report)
    mutate(run)
    engine = VerificationEngine()

    async def fake_run(*args, **kwargs):
        return run

    monkeypatch.setattr(engine, "_run", fake_run)
    result = await engine._performance(s, None, condition_for(s))
    assert not result.valid and not result.reliable


async def test_overall_budget_waits_for_cleanup(tmp_path, monkeypatch):
    s = spec(tmp_path)
    s.performance.budget = 0.05
    engine = VerificationEngine()
    cleaned = False

    async def fake_run(*args, **kwargs):
        nonlocal cleaned
        try:
            await asyncio.sleep(2)
        finally:
            await asyncio.sleep(0.02)
            cleaned = True

    monkeypatch.setattr(engine, "_run", fake_run)
    result = await engine._performance(s, None, condition_for(s))
    assert cleaned and not result.valid
    assert "budget" in result.reasons[-1]


async def test_cache_revalidation_expiry_and_force(tmp_path, monkeypatch):
    from datetime import timedelta

    s = spec(tmp_path)
    s.performance = PerformanceConfig(warmups=0, min_samples=2, max_samples=2)
    run = run_report()
    run.report["conditions"] = condition_for(s)
    correct_result = correctness([run], [])
    performance = summarize([1.0, 1.0], s.performance)
    performance.runs = [performance_run(s), performance_run(s)]
    engine = VerificationEngine()
    calls = []

    async def fake_correctness(*args):
        calls.append("correctness")
        return correct_result

    async def fake_performance(*args):
        return performance

    monkeypatch.setattr(engine, "_correctness", fake_correctness)
    monkeypatch.setattr(engine, "_performance", fake_performance)
    identity = {"version": 1}
    first = await engine._baseline(s, identity, False)
    assert first.valid and not first.cache_hit
    second = await engine._baseline(s, identity, False)
    assert second.cache_hit and calls == ["correctness"]
    await engine._baseline(s, identity, True)
    assert len(calls) == 2
    cached = read_cache(s.cache_dir, digest(identity))
    cached["created_at"] = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    write_cache(s.cache_dir, digest(identity), cached)
    assert not (await engine._baseline(s, identity, False)).cache_hit
    cached = read_cache(s.cache_dir, digest(identity))
    cached["correctness"]["runs"][0]["report"]["events"].pop()
    write_cache(s.cache_dir, digest(identity), cached)
    assert not (await engine._baseline(s, identity, False)).cache_hit
    cached = read_cache(s.cache_dir, digest(identity))
    cached["performance"]["samples"] = [0.5, 0.5]
    write_cache(s.cache_dir, digest(identity), cached)
    assert not (await engine._baseline(s, identity, False)).cache_hit
    assert not (await engine._baseline(s, {"version": 2}, False)).cache_hit
    disabled = {**identity, "cache_disabled": "secret env"}
    assert not (await engine._baseline(s, disabled, False)).cache_hit
    assert not (await engine._baseline(s, disabled, False)).cache_hit


async def test_identity_invalidation_and_secret_exclusion(tmp_path, monkeypatch):
    async def fake_call(env, operation):
        if operation.__name__ == "_prepare":
            env.original_image_id = "sha256:original"
            return "sha256:prepared"
        return {"ID": "daemon", "ServerVersion": "v1", "NCPU": 4, "MemTotal": 100000}

    monkeypatch.setattr(DockerExecutionEnvironment, "_call", fake_call)
    engine = VerificationEngine()
    original = spec(tmp_path)
    _, identity = await engine._identity(original)
    for field, value in [("revision", "v2"), ("workload_source", "def workload(): return 1\n")]:
        changed = original.model_copy(deep=True)
        setattr(changed, field, value)
        assert digest((await engine._identity(changed))[1]) != digest(identity)
    changed = original.model_copy(deep=True)
    changed.environment.cpus = 1
    assert digest((await engine._identity(changed))[1]) != digest(identity)
    changed.environment.environment = {"TOKEN": "sensitive-token"}
    _, private = await engine._identity(changed)
    assert private["cache_disabled"] and "sensitive-token" not in json.dumps(private)


def test_forged_summary_cannot_bypass_sample_validation():
    baseline = summarize([1] * 5, PerformanceConfig())
    candidate = baseline.model_copy(deep=True)
    candidate.samples = [0.1]
    assert (
        compare_performance(baseline, candidate, VerificationPolicy()).verdict
        == Verdict.INCONCLUSIVE
    )
    candidate.samples = []
    assert (
        compare_performance(baseline, candidate, VerificationPolicy()).verdict
        == Verdict.INCONCLUSIVE
    )


async def test_cross_process_measurement_lock():
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import asyncio,sys\n"
            "from perfpilot.benchmarking.storage import MeasurementLease\n"
            "async def main():\n"
            " async with MeasurementLease():\n"
            '  print("held",flush=True)\n'
            "  await asyncio.to_thread(sys.stdin.readline)\n"
            "asyncio.run(main())\n",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert await asyncio.to_thread(child.stdout.readline) == "held\n"
        entered = asyncio.Event()

        async def acquire():
            async with MeasurementLease():
                entered.set()

        task = asyncio.create_task(acquire())
        await asyncio.sleep(0.1)
        assert not entered.is_set()
        child.stdin.write("release\n")
        child.stdin.flush()
        await asyncio.wait_for(task, 5)
        assert entered.is_set()
    finally:
        child.kill() if child.poll() is None else None
        await asyncio.to_thread(child.wait)
        child.stdin.close()
        child.stdout.close()


@pytest.mark.parametrize(
    "command",
    [
        [],
        ["python", "task.py"],
        ["/usr/local/bin/python", "-I", "-s", "task.py"],
        ["/usr/local/bin/python", "-B", "-s", "-E", "task.py"],
        ["/usr/local/bin/python", "-B", "-s", "-c"],
    ],
)
def test_process_interpreter_flags_are_enforced(tmp_path, command):
    data = spec(tmp_path).model_dump()
    data["performance"] = PerformanceConfig(method="process")
    data["workload_command"] = command
    with pytest.raises(ValidationError):
        BenchmarkSpec.model_validate(data)
