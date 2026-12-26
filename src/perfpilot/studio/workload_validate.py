"""Pre-freeze workload validation and deterministic repetition calibration (M24.3).

Static checks run offline on AST only. Runtime smoke validation MUST run inside an isolated,
network-disabled container (never executing untrusted generated workloads on the host).
Validation records are bound to ``workload_sha256``, ``config_sha256``, ``revision`` and
``image_id`` so any later edit immediately marks validation stale and blocks one-click runs.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import math
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from perfpilot.adapters.custom import load_custom
from perfpilot.schemas.workload_discovery import (
    ContainerSmokeResult,
    RepetitionCalibration,
    StaticCheckResult,
    WorkloadValidationRecord,
)
from perfpilot.studio import local

VALIDATION_FILE = "workload.validation.json"
MAX_WORKLOAD_BYTES = 64 * 1024
MAX_CV = 0.05
TARGET_MIN_SECONDS = 0.5
TARGET_MAX_SECONDS = 3.0
DEFAULT_MAX_REPAIR_ATTEMPTS = 2
NETWORK_MODULES = {"requests", "urllib", "httpx", "aiohttp", "socket"}
SUBPROCESS_MODULES = {"subprocess"}
REPS_RE = re.compile(r"(?m)^(\s*REPETITIONS\s*=\s*)(\d+)(\s*(?:#.*)?)$")
_DYNAMIC_TS_PARAM_RE = re.compile(r"\[[^\]]*\b\d{2}:\d{2}:\d{2}\b[^\]]*\]")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validation_path(config_dir: Path) -> Path:
    return config_dir / VALIDATION_FILE


def static_check(
    source: str,
    *,
    setup_callable: str = "setup",
    workload_callable: str = "workload",
    max_bytes: int = MAX_WORKLOAD_BYTES,
) -> StaticCheckResult:
    """AST-only static validation (not a security proof)."""
    encoded = source.encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    problems: list[str] = []
    warnings: list[str] = []
    imports: set[str] = set()

    if not source.strip():
        return StaticCheckResult(
            valid=False,
            workload_sha256=digest,
            size_bytes=len(encoded),
            setup_callable=setup_callable,
            workload_callable=workload_callable,
            imports=[],
            problems=["workload source is empty"],
            warnings=[],
        )
    if len(encoded) > max_bytes:
        problems.append(f"workload exceeds {max_bytes} bytes")
    if local.TEMPLATE_MARKER in source:
        problems.append("workload still contains the template marker")
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        problems.append(f"syntax error: {error.msg} (line {error.lineno})")
        return StaticCheckResult(
            valid=False,
            workload_sha256=digest,
            size_bytes=len(encoded),
            setup_callable=setup_callable,
            workload_callable=workload_callable,
            imports=[],
            problems=problems,
            warnings=warnings,
        )

    defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for name in (setup_callable, workload_callable):
        if name not in defs:
            problems.append(f"missing top-level def {name}()")
        else:
            fn = defs[name]
            req_pos = len(fn.args.posonlyargs) + len(fn.args.args) - len(fn.args.defaults)
            req_kw = sum(1 for d in fn.args.kw_defaults if d is None)
            if req_pos > 0 or req_kw > 0:
                problems.append(
                    f"{name}() must accept zero required arguments "
                    f"(found {req_pos} required positional, {req_kw} required keyword-only)"
                )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                imports.add(root)
                if root in NETWORK_MODULES:
                    problems.append(f"disallowed network import: {root}")
                if root in SUBPROCESS_MODULES:
                    problems.append(f"disallowed subprocess import: {root}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            imports.add(root)
            if root in NETWORK_MODULES:
                problems.append(f"disallowed network import: {root}")
            if root in SUBPROCESS_MODULES:
                problems.append(f"disallowed subprocess import: {root}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                if (
                    node.func.attr == "sleep"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "time"
                ):
                    problems.append("disallowed call: time.sleep")
                elif (
                    node.func.attr == "system"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                ):
                    problems.append("disallowed call: os.system")
            elif isinstance(node.func, ast.Name):
                if node.func.id in ("eval", "exec"):
                    problems.append(f"disallowed dynamic execution: {node.func.id}")
                elif node.func.id == "open":
                    mode_arg: ast.expr | None = None
                    if len(node.args) >= 2:
                        mode_arg = node.args[1]
                    for kw in node.keywords:
                        if kw.arg == "mode":
                            mode_arg = kw.value
                    if (
                        isinstance(mode_arg, ast.Constant)
                        and isinstance(mode_arg.value, str)
                        and any(ch in mode_arg.value for ch in ("w", "a", "x", "+"))
                    ):
                        problems.append(f"disallowed file write mode in open({mode_arg.value!r})")

    if len(source.splitlines()) > 400:
        warnings.append("workload is long (>400 lines); review carefully for hidden setup/IO")

    return StaticCheckResult(
        valid=not problems,
        workload_sha256=digest,
        size_bytes=len(encoded),
        setup_callable=setup_callable,
        workload_callable=workload_callable,
        imports=sorted(imports),
        problems=sorted(set(problems)),
        warnings=warnings,
    )


def calibrate_repetitions(
    source: str,
    measured_seconds: float,
    *,
    target_min: float = TARGET_MIN_SECONDS,
    target_max: float = TARGET_MAX_SECONDS,
    min_reps: int = 1,
    max_reps: int = 10_000,
) -> tuple[str, RepetitionCalibration]:
    """Deterministically scale top-level ``REPETITIONS = <int>`` into ``[target_min, target_max]``.

    Returns ``(updated_source, calibration)`` without writing anything to disk.
    """
    match = REPS_RE.search(source)
    if match is None:
        return (
            source,
            RepetitionCalibration(
                initial_repetitions=None,
                calibrated_repetitions=None,
                target_min_seconds=target_min,
                target_max_seconds=target_max,
                measured_seconds=measured_seconds,
                multiplier=1.0,
                applied=False,
                reason="no top-level integer REPETITIONS constant found",
            ),
        )
    initial = int(match.group(2))
    if initial <= 0 or measured_seconds <= 0:
        return (
            source,
            RepetitionCalibration(
                initial_repetitions=initial,
                calibrated_repetitions=initial,
                target_min_seconds=target_min,
                target_max_seconds=target_max,
                measured_seconds=measured_seconds,
                multiplier=1.0,
                applied=False,
                reason="cannot calibrate from non-positive repetitions or runtime",
            ),
        )
    if target_min <= measured_seconds <= target_max:
        return (
            source,
            RepetitionCalibration(
                initial_repetitions=initial,
                calibrated_repetitions=initial,
                target_min_seconds=target_min,
                target_max_seconds=target_max,
                measured_seconds=measured_seconds,
                multiplier=1.0,
                applied=False,
                reason="measured baseline runtime is already within target band",
            ),
        )
    aim = 1.0 if measured_seconds < target_min else 1.5
    multiplier = aim / measured_seconds
    calibrated = max(min_reps, min(max_reps, math.ceil(initial * multiplier)))
    if calibrated == initial:
        return (
            source,
            RepetitionCalibration(
                initial_repetitions=initial,
                calibrated_repetitions=initial,
                target_min_seconds=target_min,
                target_max_seconds=target_max,
                measured_seconds=measured_seconds,
                multiplier=round(multiplier, 4),
                applied=False,
                reason="clamped at repetition boundary",
            ),
        )
    replacement = f"{match.group(1)}{calibrated}{match.group(3)}"
    updated = source[: match.start()] + replacement + source[match.end() :]
    direction = "increased" if calibrated > initial else "decreased"
    return (
        updated,
        RepetitionCalibration(
            initial_repetitions=initial,
            calibrated_repetitions=calibrated,
            target_min_seconds=target_min,
            target_max_seconds=target_max,
            measured_seconds=measured_seconds,
            multiplier=round(multiplier, 4),
            applied=True,
            reason=f"{direction} REPETITIONS from {initial} to {calibrated} targeting ~{aim:.1f} s",
        ),
    )


def _read_prior_record(config_dir: Path) -> tuple[WorkloadValidationRecord | None, str | None]:
    path = _validation_path(config_dir)
    if path.is_symlink() or not path.is_file():
        return None, None
    try:
        raw = path.read_text(encoding="utf-8")
        return WorkloadValidationRecord.model_validate_json(raw), _sha256(raw)
    except (OSError, ValueError):
        return None, None


def _extract_run_errors(baseline: Any) -> list[str]:
    """Extract concise unique tracebacks from failed container runner reports."""
    sources: list[Any] = []
    if baseline.performance is not None and baseline.performance.runs:
        sources.extend(baseline.performance.runs)
    if not any((getattr(r, "report", None) or {}).get("error") for r in sources):
        if baseline.correctness is not None and baseline.correctness.runs:
            sources.extend(baseline.correctness.runs)
    seen: list[str] = []
    for run in sources:
        raw = (getattr(run, "report", None) or {}).get("error")
        if not isinstance(raw, str) or not raw.strip():
            continue
        # Keep the last 3 non-empty lines so exception type and message stay intact.
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        tail = " | ".join(lines[-3:])[:300]
        msg = f"container error: {tail}"
        if msg not in seen:
            seen.append(msg)
        if len(seen) >= 2:
            break
    return seen


def _extract_dynamic_timestamp_tests(baseline: Any) -> list[str]:
    """Flag parametrized pytest node IDs containing today's date and an HH:MM:SS clock time."""
    correctness = getattr(baseline, "correctness", None)
    tests = getattr(correctness, "tests", None) if correctness is not None else None
    if not tests:
        return []
    today = datetime.now(UTC)
    date_tokens = (
        today.strftime("%Y-%m-%d"),
        today.strftime("%m-%d-%Y"),
        today.strftime("%d-%m-%Y"),
        today.strftime("%Y/%m/%d"),
    )
    seen: list[str] = []
    for test in tests:
        node_id = getattr(test, "node_id", "")
        if not isinstance(node_id, str) or not _DYNAMIC_TS_PARAM_RE.search(node_id):
            continue
        if not any(tok in node_id for tok in date_tokens):
            continue
        msg = (
            "dynamic timestamp in parametrized test node_id (will mismatch across runs): "
            f"{node_id} — narrow [correctness] selections to exclude this file"
        )
        if msg not in seen:
            seen.append(msg)
        if len(seen) >= 2:
            break
    return seen


