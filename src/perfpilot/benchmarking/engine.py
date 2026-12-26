"""Operator-owned orchestration. Each measurement owns a fresh Docker environment."""

from __future__ import annotations

import asyncio
import hashlib
import json
import platform
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from perfpilot.benchmarking import runner
from perfpilot.benchmarking.comparison import (
    baseline_errors,
    compare_correctness,
    compare_performance,
    compare_performance_paired,
    correctness,
    summarize,
)
from perfpilot.benchmarking.storage import MeasurementLease, read_cache, write_cache
from perfpilot.execution.artifacts import ArtifactManager
from perfpilot.execution.docker import DockerExecutionEnvironment
from perfpilot.schemas.benchmarking import (
    PROTOCOL,
    PUBLIC_ENV,
    BaselineResult,
    BenchmarkSpec,
    Comparison,
    CorrectnessResult,
    PerformanceResult,
    RunEvidence,
    Verdict,
    VerificationResult,
)
from perfpilot.schemas.execution import CommandSpec, PullPolicy


async def _measurement_event(env: DockerExecutionEnvironment, name: str, **details: Any) -> None:
    """Additive per-container journal entry; a journal failure never alters a measurement."""
    try:
        await env.artifacts.event(name, **details)
    except Exception:
        pass


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def load_report(raw: str) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate report key")
            result[key] = value
        return result

    def invalid(value: str) -> Any:
        raise ValueError("Non-finite report number: " + value)

    report = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    if not isinstance(report, dict):
        raise ValueError("Report must be an object")
    return report


def valid_conditions(spec: BenchmarkSpec, condition: Any) -> bool:
    if not isinstance(condition, dict):
        return False
    expected = {k: spec.environment.environment.get(k, value) for k, value in PUBLIC_ENV.items()}
    return (
        condition.get("environment") == expected
        and condition.get("flags")
        == {"ignore_environment": 0, "isolated": 0, "no_user_site": 1, "dont_write_bytecode": 1}
        and condition.get("executable") == spec.environment.python_executable
        and isinstance(condition.get("hash_probe"), int)
        and isinstance(condition.get("python"), str)
    )


def timing_error(run: RunEvidence, spec: BenchmarkSpec, conditions: Any) -> str | None:
    report = run.report or {}
    config = spec.performance
    seconds = report.get("seconds")
    if (
        run.error
        or not run.execution
        or run.execution.exit_code != 0
        or run.execution.timed_out
        or not run.overhead.cleanup_confirmed
        or report.get("error")
        or report.get("protocol") != PROTOCOL
        or report.get("mode") != "performance"
        or report.get("complete") is not True
        or not valid_conditions(spec, report.get("conditions"))
        or report.get("conditions") != conditions
        or report.get("method") != config.method
        or report.get("iterations") != config.iterations
        or (
            spec.workload_setup_callable is not None
            and (
                report.get("setup_callable") != spec.workload_setup_callable
                or report.get("setup_each_iteration") != config.setup_each_iteration
                or report.get("completed_invocations") != config.iterations
                or not isinstance(report.get("setup_seconds"), (int, float))
                or report["setup_seconds"] < 0
                or not isinstance(report.get("aggregate_seconds"), (int, float))
                or abs(report["aggregate_seconds"] / config.iterations - seconds) > 1e-8
            )
        )
        or report.get("gc_enabled") != (config.gc_enabled if config.method == "callable" else None)
        or isinstance(seconds, bool)
        or not isinstance(seconds, (int, float))
        or not summarize([seconds], config).mean
    ):
        return run.error or "Invalid or inconsistent timing evidence"
    return None


