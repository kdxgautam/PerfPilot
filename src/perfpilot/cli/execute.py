"""Thin wrappers over the existing engine for optimize, verify and profile.

Every decision comes from the engine: verdicts from M2, profile status from M3, workflow
status from the LangGraph run. This module only checks prerequisites, journals command
stages under ``artifacts/cli`` and maps returned values to output and exit codes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from perfpilot.cli.approvals import authorize_preparation
from perfpilot.cli.codes import ExitCode, Refused, UsageError, verdict_exit, workflow_exit
from perfpilot.cli.codes import profile_exit as profile_code
from perfpilot.cli.output import Reporter
from perfpilot.cli.settings import ARTIFACT_ROOT
from perfpilot.cli.tasks import Task, artifact_dir, build_spec, get_task, resolve
from perfpilot.execution.artifacts import ArtifactManager, observe_events

MAX_PATCH_BYTES = 256 * 1024
LIVE_REFUSAL = (
    "Offline optimization uses scripted responses. Live autonomous optimization is "
    "available only for sympy__sympy-26063 and only with an approved authorization: "
    "run `perfpilot optimize --task sympy__sympy-26063 --live` for a free preflight that "
    "writes the authorization request. No provider, SIE or Docker call was made."
)


async def _verification_status(spec: Any, purpose: str) -> dict[str, Any]:
    if purpose == "profile":
        from perfpilot.profiling.engine import preparation_status

        return dict(await preparation_status(spec))
    from perfpilot.benchmarking.engine import VerificationEngine

    return await VerificationEngine().preparation_status(spec)


async def _verify(spec: Any, patch: str, refresh: bool) -> Any:
    from perfpilot.benchmarking import verify_candidate

    return await verify_candidate(spec, patch, refresh_baseline=refresh)


async def _profile(spec: Any) -> Any:
    from perfpilot.profiling import profile_workload

    return await profile_workload(spec)


async def _build_index(spec: Any, root: Path) -> Any:
    from perfpilot.retrieval import RetrievalConfig, build_index

    config = RetrievalConfig(source_roots=["src"], storage_dir=root / "index")
    return await build_index(spec, config)


def _provider(index: Any, profile: Any) -> Any:
    from perfpilot.agents.scripted import FakeProvider

    return FakeProvider(index, profile)


async def _optimize(spec: Any, index: Any, model: Any, profile: Any) -> Any:
    from perfpilot.agents.workflow import run_optimization
    from perfpilot.schemas.optimization import WorkflowConfig

    return await run_optimization(spec, index, model, config=WorkflowConfig(), profile=profile)


@dataclass
class Runtime:
    """Engine entry points; tests substitute deterministic fakes."""

    root: Path = ARTIFACT_ROOT
    preparation_status: Any = _verification_status
    verify_candidate: Any = _verify
    profile_workload: Any = _profile
    build_index: Any = _build_index
    make_provider: Any = _provider
    run_optimization: Any = _optimize
    extra: dict[str, Any] = field(default_factory=dict)


class Session:
    """CLI-level journal; events persist before the observer sees them."""

    def __init__(self, root: Path) -> None:
        self.id = uuid.uuid4().hex
        self.journal = ArtifactManager(root, self.id, [])
        self.path = self.journal.root / self.id / self.id / "events.jsonl"

    async def stage(self, stage: str, status: str, **details: Any) -> None:
        await self.journal.event("command_stage", stage=stage, status=status, **details)


def read_patch(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise UsageError(f"Patch {path} must be an existing regular file")
    if path.stat().st_size > MAX_PATCH_BYTES:
        raise UsageError(f"Patch {path} exceeds {MAX_PATCH_BYTES} bytes")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise UsageError(f"Patch {path} is not UTF-8 text") from error
    if not text.strip():
        raise UsageError(f"Patch {path} is empty")
    return text


def _hotspots(profile: Any, limit: int = 3) -> list[dict[str, Any]]:
    rows = []
    for item in (getattr(profile, "hotspots", None) or [])[:limit]:
        identity = item.function.identity
        rows.append(
            {
                "name": identity.name,
                "path": identity.repository_path or identity.runtime_filename,
                "line": identity.line,
                "self_seconds": item.function.self_seconds,
                "cumulative_seconds": item.function.cumulative_seconds,
            }
        )
    return rows


def _verification_payload(check: Any, basis: str) -> dict[str, Any]:
    comparison = check.comparison
    baseline = check.baseline
    base_perf = baseline.performance
    perf = check.performance
    correct = check.correctness
    return {
        "authority": "host_verdict",
        "verification_id": check.verification_id,
        "patch_digest": check.patch_digest,
        "verdict": comparison.verdict.value,
        "reasons": comparison.reasons,
        "speedup": comparison.speedup,
        "observed_speedup_band": comparison.observed_speedup_band,
        "runtime_reduction_percent": comparison.runtime_reduction_percent,
        "minimum_speedup": check.policy.minimum_speedup,
        "baseline": {
            "valid": baseline.valid,
            "cache_hit": baseline.cache_hit,
            "tests_passed": baseline.correctness.passed,
            "median_seconds": base_perf.median if base_perf else None,
            "cv": base_perf.cv if base_perf else None,
        },
        "candidate": {
            "tests_passed": correct.passed if correct else None,
            "tests_failed": correct.failed if correct else None,
            "test_errors": correct.errors if correct else None,
            "median_seconds": perf.median if perf else None,
            "cv": perf.cv if perf else None,
            "reliable": perf.reliable if perf else None,
        },
        "preparation": basis,
        "report": check.artifacts.get("report"),
        "host_repository_modified": False,
    }


def _verification_rows(payload: dict[str, Any]) -> list[str]:
    base, cand = payload["baseline"], payload["candidate"]
    band = payload["observed_speedup_band"]
    rows = [
        f"verdict: {payload['verdict']}  (threshold {payload['minimum_speedup']}×, "
        "conservative band must clear it)",
        f"baseline: {'valid' if base['valid'] else 'INVALID'}"
        f"{' (cached)' if base['cache_hit'] else ''} · {base['tests_passed']} tests passed · "
        f"median {base['median_seconds']} s · CV {base['cv']}",
        f"candidate: {cand['tests_passed']} passed / {cand['tests_failed']} failed · "
        f"median {cand['median_seconds']} s · CV {cand['cv']} · reliable {cand['reliable']}",
        f"speedup: {payload['speedup']} · band {list(band) if band else None}",
    ]
    if base["cache_hit"]:
        rows.append("baseline reused from cache; use --refresh-baseline for a fresh measurement")
    rows += [f"reason: {r}" for r in payload["reasons"][:5]]
    rows.append(f"report: {payload['report']}")
    rows.append("The patch was applied only inside disposable containers; the host is unchanged.")
    return rows


async def verify(
    task_id: str | None,
    patch_path: Path,
    approval: Path | None,
    refresh: bool,
    reporter: Reporter,
    runtime: Runtime,
    config: Path | None = None,
) -> int:
    task, spec = resolve(task_id, config, runtime.root)
    patch = read_patch(patch_path)
    status = await runtime.preparation_status(spec, "verify")
    basis = authorize_preparation(task, "verify", status, approval, runtime.root)
    session = Session(runtime.root)
    reporter.note(f"HOST verification of {patch_path} against {task.id} ({basis})")
    with reporter, observe_events(reporter.observe):
        await session.stage("verification", "started", reason=basis)
        check = await runtime.verify_candidate(spec, patch, refresh)
        comparison = check.comparison
        await session.stage(
            "verification",
            "completed",
            verdict=comparison.verdict.value,
            speedup=comparison.speedup,
            observed_speedup_band=list(comparison.observed_speedup_band or []) or None,
            tests_passed=check.correctness.passed if check.correctness else None,
            tests_failed=check.correctness.failed if check.correctness else None,
            cache_hit=check.baseline.cache_hit,
        )
    payload = _verification_payload(check, basis)
    payload["journal"] = str(session.path)
    code = verdict_exit(payload["verdict"])
    reporter.section("HOST VERDICT (M2 verification)", _verification_rows(payload))
    reporter.result("verify", code, payload)
    return code


async def profile(
    task_id: str | None,
    approval: Path | None,
    reporter: Reporter,
    runtime: Runtime,
    config: Path | None = None,
) -> int:
    task, spec = resolve(task_id, config, runtime.root)
    status = await runtime.preparation_status(spec, "profile")
    basis = authorize_preparation(task, "profile", status, approval, runtime.root)
    session = Session(runtime.root)
    reporter.note(f"HOST baseline profiling of {task.id} ({basis}); diagnostic only, no verdict")
    with reporter, observe_events(reporter.observe):
        await session.stage("profile", "started", reason=basis)
        result = await runtime.profile_workload(spec)
        await session.stage(
            "profile",
            "completed" if result.status.value == "succeeded" else "failed",
            profile_status=result.status.value,
            hotspots=[
                {"name": h["name"], "self_seconds": h["self_seconds"]} for h in _hotspots(result)
            ],
        )
    hotspots = _hotspots(result, 10)
    payload = {
        "authority": "host_diagnostic_profile",
        "profile_id": result.profile_id,
        "status": result.status.value,
        "error": result.error,
        "hotspots": hotspots,
        "summary_truncated": result.summary_truncated,
        "artifacts": result.artifacts,
        "preparation": basis,
        "journal": str(session.path),
    }
    code = profile_code(result.status.value)
    rows = [f"status: {result.status.value}" + (f" · {result.error}" if result.error else "")]
    rows += [
        f"{h['name']} ({h['path']}:{h['line']}) self {h['self_seconds']:.4f} s · "
        f"cumulative {h['cumulative_seconds']:.4f} s"
        for h in hotspots
    ]
    reporter.section("HOST PROFILE (diagnostic; not a performance verdict)", rows)
    reporter.result("profile", code, payload)
    return code


def _workflow_payload(result: Any, scripted: bool) -> dict[str, Any]:
    investigation = result.investigation
    return {
        "run_id": result.run_id,
        "status": result.status,
        "provider": result.provider,
        "model": result.model,
        "model_responses": "scripted_fixture" if scripted else "live",
        "final_verdict": result.final_verdict,
        "final_speedup": result.final_speedup,
        "selected_patch_available": result.selected_patch is not None,
        "error_type": result.error_type,
        "error_message": result.error_message,
        "attempts": [
            {
                "hypothesis_id": a.hypothesis_id,
                "patch_digest": a.patch_digest,
                "verdict": a.verdict,
                "speedup": a.speedup,
                "reason": a.reason[:500],
                "patch_artifact": a.patch_artifact,
            }
            for a in result.attempts
        ],
        "findings": investigation.model_dump() if investigation else None,
        "findings_authority": (
            "scripted_fixture_response_host_validated_references"
            if scripted
            else "model_generated_host_validated_references"
        ),
        "total_seconds": result.total_seconds,
        "report": result.report_artifact,
        "host_repository_modified": False,
    }


def _workflow_rows(payload: dict[str, Any]) -> tuple[list[str], list[str]]:
    findings = payload["findings"] or {}
    model_rows = []
    if findings:
        model_rows.append(f"bottleneck: {findings.get('bottleneck')}")
        for h in findings.get("hypotheses", []):
            model_rows.append(f"{h['id']}: {h['mechanism']} (risk: {h['risk']})")
        model_rows.append(f"host termination assessment: {findings.get('termination_reason')}")
    else:
        model_rows.append("none recorded")
    host_rows = [
        f"workflow status: {payload['status']}",
        f"independent confirmation: {payload['final_verdict'] or 'not run'}"
        + (f" · {payload['final_speedup']:.4f}×" if payload["final_speedup"] else ""),
    ]
    for n, a in enumerate(payload["attempts"], 1):
        speed = f" · {a['speedup']:.4f}×" if a["speedup"] else ""
        host_rows.append(f"attempt {n}: {a['verdict']}{speed} · {a['reason'][:160]}")
    if payload["error_type"]:
        host_rows.append(f"error: {payload['error_type']}: {payload['error_message']}")
    host_rows.append(
        "selected patch: "
        + (
            "available in the report for human review"
            if payload["selected_patch_available"]
            else "none"
        )
        + "; nothing was applied to the host repository"
    )
    host_rows.append(f"report: {payload['report']}")
    return model_rows, host_rows


async def optimize(task_id: str, live: bool, reporter: Reporter, runtime: Runtime) -> int:
    task = get_task(task_id)
    if live:
        raise Refused(LIVE_REFUSAL)
    if not task.offline_optimize:
        raise Refused(
            f"Offline optimization uses scripted responses that exist only for the local "
            f"fixture; {task.id} would require live inference. " + LIVE_REFUSAL
        )
    spec = build_spec(task.id, runtime.root)
    status = await runtime.preparation_status(spec, "verify")
    basis = authorize_preparation(task, "verify", status, None, runtime.root)
    reporter.model_tag = "SCRIPTED"
    reporter.note(
        "SCRIPTED MODEL RESPONSES — no live inference. Docker execution, profiling, "
        "retrieval, patch validation and verification are real.",
        style="bold yellow",
    )
    session = Session(runtime.root)
    index = None
    try:
        with reporter, observe_events(reporter.observe):
            await session.stage("source_index", "started", reason=basis)
            index = await runtime.build_index(spec, artifact_dir(task.id, runtime.root))
            await session.stage(
                "source_index",
                "completed",
                index_id=index.id[:16],
                chunks=len(index.chunks),
                files=len(index.snapshot.files),
            )
            await session.stage("profile", "started")
            profile_result = await runtime.profile_workload(spec)
            succeeded = profile_result.status.value == "succeeded"
            await session.stage(
                "profile",
                "completed" if succeeded else "failed",
                profile_status=profile_result.status.value,
                hotspots=[
                    {"name": h["name"], "self_seconds": h["self_seconds"]}
                    for h in _hotspots(profile_result)
                ],
            )
            if not succeeded:
                payload = {
                    "status": "profile_failed",
                    "profile_status": profile_result.status.value,
                    "error": profile_result.error,
                    "journal": str(session.path),
                }
                code = profile_code(profile_result.status.value)
                code = ExitCode.INFRASTRUCTURE if code == ExitCode.OK else code
                failed = True
            else:
                failed = False
                model = runtime.make_provider(index, profile_result)
                result = await runtime.run_optimization(spec, index, model, profile_result)
        if failed:
            reporter.section("HOST", [f"profiling did not succeed: {payload['profile_status']}"])
            reporter.result("optimize", code, payload)
            return code
    finally:
        if index is not None:
            index.store.close()
    payload = _workflow_payload(result, scripted=True)
    payload["journal"] = str(session.path)
    code = workflow_exit(
        result.status,
        result.final_verdict,
        [a.verdict for a in result.attempts],
        result.error_type is not None,
    )
    model_rows, host_rows = _workflow_rows(payload)
    reporter.section(
        "SCRIPTED FIXTURE FINDINGS (not live model output; references host-validated)", model_rows
    )
    reporter.section("HOST VERDICT (authoritative)", host_rows)
    reporter.result("optimize", code, payload)
    return code


__all__ = ["Runtime", "Task", "optimize", "profile", "verify"]