def _default_container_smoke(target: Any, source: str) -> ContainerSmokeResult:
    """Run baseline validation inside the pinned, network-disabled Docker environment."""
    from perfpilot.benchmarking.engine import establish_baseline
    from perfpilot.profiling.engine import profile_workload
    from perfpilot.schemas.profiling import ProfileStatus

    async def _run() -> ContainerSmokeResult:
        baseline = await establish_baseline(target.spec)
        timing = baseline.performance
        cv = timing.cv if timing else None
        median = timing.median if timing else None
        samples = list(timing.samples) if timing else []
        baseline_tests_ok = bool(baseline.correctness and baseline.correctness.passed > 0
                                 and baseline.correctness.failed == 0
                                 and baseline.correctness.errors == 0)  # fmt: skip
        stable = bool(cv is not None and cv <= MAX_CV)
        profile_ok = False
        problems = list(baseline.reasons)
        for detail in _extract_run_errors(baseline):
            if detail not in problems:
                problems.append(detail)
        for warning in _extract_dynamic_timestamp_tests(baseline):
            if warning not in problems:
                problems.append(warning)
        if baseline.valid:
            profile = await profile_workload(target.spec)
            profile_ok = bool(
                profile.status == ProfileStatus.SUCCEEDED
                and profile.report is not None
                and bool(profile.report.functions)
            )
            if not profile_ok:
                problems.append("profile produced no actionable hotspot signal")
        return ContainerSmokeResult(
            executed=True,
            setup_ok=bool(baseline.performance is not None),
            workload_ok=bool(baseline.performance is not None and median is not None),
            repeatable=bool(baseline.valid),
            output_digest=baseline.fingerprint,
            sample_seconds=samples,
            median_seconds=median,
            cv=cv,
            stable=stable,
            profile_signal_ok=profile_ok,
            baseline_tests_ok=baseline_tests_ok,
            problems=problems,
        )

    try:
        return asyncio.run(_run())
    except Exception as error:
        raise local.OnboardingError(
            f"Isolated container validation failed: {type(error).__name__}: {str(error)[:300]}",
            500,
        ) from None