class VerificationEngine:
    """Trusted operator API; do not register on an agent tool surface."""

    def __init__(self) -> None:
        self._identity_seconds = 0.0

    def _environment(self, spec: BenchmarkSpec) -> DockerExecutionEnvironment:
        config = spec.environment.model_copy(deep=True)
        config.environment = {**PUBLIC_ENV, **config.environment}
        config.public_environment_keys |= set(PUBLIC_ENV)
        settings = {
            "environment": {k: config.environment[k] for k in PUBLIC_ENV},
            "tests": spec.test_commands,
            "performance": spec.performance.model_dump(),
            "callable": spec.workload_callable,
            "setup_callable": spec.workload_setup_callable,
            "command": spec.workload_command,
        }
        bundle = {
            "runner.py": Path(runner.__file__).read_text(),
            "settings.json": json.dumps(settings),
            "workload.py": spec.workload_source,
        }
        return DockerExecutionEnvironment(
            config, verification_bundle=bundle, report_limit=spec.report_limit
        )

    async def _identity(self, spec: BenchmarkSpec) -> tuple[BenchmarkSpec, dict[str, Any]]:
        started = time.monotonic()
        env = self._environment(spec)
        # Resolve mutable image tags once under the lease; no workload container is needed.
        prepared = await env._call(env._prepare)
        info = await env._call(lambda client: client.info())
        pinned = spec.model_copy(deep=True)
        assert env.original_image_id is not None
        pinned.environment.image = env.original_image_id
        pinned.environment.pull_policy = PullPolicy.NEVER
        pinned.environment.repository_dir = env.config.repository_dir
        config = pinned.model_dump(mode="json", exclude={"cache_dir", "cache_ttl_seconds"})
        config["environment"].pop("artifact_dir")
        config["environment"]["public_environment_keys"] = sorted(
            pinned.environment.public_environment_keys
        )
        config["policy"]["allowed_baseline_failures"] = sorted(
            pinned.policy.allowed_baseline_failures
        )
        if pinned.policy.allowed_baseline_xpasses:
            config["policy"]["allowed_baseline_xpasses"] = sorted(
                pinned.policy.allowed_baseline_xpasses
            )
        else:
            config["policy"].pop("allowed_baseline_xpasses", None)
        identity: dict[str, Any] = {
            "protocol": PROTOCOL,
            "spec": config,
            "original_image": env.original_image_id,
            "prepared_image": prepared,
            "bundle": digest(env._bundle),
            "host": {
                "kernel": platform.release(),
                "machine": platform.machine(),
                "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                "cpu": digest(Path("/proc/cpuinfo").read_text().split("cpu MHz")[0]),
                "daemon": info.get("ID"),
                "docker": info.get("ServerVersion"),
                "cpus": info.get("NCPU"),
                "memory": info.get("MemTotal"),
            },
        }
        # Secret values are neither stored nor fingerprinted; their presence disables caching.
        private = (
            set(pinned.environment.environment)
            - set(PUBLIC_ENV)
            - pinned.environment.public_environment_keys
        )
        if private:
            identity["spec"]["environment"]["environment"] = {
                k: v for k, v in pinned.environment.environment.items() if k not in private
            }
            identity["cache_disabled"] = "Unclassified environment settings"
        self._identity_seconds = time.monotonic() - started
        return pinned, identity

    async def _run(
        self, spec: BenchmarkSpec, mode: str, selection: int = 0, patch: str | None = None
    ) -> RunEvidence:
        env = self._environment(spec)
        evidence = RunEvidence()
        start = time.monotonic()
        stage = start
        stage_name = "preparation_seconds"
        await _measurement_event(
            env, "measurement_started", mode=mode, selection=selection, patched=patch is not None
        )
        try:
            await env.start()
            evidence.overhead.preparation_seconds = time.monotonic() - stage
            evidence.overhead.container_id = env.container_id
            if patch is not None:
                stage_name = "patch_seconds"
                stage = time.monotonic()
                applied = await env.apply_patch(patch)
                evidence.overhead.patch_seconds = time.monotonic() - stage
                if not applied.applied:
                    evidence.patch_rejected = True
                    evidence.error = applied.error or "Patch rejected"
                    return evidence
            stage_name = "command_seconds"
            stage = time.monotonic()
            execution, raw, retrieval = await env.execute_with_report(
                CommandSpec(
                    args=[
                        env.config.python_executable,
                        "-B",
                        "-s",
                        "/opt/perfpilot-verification/runner.py",
                        mode,
                        "{report_path}",
                        str(selection),
                    ],
                    timeout=(
                        spec.correctness_timeout
                        if mode == "correctness"
                        else spec.performance.timeout
                    ),
                )
            )
            evidence.execution = execution
            evidence.overhead.command_seconds = time.monotonic() - stage - retrieval
            evidence.overhead.retrieval_seconds = retrieval
            if raw:
                evidence.report = load_report(raw)
            else:
                evidence.error = "No report retrieved"
            if execution.timed_out:
                evidence.error = "Execution timed out"
            elif execution.exit_code != 0:
                evidence.error = "Trusted runner execution failed"
        except asyncio.CancelledError:
            evidence.error = "Execution cancelled"
            raise
        except Exception as error:
            evidence.error = f"{type(error).__name__}: {error}"
        finally:
            if not getattr(evidence.overhead, stage_name):
                setattr(evidence.overhead, stage_name, time.monotonic() - stage)
            stage = time.monotonic()
            try:
                await env.stop()
                evidence.overhead.cleanup_confirmed = env.container_id is None
            finally:
                evidence.overhead.cleanup_seconds = time.monotonic() - stage
                evidence.overhead.total_seconds = time.monotonic() - start

                async def record() -> None:
                    await env.artifacts.write_json(
                        uuid.uuid4().hex, evidence.model_dump(mode="json")
                    )
                    seconds = (
                        (evidence.report or {}).get("seconds") if mode == "performance" else None
                    )
                    await _measurement_event(
                        env,
                        "measurement_completed",
                        mode=mode,
                        selection=selection,
                        patched=patch is not None,
                        ok=evidence.error is None and not evidence.patch_rejected,
                        patch_rejected=evidence.patch_rejected,
                        workload_seconds=seconds if isinstance(seconds, (int, float)) else None,
                        total_seconds=round(evidence.overhead.total_seconds, 3),
                        cleanup_confirmed=evidence.overhead.cleanup_confirmed,
                    )

                await DockerExecutionEnvironment._finish(asyncio.create_task(record()))
        return evidence

    async def _correctness(self, spec: BenchmarkSpec, patch: str | None) -> CorrectnessResult:
        runs = []
        expected_conditions = None
        for selection in range(len(spec.test_commands)):
            run = await self._run(spec, "correctness", selection, patch)
            condition = (run.report or {}).get("conditions")
            if (
                not valid_conditions(spec, condition)
                or expected_conditions is not None
                and condition != expected_conditions
            ):
                run.error = run.error or "Missing or inconsistent interpreter conditions"
            expected_conditions = condition
            runs.append(run)
            if run.patch_rejected or run.error:
                break
        return correctness(runs, spec.historical_pass_to_pass)

    async def _performance(
        self, spec: BenchmarkSpec, patch: str | None, conditions: dict[str, Any] | None
    ) -> PerformanceResult:
        runs: list[RunEvidence] = []
        samples: list[float] = []
        warmups: list[float] = []
        config = spec.performance
        start = time.monotonic()
        reason = None
        for index in range(config.warmups + config.max_samples):
            remaining = config.budget - (time.monotonic() - start)
            if remaining <= 0:
                reason = "Overall performance budget exhausted"
                break
            try:
                async with asyncio.timeout(remaining):
                    run = await self._run(spec, "performance", patch=patch)
            except TimeoutError:
                reason = "Overall performance budget exhausted; workload cancelled and cleaned"
                break
            runs.append(run)
            report = run.report or {}
            seconds = report.get("seconds")
            reason = timing_error(run, spec, conditions)
            if reason:
                break
            assert isinstance(seconds, (int, float))
            run.overhead.workload_seconds = seconds
            (warmups if index < config.warmups else samples).append(seconds)
            summary = summarize(samples, config)
            if summary.reliable:
                break
        result = summarize(samples, config)
        result.warmup_samples, result.runs = warmups, runs
        if reason:
            result.valid = result.reliable = False
            result.reasons.append(reason)
        return result

    async def _performance_interleaved(
        self, spec: BenchmarkSpec, patch: str, conditions: dict[str, Any] | None
    ) -> tuple[PerformanceResult, PerformanceResult]:
        """Measure alternating baseline/candidate pairs to cancel host drift and order bias."""
        config = spec.performance
        base_runs: list[RunEvidence] = []
        cand_runs: list[RunEvidence] = []
        base_samples: list[float] = []
        cand_samples: list[float] = []
        base_warmups: list[float] = []
        cand_warmups: list[float] = []
        start = time.monotonic()
        total_budget = 2 * config.budget
        reason: str | None = None
        for index in range(config.warmups + config.max_samples):
            order: tuple[tuple[str, str | None], tuple[str, str | None]] = (
                (("base", None), ("cand", patch))
                if index % 2 == 0
                else (("cand", patch), ("base", None))
            )
            for label, target_patch in order:
                remaining = total_budget - (time.monotonic() - start)
                if remaining <= 0:
                    reason = "Overall performance budget exhausted"
                    break
                try:
                    async with asyncio.timeout(remaining):
                        run = await self._run(spec, "performance", patch=target_patch)
                except TimeoutError:
                    reason = "Overall performance budget exhausted; workload cancelled and cleaned"
                    break
                if label == "base":
                    base_runs.append(run)
                else:
                    cand_runs.append(run)
                report = run.report or {}
                seconds = report.get("seconds")
                reason = timing_error(run, spec, conditions)
                if reason:
                    break
                assert isinstance(seconds, (int, float))
                run.overhead.workload_seconds = seconds
                if index < config.warmups:
                    (base_warmups if label == "base" else cand_warmups).append(seconds)
                else:
                    (base_samples if label == "base" else cand_samples).append(seconds)
            if reason:
                break
            if (
                index >= config.warmups
                and summarize(base_samples, config).reliable
                and summarize(cand_samples, config).reliable
            ):
                break
        base_result = summarize(base_samples, config)
        cand_result = summarize(cand_samples, config)
        base_result.warmup_samples, base_result.runs = base_warmups, base_runs
        cand_result.warmup_samples, cand_result.runs = cand_warmups, cand_runs
        if reason:
            base_result.valid = base_result.reliable = False
            cand_result.valid = cand_result.reliable = False
            base_result.reasons.append(reason)
            cand_result.reasons.append(reason)
        return base_result, cand_result

    async def _baseline(
        self, spec: BenchmarkSpec, identity: dict[str, Any], force: bool
    ) -> BaselineResult:
        key = digest(identity)
        if not force and not identity.get("cache_disabled"):
            cached = read_cache(spec.cache_dir, key)
            try:
                if cached:
                    result = BaselineResult.model_validate(cached)
                    age = (datetime.now(UTC) - result.created_at).total_seconds()
                    perf = result.performance
                    if (
                        result.valid
                        and result.fingerprint == key
                        and result.identity == identity
                        and 0 <= age <= spec.cache_ttl_seconds
                        and not baseline_errors(result.correctness, spec.policy)
                        and correctness(result.correctness.runs, spec.historical_pass_to_pass)
                        == result.correctness
                        and len(result.correctness.runs) == len(spec.test_commands)
                        and all(
                            (r.report or {}).get("conditions") == result.conditions
                            for r in result.correctness.runs
                        )
                        and perf
                        and perf.valid
                        and perf.reliable
                        and summarize(perf.samples, spec.performance).model_dump(
                            exclude={"runs", "warmup_samples"}
                        )
                        == perf.model_dump(exclude={"runs", "warmup_samples"})
                        and valid_conditions(spec, result.conditions)
                        and len(perf.warmup_samples) == spec.performance.warmups
                        and len(perf.runs) == len(perf.warmup_samples) + len(perf.samples)
                        and all(timing_error(r, spec, result.conditions) is None for r in perf.runs)
                        and [(r.report or {}).get("seconds") for r in perf.runs]
                        == perf.warmup_samples + perf.samples
                    ):
                        result.cache_hit = True
                        return result
            except (ValidationError, ValueError, TypeError):
                pass
        correct = await self._correctness(spec, None)
        reasons = baseline_errors(correct, spec.policy)
        condition = (correct.runs[0].report or {}).get("conditions") if correct.runs else None
        perf = None if reasons else await self._performance(spec, None, condition)
        if perf and not perf.reliable:
            reasons.extend(perf.reasons)
        result = BaselineResult(
            baseline_id=uuid.uuid4().hex,
            benchmark_id=spec.benchmark_id,
            fingerprint=key,
            created_at=datetime.now(UTC),
            valid=not reasons,
            reasons=reasons,
            correctness=correct,
            performance=perf,
            identity=identity,
            conditions=condition,
            identity_preparation_seconds=self._identity_seconds,
        )
        artifacts = ArtifactManager(
            spec.environment.artifact_dir,
            result.baseline_id,
            [
                v
                for k, v in spec.environment.environment.items()
                if k not in PUBLIC_ENV and k not in spec.environment.public_environment_keys
            ],
        )
        result.artifact = str(
            artifacts.root / result.baseline_id / result.baseline_id / "result.json"
        )
        await artifacts.write_json(result.baseline_id, result.model_dump(mode="json"))
        if result.valid and not identity.get("cache_disabled"):
            write_cache(spec.cache_dir, key, result.model_dump(mode="json"))
        return result

    async def preparation_status(self, spec: BenchmarkSpec) -> dict[str, Any]:
        """Report whether verification would prepare a new image, without building it."""
        return await self._environment(spec).preparation_status()

    async def establish_baseline(
        self, spec: BenchmarkSpec, *, force: bool = False
    ) -> BaselineResult:
        async with MeasurementLease():
            pinned, identity = await self._identity(spec)
            return await self._baseline(pinned, identity, force)

    async def verify_candidate(
        self,
        spec: BenchmarkSpec,
        patch: str,
        *,
        candidate_id: str | None = None,
        refresh_baseline: bool = False,
        interleaved: bool = False,
    ) -> VerificationResult:
        start = time.monotonic()
        async with MeasurementLease() as lease:
            pinned, identity = await self._identity(spec)
            baseline = await self._baseline(pinned, identity, refresh_baseline)
            correct = None
            performance = None
            comparison: Comparison | None
            if not baseline.valid:
                comparison = Comparison(verdict=Verdict.BASELINE_INVALID, reasons=baseline.reasons)
            else:
                correct = await self._correctness(pinned, patch)
                if any(run.patch_rejected for run in correct.runs):
                    comparison = Comparison(verdict=Verdict.PATCH_REJECTED, reasons=correct.reasons)
                elif any(run.error for run in correct.runs):
                    comparison = Comparison(
                        verdict=Verdict.EXECUTION_ERROR, reasons=correct.reasons
                    )
                else:
                    comparison = compare_correctness(baseline.correctness, correct)
                    if comparison is None and any(
                        (r.report or {}).get("conditions") != baseline.conditions
                        for r in correct.runs
                    ):
                        comparison = Comparison(
                            verdict=Verdict.INCONCLUSIVE,
                            reasons=["Baseline and candidate conditions differ"],
                        )
                    if comparison is None:
                        if interleaved:
                            interleaved_base, performance = await self._performance_interleaved(
                                pinned, patch, baseline.conditions
                            )
                            baseline = baseline.model_copy(
                                update={"performance": interleaved_base, "cache_hit": False}
                            )
                            comparison = compare_performance_paired(
                                interleaved_base, performance, pinned.policy, pinned.performance
                            )
                        else:
                            performance = await self._performance(
                                pinned, patch, baseline.conditions
                            )
                            assert baseline.performance is not None
                            comparison = compare_performance(
                                baseline.performance, performance, pinned.policy, pinned.performance
                            )
            assert comparison is not None
            if (
                performance
                and (
                    any(run.error for run in performance.runs)
                    or (
                        interleaved
                        and baseline.performance is not None
                        and any(run.error for run in baseline.performance.runs)
                    )
                )
            ):
                perf_reasons = [
                    *(baseline.performance.reasons if interleaved and baseline.performance else []),
                    *performance.reasons,
                ]
                comparison = Comparison(verdict=Verdict.EXECUTION_ERROR, reasons=perf_reasons)
            if correct is not None:
                old = {test.node_id: test for test in baseline.correctness.tests}
                for test in correct.tests:
                    previous = old.get(test.node_id)
                    if previous and previous.outcome.value == "fail":
                        if test.outcome.value == "pass":
                            comparison.improvements.append(test.node_id)
                        elif (
                            test.outcome.value == "fail"
                            and test.fingerprint == previous.fingerprint
                        ):
                            comparison.preexisting_failures.append(test.node_id)
                comparison.improvements = sorted(set(comparison.improvements))
                comparison.preexisting_failures = sorted(set(comparison.preexisting_failures))
            result = VerificationResult(
                verification_id=uuid.uuid4().hex,
                candidate_id=candidate_id or uuid.uuid4().hex,
                patch_digest=hashlib.sha256(patch.encode()).hexdigest(),
                baseline=baseline,
                correctness=correct,
                performance=performance,
                comparison=comparison,
                policy=spec.policy,
                explanation="; ".join(comparison.reasons),
                lock_wait_seconds=lease.wait_seconds,
                total_seconds=time.monotonic() - start,
                identity_preparation_seconds=self._identity_seconds,
            )
            artifacts = ArtifactManager(
                spec.environment.artifact_dir,
                result.verification_id,
                [
                    v
                    for k, v in spec.environment.environment.items()
                    if k not in PUBLIC_ENV and k not in spec.environment.public_environment_keys
                ],
            )
            result.artifacts["report"] = str(
                artifacts.root / result.verification_id / result.verification_id / "result.json"
            )
            await artifacts.write_json(result.verification_id, result.model_dump(mode="json"))
            return result


async def establish_baseline(spec: BenchmarkSpec, *, force: bool = False) -> BaselineResult:
    return await VerificationEngine().establish_baseline(spec, force=force)


async def verify_candidate(
    spec: BenchmarkSpec,
    patch: str,
    *,
    candidate_id: str | None = None,
    refresh_baseline: bool = False,
    interleaved: bool = False,
) -> VerificationResult:
    return await VerificationEngine().verify_candidate(
        spec,
        patch,
        candidate_id=candidate_id,
        refresh_baseline=refresh_baseline,
        interleaved=interleaved,
    )
