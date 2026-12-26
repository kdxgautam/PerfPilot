"""Operator-owned verification policy and host-owned evidence."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from perfpilot.schemas.execution import EnvironmentConfig, ExecutionResult, Model

PROTOCOL = "m2-v1"
PUBLIC_ENV = {
    "PYTHONHASHSEED": "0",
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
    "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONPATH": "",
}


class Outcome(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"
    SKIP = "skip"
    XFAIL = "xfail"
    XPASS = "xpass"


class Verdict(StrEnum):
    ACCEPTED = "accepted"
    PATCH_REJECTED = "patch_rejected"
    BASELINE_INVALID = "baseline_invalid"
    CORRECTNESS_REGRESSION = "correctness_regression"
    PERFORMANCE_REGRESSION = "performance_regression"
    NO_SIGNIFICANT_IMPROVEMENT = "no_significant_improvement"
    INCONCLUSIVE = "inconclusive"
    EXECUTION_ERROR = "execution_error"


class PerformanceConfig(Model):
    warmups: int = Field(default=2, ge=0, le=100)
    min_samples: int = Field(default=5, ge=2, le=1000)
    max_samples: int = Field(default=10, ge=2, le=1000)
    timeout: float = Field(default=120, gt=0, allow_inf_nan=False)
    budget: float = Field(default=900, gt=0, allow_inf_nan=False)
    max_cv: float = Field(default=0.05, ge=0, allow_inf_nan=False)
    method: Literal["callable", "process"] = "callable"
    iterations: int = Field(default=1, ge=1, le=10**8)
    setup_each_iteration: bool = False
    gc_enabled: bool = False

    @model_validator(mode="after")
    def ordered(self) -> PerformanceConfig:
        if self.max_samples < self.min_samples:
            raise ValueError("max_samples must be at least min_samples")
        return self


class VerificationPolicy(Model):
    minimum_speedup: float = Field(default=1.05, gt=1, allow_inf_nan=False)
    allowed_baseline_failures: set[str] = Field(default_factory=set)
    allowed_baseline_xpasses: set[str] = Field(default_factory=set)


class BenchmarkSpec(Model):
    benchmark_id: str = Field(min_length=1)
    repository: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    environment: EnvironmentConfig
    workload_source: str = Field(min_length=1, max_length=1024**2)
    workload_callable: str = "workload"
    workload_setup_callable: str | None = None
    workload_command: list[str] = Field(default_factory=list)
    test_commands: list[list[str]] = Field(min_length=1)
    historical_pass_to_pass: list[str] = Field(default_factory=list)
    performance: PerformanceConfig = Field(default_factory=PerformanceConfig)
    policy: VerificationPolicy = Field(default_factory=VerificationPolicy)
    correctness_timeout: float = Field(default=300, gt=0, allow_inf_nan=False)
    report_limit: int = Field(default=8 * 1024**2, ge=1024, le=64 * 1024**2)
    cache_dir: Path = Path("artifacts/baselines")
    cache_ttl_seconds: float = Field(default=86400, gt=0, allow_inf_nan=False)
    provenance: dict[str, str] = Field(default_factory=dict)

    @field_validator("test_commands")
    @classmethod
    def test_selection(cls, commands: list[list[str]]) -> list[list[str]]:
        # M2 accepts explicit pytest paths/nodeids, not flags that change collection/reporting.
        for command in commands:
            if not command:
                raise ValueError("Empty test selection")
            for node in command:
                path = node.split("::", 1)[0]
                if (
                    not path
                    or path.startswith(("/", "-"))
                    or ".." in Path(path).parts
                    or "\x00" in node
                    or "\\" in node
                ):
                    raise ValueError("Tests must be repository-relative pytest selections")
        return commands

    @model_validator(mode="after")
    def valid_workload(self) -> BenchmarkSpec:
        if not self.workload_callable.isidentifier():
            raise ValueError("Workload callable must be a function name")
        if (
            self.workload_setup_callable is not None
            and not self.workload_setup_callable.isidentifier()
        ):
            raise ValueError("Workload setup callable must be a function name")
        if self.performance.setup_each_iteration and self.workload_setup_callable is None:
            raise ValueError("Per-iteration setup requires a setup callable")
        if self.performance.method == "process":
            command = self.workload_command
            if (
                len(command) < 4
                or command[:3] != [self.environment.python_executable, "-B", "-s"]
                or command[3].startswith("-")
                and command[3] not in {"-c", "-m"}
                or command[3] in {"-c", "-m"}
                and len(command) < 5
            ):
                raise ValueError(
                    "Process timing requires configured Python -B -s and a script, -c or -m"
                )
        if len(set(self.historical_pass_to_pass)) != len(self.historical_pass_to_pass):
            raise ValueError("Duplicate historical identifiers")
        return self


class Overhead(Model):
    preparation_seconds: float = 0
    patch_seconds: float = 0
    command_seconds: float = 0
    retrieval_seconds: float = 0
    cleanup_seconds: float = 0
    total_seconds: float = 0
    workload_seconds: float | None = None
    container_id: str | None = None
    cleanup_confirmed: bool = False


class RunEvidence(Model):
    execution: ExecutionResult | None = None
    report: dict[str, Any] | None = None
    error: str | None = None
    overhead: Overhead = Field(default_factory=Overhead)
    patch_rejected: bool = False


class TestResult(Model):
    node_id: str
    outcome: Outcome
    fingerprint: str | None = None
    detail: str = ""


class CorrectnessResult(Model):
    tests: list[TestResult] = Field(default_factory=list)
    collected: list[str] = Field(default_factory=list)
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    xfailed: int = 0
    xpassed: int = 0
    complete: bool = False
    execution_status: str = "not_run"
    reasons: list[str] = Field(default_factory=list)
    duration_seconds: float = 0
    runs: list[RunEvidence] = Field(default_factory=list)
    reconciliation: dict[str, Any] = Field(default_factory=dict)


class PerformanceResult(Model):
    method: str
    samples: list[float] = Field(default_factory=list)
    warmup_samples: list[float] = Field(default_factory=list)
    completed_measurements: int = 0
    mean: float | None = None
    median: float | None = None
    stdev: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    cv: float | None = None
    valid: bool = False
    reliable: bool = False
    reasons: list[str] = Field(default_factory=list)
    runs: list[RunEvidence] = Field(default_factory=list)


class Comparison(Model):
    verdict: Verdict
    reason_codes: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def default_reason_code(cls, value: Any) -> Any:
        if isinstance(value, dict) and not value.get("reason_codes") and "verdict" in value:
            value = {**value, "reason_codes": [Verdict(value["verdict"]).value.upper()]}
        return value

    reasons: list[str]
    speedup: float | None = None
    runtime_reduction_percent: float | None = None
    observed_speedup_band: tuple[float, float] | None = None
    regressions: list[str] = Field(default_factory=list)
    preexisting_failures: list[str] = Field(default_factory=list)
    improvements: list[str] = Field(default_factory=list)


class BaselineResult(Model):
    identity_preparation_seconds: float = 0
    baseline_id: str
    benchmark_id: str
    fingerprint: str
    created_at: datetime
    valid: bool
    reasons: list[str]
    correctness: CorrectnessResult
    performance: PerformanceResult | None = None
    identity: dict[str, Any]
    conditions: dict[str, Any] | None = None
    cache_hit: bool = False
    artifact: str | None = None


class VerificationResult(Model):
    identity_preparation_seconds: float = 0
    verification_id: str
    candidate_id: str
    patch_digest: str
    baseline: BaselineResult
    correctness: CorrectnessResult | None = None
    performance: PerformanceResult | None = None
    comparison: Comparison
    policy: VerificationPolicy
    explanation: str
    lock_wait_seconds: float
    total_seconds: float
    artifacts: dict[str, str] = Field(default_factory=dict)