def _save_record(config_dir: Path, record: WorkloadValidationRecord) -> None:
    local._atomic_write(
        _validation_path(config_dir),
        (record.model_dump_json(indent=2) + "\n").encode("utf-8"),
    )


def validate_workload(
    root: Path,
    artifacts: Path,
    repo_id: str,
    *,
    smoke_runner: Callable[[Any, str], ContainerSmokeResult] | None = None,
    max_repair_attempts: int = DEFAULT_MAX_REPAIR_ATTEMPTS,
    record_repair_attempt: bool = False,
) -> WorkloadValidationRecord:
    """Validate saved ``workload.py`` statically and inside an isolated container."""
    repo = local.source_for(root, repo_id)
    git = local.git_state(repo)
    if not git.get("available") or not git.get("revision") or not git.get("clean"):
        raise local.OnboardingError(
            "Repository must be clean with a valid Git revision before validation"
        )
    revision = str(git["revision"])
    cfg_dir = local.config_dir(root, repo_id)
    saved = local.saved_files(root, repo_id)
    workload_src = saved.get("workload")
    config_src = saved.get("config")
    if workload_src is None or config_src is None:
        raise local.OnboardingError("Save Dockerfile, workload.py and perfpilot.toml first", 404)

    prior, _ = _read_prior_record(cfg_dir)
    repair_attempts = prior.repair_attempts if prior is not None else 0
    if record_repair_attempt:
        if repair_attempts >= max_repair_attempts:
            raise local.OnboardingError(
                f"Repair budget exhausted ({repair_attempts}/{max_repair_attempts}); "
                "edit workload.py manually",
                422,
            )
        repair_attempts += 1

    workload_sha = _sha256(workload_src)
    config_sha = _sha256(config_src)
    identity = local.identity(root, repo_id) or {}
    image_id = str(identity.get("image_id") or "")
    static = static_check(workload_src)
    problems = list(static.problems)
    now = datetime.now(UTC).isoformat()

    if not static.valid:
        record = WorkloadValidationRecord(
            repository_id=repo_id,
            revision=revision,
            image_id=image_id,
            workload_sha256=workload_sha,
            config_sha256=config_sha,
            validated_at=now,
            valid=False,
            static=static,
            smoke=None,
            calibration=None,
            repair_attempts=repair_attempts,
            max_repair_attempts=max_repair_attempts,
            problems=problems,
        )
        _save_record(cfg_dir, record)
        return record

    if not image_id or image_id == local.PLACEHOLDER_ID:
        problems.append("Build the reviewed Docker image before container workload validation")
        record = WorkloadValidationRecord(
            repository_id=repo_id,
            revision=revision,
            image_id=image_id,
            workload_sha256=workload_sha,
            config_sha256=config_sha,
            validated_at=now,
            valid=False,
            static=static,
            smoke=None,
            calibration=None,
            repair_attempts=repair_attempts,
            max_repair_attempts=max_repair_attempts,
            problems=problems,
        )
        _save_record(cfg_dir, record)
        return record

    target = load_custom(cfg_dir / "perfpilot.toml", artifact_root=artifacts)
    runner = smoke_runner or _default_container_smoke
    smoke = runner(target, workload_src)
    smoke_problems = list(smoke.problems)
    if not smoke.executed:
        smoke_problems.append("container smoke did not execute")
    elif (
        not smoke.baseline_tests_ok
        and not smoke.setup_ok
        and not smoke.workload_ok
        and not smoke.sample_seconds
    ):
        smoke_problems.append("baseline correctness tests did not pass")
        smoke_problems.append("performance smoke skipped because baseline correctness did not pass")
    else:
        if not smoke.setup_ok:
            smoke_problems.append("setup() failed in isolated container")
        if not smoke.workload_ok:
            smoke_problems.append("workload() failed in isolated container")
        if not smoke.repeatable:
            smoke_problems.append("workload output was not repeatable")
        if not smoke.stable or (smoke.cv is None or smoke.cv > MAX_CV):
            smoke_problems.append(f"baseline timing CV exceeds {MAX_CV:.0%} threshold")
        if not smoke.profile_signal_ok:
            smoke_problems.append("baseline profile did not produce an actionable signal")
        if not smoke.baseline_tests_ok:
            smoke_problems.append("baseline correctness tests did not pass")
    problems.extend(sorted(set(smoke_problems)))

    calibration: RepetitionCalibration | None = None
    if smoke.median_seconds is not None:
        _, calibration = calibrate_repetitions(workload_src, smoke.median_seconds)

    record = WorkloadValidationRecord(
        repository_id=repo_id,
        revision=revision,
        image_id=image_id,
        workload_sha256=workload_sha,
        config_sha256=config_sha,
        validated_at=now,
        valid=not problems,
        static=static,
        smoke=smoke,
        calibration=calibration,
        repair_attempts=repair_attempts,
        max_repair_attempts=max_repair_attempts,
        problems=problems,
    )
    _save_record(cfg_dir, record)
    return record


def validation_status(root: Path, repo_id: str) -> dict[str, Any]:
    """Check whether saved ``workload.validation.json`` matches the current config and workload."""
    cfg_dir = local.config_dir(root, repo_id)
    record, record_sha = _read_prior_record(cfg_dir)
    if record is None or record_sha is None:
        return {"state": "unvalidated", "valid": None}
    saved = local.saved_files(root, repo_id)
    identity = local.identity(root, repo_id) or {}
    current_wl = _sha256(saved.get("workload") or "")
    current_cfg = _sha256(saved.get("config") or "")
    current_img = str(identity.get("image_id") or "")
    current_rev = str(identity.get("revision") or "")
    stale = (
        record.workload_sha256 != current_wl
        or record.config_sha256 != current_cfg
        or (current_img and record.image_id != current_img)
        or (current_rev and record.revision != current_rev)
    )
    if stale:
        return {
            "state": "stale",
            "valid": False,
            "reason": (
                "workload.py or configuration changed after validation; "
                "re-review and revalidate"
            ),
        }
    if record.valid:
        return {
            "state": "valid",
            "valid": True,
            "workload_sha256": record.workload_sha256,
            "validation_sha256": record_sha,
        }
    return {"state": "failed", "valid": False, "problems": record.problems}
