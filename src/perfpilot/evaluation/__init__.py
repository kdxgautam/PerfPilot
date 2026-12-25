"""Operator-only evaluation of retained and new autonomous runs."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from pathlib import Path

from pydantic import Field

from perfpilot.benchmarking.engine import VerificationEngine
from perfpilot.execution.artifacts import resolve_artifact_ref
from perfpilot.schemas.benchmarking import BenchmarkSpec, Verdict, VerificationResult
from perfpilot.schemas.execution import Model
from perfpilot.schemas.optimization import WorkflowResult


class TaskOutcome(Model):
    task: str
    attempted: bool
    environment_label: str = "original_official_image"
    baseline_valid: bool | None = None
    investigation_complete: bool = False
    candidate_verification_complete: bool = False
    candidate_count: int = 0
    verified: bool = False
    speedup: float | None = None
    termination_reason: str | None = None
    measurement_stage: str | None = None
    failure_reason: str | None = None
    workflow_artifact: str | None = None
    final_artifact: str | None = None
    review_status: str = "external_application_not_performed"
    external_application_status: str = "not_performed"
    candidate_states: list[str] = Field(default_factory=list)
    model_requests: int | None = None
    tool_calls: int | None = None
    hypotheses: int | None = None
    denied_operations: int | None = None
    baseline_median_seconds: float | None = None
    baseline_correctness_passes: int | None = None
    baseline_correctness_errors: int | None = None
    baseline_artifact: str | None = None
    prior_baseline_artifact: str | None = None
    prior_baseline_errors: int | None = None
    candidate_median_seconds: float | None = None
    baseline_cv: float | None = None
    candidate_cv: float | None = None
    observed_speedup_band: tuple[float, float] | None = None
    final_correctness_passes: int | None = None
    final_correctness_errors: int | None = None
    workflow_seconds: float | None = None
    llm_budget_snapshot: dict[str, float | int] = Field(default_factory=dict)
    sie_budget_snapshot: dict[str, float | int] = Field(default_factory=dict)
    timeline_artifact: str | None = None


class BaselinePreflight(Model):
    task: str
    valid: bool
    reasons: list[str]
    fingerprint: str
    correctness_passes: int
    correctness_errors: int
    variability: float | None
    median_per_operation_seconds: float | None
    median_aggregate_seconds: float | None
    setup_seconds: float
    execution_seconds: float


async def baseline_preflight(spec: BenchmarkSpec) -> BaselinePreflight:
    """Establish original correctness and workload costs before generating candidates."""
    baseline = await VerificationEngine().establish_baseline(spec, force=True)
    performance = baseline.performance
    runs = performance.runs if performance else []
    reports = [run.report for run in runs if run.report and run.report.get("complete")]
    aggregates = sorted(
        float(report["aggregate_seconds"]) for report in reports if "aggregate_seconds" in report
    )
    aggregate = aggregates[len(aggregates) // 2] if aggregates else None
    return BaselinePreflight(
        task=spec.benchmark_id,
        valid=baseline.valid,
        reasons=baseline.reasons,
        fingerprint=baseline.fingerprint,
        correctness_passes=baseline.correctness.passed,
        correctness_errors=baseline.correctness.errors,
        variability=performance.cv if performance else None,
        median_per_operation_seconds=performance.median if performance else None,
        median_aggregate_seconds=aggregate,
        setup_seconds=sum(float(report.get("setup_seconds", 0)) for report in reports),
        execution_seconds=baseline.identity_preparation_seconds
        + baseline.correctness.duration_seconds
        + sum(run.overhead.total_seconds for run in runs),
    )


class EvaluationReport(Model):
    version: int = 1
    intended_tasks: list[str]
    tasks: list[TaskOutcome] = Field(default_factory=list)
    artifact_hashes: dict[str, str] = Field(default_factory=dict)

    @property
    def attempted(self) -> int:
        return sum(t.attempted for t in self.tasks)

    @property
    def completed_end_to_end(self) -> int:
        return sum(t.candidate_verification_complete for t in self.tasks)

    @property
    def independently_verified(self) -> int:
        return sum(t.verified for t in self.tasks)

    @property
    def success_rate(self) -> float:
        return self.independently_verified / len(self.intended_tasks)

    @property
    def geometric_mean_speedup(self) -> float | None:
        values = [t.speedup for t in self.tasks if t.verified and t.speedup is not None]
        return math.exp(sum(math.log(value) for value in values) / len(values)) if values else None

    def summary(self) -> dict[str, object]:
        return {
            "intended_cases": len(self.intended_tasks),
            "attempted": self.attempted,
            "completed_end_to_end": self.completed_end_to_end,
            "independently_verified": self.independently_verified,
            "success_rate": self.success_rate,
            "geometric_mean_speedup": self.geometric_mean_speedup,
            "geometric_mean_denominator": self.independently_verified,
        }


def import_run(task: str, workflow_path: Path) -> tuple[TaskOutcome, dict[str, str]]:
    """Validate referenced evidence without reading candidate patch contents into agent input."""
    workflow = WorkflowResult.model_validate_json(workflow_path.read_text())
    artifact_dir = (
        workflow_path.parents[2] if len(workflow_path.parents) >= 3 else workflow_path.parent
    )

    def _resolve(recorded: str) -> Path:
        if not Path(recorded).is_absolute():
            return artifact_dir / resolve_artifact_ref(recorded, artifact_dir)
        return Path(recorded)

    roots = [
        workflow_path,
        *(_resolve(a.patch_artifact) for a in workflow.attempts if a.patch_artifact),
        *(_resolve(a.verification_artifact) for a in workflow.attempts if a.verification_artifact),
    ]
    if workflow.final_verification_artifact:
        roots.append(_resolve(workflow.final_verification_artifact))
    events_path = workflow_path.with_name("events.jsonl")
    if events_path.is_file():
        roots.append(events_path)
    hashes: dict[str, str] = {}
    artifact_root = Path.cwd().joinpath("artifacts").resolve()

    def add_references(value: object) -> None:
        if isinstance(value, dict):
            for item in value.values():
                add_references(item)
        elif isinstance(value, list):
            for item in value:
                add_references(item)
        elif isinstance(value, str) and value.startswith(str(artifact_root) + "/"):
            roots.append(Path(value))

    for record in [workflow_path, *(path for path in roots if path.suffix == ".json")]:
        add_references(json.loads(record.read_text()))
    for path in roots:
        if not path.is_file():
            raise ValueError(f"Missing retained evidence: {path}")
        hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    latest_initial = None
    for attempt in workflow.attempts:
        if (
            attempt.patch_artifact
            and hashes[str(_resolve(attempt.patch_artifact))] != attempt.patch_digest
        ):
            raise ValueError("Candidate patch digest mismatch")
        if attempt.verification_artifact:
            initial = VerificationResult.model_validate_json(
                _resolve(attempt.verification_artifact).read_text()
            )
            if initial.patch_digest != attempt.patch_digest:
                raise ValueError("Candidate verification identity mismatch")
            if initial.comparison.verdict.value != attempt.verdict:
                raise ValueError("Candidate verification verdict mismatch")
            latest_initial = initial
    final = None
    if workflow.final_verification_artifact:
        final = VerificationResult.model_validate_json(
            _resolve(workflow.final_verification_artifact).read_text()
        )
        if (
            not workflow.selected_patch
            or hashlib.sha256(workflow.selected_patch.encode()).hexdigest() != final.patch_digest
        ):
            raise ValueError("Final patch identity mismatch")
        if workflow.final_verdict != final.comparison.verdict.value:
            raise ValueError("Final verdict mismatch")
        if not math.isclose(
            workflow.final_speedup or 0, final.comparison.speedup or 0, rel_tol=1e-12
        ):
            raise ValueError("Final speedup mismatch")
    verified = bool(
        final
        and final.comparison.verdict == Verdict.ACCEPTED
        and final.baseline.valid
        and final.correctness is not None
        and final.correctness.complete
        and final.correctness.failed == 0
        and final.correctness.errors == 0
        and final.performance is not None
        and final.performance.reliable
        and final.baseline.performance is not None
        and final.baseline.performance.reliable
        and all(
            run.overhead.cleanup_confirmed
            for collection in (
                final.baseline.correctness.runs,
                final.baseline.performance.runs,
                final.correctness.runs,
                final.performance.runs,
            )
            for run in collection
        )
        and final.patch_digest == workflow.attempts[-1].patch_digest
    )
    events = (
        [json.loads(line) for line in events_path.read_text().splitlines()]
        if events_path.is_file()
        else []
    )
    candidate_states = [
        "provisionally_accepted"
        if attempt.verdict == Verdict.ACCEPTED.value
        else attempt.verdict
        if attempt.verdict in (Verdict.INCONCLUSIVE.value, "invalid_patch")
        else "rejected"
        for attempt in workflow.attempts
    ]
    if verified:
        candidate_states[-1] = "independently_verified"
    measured = final or latest_initial
    return TaskOutcome(
        task=task,
        attempted=True,
        baseline_valid=measured.baseline.valid if measured else None,
        investigation_complete=workflow.investigation is not None,
        candidate_verification_complete=any(a.verification_artifact for a in workflow.attempts),
        candidate_count=len(workflow.attempts),
        verified=verified,
        speedup=final.comparison.speedup if verified and final else None,
        termination_reason=workflow.status,
        measurement_stage="independent_confirmation" if final else "initial" if measured else None,
        failure_reason=None if verified else workflow.error_message or workflow.status,
        workflow_artifact=str(workflow_path),
        final_artifact=workflow.final_verification_artifact,
        review_status="awaiting_human_review" if verified else "external_application_not_performed",
        candidate_states=candidate_states,
        model_requests=len(workflow.llm_usage),
        tool_calls=sum(event.get("event") == "tool" for event in events),
        hypotheses=len(workflow.investigation.hypotheses) if workflow.investigation else None,
        denied_operations=sum(
            event.get("event") in ("tool_denied", "candidate_denied") for event in events
        ),
        baseline_median_seconds=measured.baseline.performance.median
        if measured and measured.baseline.performance
        else None,
        baseline_correctness_passes=measured.baseline.correctness.passed if measured else None,
        baseline_correctness_errors=measured.baseline.correctness.errors if measured else None,
        baseline_artifact=measured.baseline.artifact if measured else None,
        candidate_median_seconds=measured.performance.median
        if measured and measured.performance
        else None,
        baseline_cv=measured.baseline.performance.cv
        if measured and measured.baseline.performance
        else None,
        candidate_cv=measured.performance.cv if measured and measured.performance else None,
        observed_speedup_band=measured.comparison.observed_speedup_band if measured else None,
        final_correctness_passes=final.correctness.passed if final and final.correctness else None,
        final_correctness_errors=final.correctness.errors if final and final.correctness else None,
        workflow_seconds=workflow.total_seconds,
        llm_budget_snapshot=workflow.llm_budget,
        sie_budget_snapshot=workflow.sie_budget,
        timeline_artifact=str(events_path) if events_path.is_file() else None,
    ), hashes


async def run_sequential(
    tasks: list[tuple[str, Callable[[], object]]], report: EvaluationReport
) -> EvaluationReport:
    """Invoke preauthorized operator jobs sequentially; each job owns the existing workflow."""
    for task, job in tasks:
        try:
            value = job()
            if hasattr(value, "__await__"):
                value = await value  # type: ignore[misc]
            if not isinstance(value, Path):
                raise ValueError("Evaluation job must return its workflow result path")
            outcome, hashes = import_run(task, value)
            report.tasks.append(outcome)
            report.artifact_hashes.update(hashes)
        except Exception as error:
            report.tasks.append(
                TaskOutcome(
                    task=task, attempted=True, failure_reason=f"{type(error).__name__}: {error}"
                )
            )
    return report
