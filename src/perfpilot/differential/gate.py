"""Differential verification gate evaluation and artifact persistence (M25.3).

Enforces fail-closed semantics under ``policy="required"`` while keeping ``policy="off"``
backward-compatible with existing M2 test-confirmed runs and ``policy="advisory"`` non-blocking.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from perfpilot.differential.corpus import (
    build_adversarial_string_cases,
    build_adversarial_table_cases,
    build_json_compliance_corpus,
    merge_cases,
)
from perfpilot.differential.runner import (
    DEFAULT_LIMITATIONS,
    make_docker_runner,
    run_differential,
)
from perfpilot.schemas.differential import (
    CaseObservation,
    ConfirmationLevel,
    DifferentialCase,
    DifferentialGateDecision,
    DifferentialPolicy,
    DifferentialSpec,
    DifferentialVerdict,
)
from perfpilot.schemas.optimization import WorkflowResult

MAX_DIFFERENTIAL_ARTIFACT_BYTES = 2 * 1024 * 1024
DIFFERENTIAL_ARTIFACT_NAME = "differential.json"


def evaluate_differential_gate(
    *,
    host_verified: bool,
    host_verdict: str | None,
    policy: DifferentialPolicy = "off",
    verdict: DifferentialVerdict | None = None,
    patch_digest: str | None = None,
    is_post_hoc_audit: bool = False,
) -> DifferentialGateDecision:
    """Combine host verification state with an optional differential verdict under ``policy``."""
    raw_host = host_verdict or "none"
    if not host_verified:
        return DifferentialGateDecision(
            policy=policy,
            host_verdict=raw_host,
            effective_verdict=raw_host,
            export_allowed=False,
            confirmation_level="not_confirmed",
            patch_digest=patch_digest,
            differential=verdict,
            reason=(
                "Candidate was not independently confirmed by host verification; "
                "differential gate did not grant confirmation."
            ),
            is_post_hoc_audit=is_post_hoc_audit,
        )

    accepted_verdict = host_verdict or "accepted"
    passed = verdict is not None and verdict.status == "passed"

    if policy == "off":
        level: ConfirmationLevel
        if passed:
            reason = (
                "Differential policy is off; passing differential evidence is attached "
                "(empirical check, not proof of equivalence)."
            )
            level = "differential_confirmed"
        else:
            reason = (
                "Differential policy is off; host verification stands as test-confirmed only."
            )
            level = "test_confirmed"
        return DifferentialGateDecision(
            policy=policy,
            host_verdict=accepted_verdict,
            effective_verdict=accepted_verdict,
            export_allowed=True,
            confirmation_level=level,
            patch_digest=patch_digest,
            differential=verdict,
            reason=reason,
            is_post_hoc_audit=is_post_hoc_audit,
        )

    if policy == "advisory":
        if passed:
            return DifferentialGateDecision(
                policy=policy,
                host_verdict=accepted_verdict,
                effective_verdict=accepted_verdict,
                export_allowed=True,
                confirmation_level="differential_confirmed",
                patch_digest=patch_digest,
                differential=verdict,
                reason=(
                    "Advisory differential check passed "
                    "(empirical evidence, not proof of equivalence)."
                ),
                is_post_hoc_audit=is_post_hoc_audit,
            )
        detail = (
            "no differential verdict was recorded"
            if verdict is None
            else f"differential status was {verdict.status} ({verdict.reason})"
        )
        return DifferentialGateDecision(
            policy=policy,
            host_verdict=accepted_verdict,
            effective_verdict=accepted_verdict,
            export_allowed=True,
            confirmation_level="test_confirmed",
            patch_digest=patch_digest,
            differential=verdict,
            reason=(
                f"Advisory differential policy does not block export, but {detail}; "
                "outcome remains test-confirmed only."
            ),
            is_post_hoc_audit=is_post_hoc_audit,
        )

    # policy == "required": fail closed on missing or non-passing verdicts.
    if passed:
        return DifferentialGateDecision(
            policy=policy,
            host_verdict=accepted_verdict,
            effective_verdict=accepted_verdict,
            export_allowed=True,
            confirmation_level="differential_confirmed",
            patch_digest=patch_digest,
            differential=verdict,
            reason=(
                "Required differential check passed "
                "(empirical evidence, not proof of equivalence)."
            ),
            is_post_hoc_audit=is_post_hoc_audit,
        )

    if verdict is None:
        reason = (
            "Required differential verification verdict is missing; failing closed and "
            "blocking export."
        )
    else:
        reason = (
            f"Required differential verification failed closed with status "
            f"'{verdict.status}': {verdict.reason}"
        )
    return DifferentialGateDecision(
        policy=policy,
        host_verdict=accepted_verdict,
        effective_verdict="differential_rejected",
        export_allowed=False,
        confirmation_level="not_confirmed",
        patch_digest=patch_digest,
        differential=verdict,
        reason=reason,
        is_post_hoc_audit=is_post_hoc_audit,
    )


def verify_confirmed_patch_differential(
    *,
    spec: DifferentialSpec,
    patch_digest: str,
    baseline_runner: Callable[[DifferentialSpec], list[CaseObservation]],
    candidate_runner: Callable[[DifferentialSpec], list[CaseObservation]],
    policy: DifferentialPolicy = "required",
    check_baseline_repeatability: bool = True,
    is_post_hoc_audit: bool = False,
) -> DifferentialGateDecision:
    """Run differential verification on an exact confirmed patch and evaluate the gate."""
    verdict = run_differential(
        spec,
        baseline_runner=baseline_runner,
        candidate_runner=candidate_runner,
        check_baseline_repeatability=check_baseline_repeatability,
    )
    return evaluate_differential_gate(
        host_verified=True,
        host_verdict="accepted",
        policy=policy,
        verdict=verdict,
        patch_digest=patch_digest,
        is_post_hoc_audit=is_post_hoc_audit,
    )


def write_differential_artifact(run_dir: Path, decision: DifferentialGateDecision) -> Path:
    """Persist ``differential.json`` inside ``run_dir``, refusing symlinks."""
    if run_dir.is_symlink() or not run_dir.is_dir():
        raise ValueError("Differential artifact run_dir must be an existing non-symlink directory")
    target = run_dir / DIFFERENTIAL_ARTIFACT_NAME
    if target.is_symlink():
        raise ValueError("Refusing to write differential.json through a symlink")
    payload = (json.dumps(decision.model_dump(mode="json"), indent=2) + "\n").encode("utf-8")
    if len(payload) > MAX_DIFFERENTIAL_ARTIFACT_BYTES:
        raise ValueError(
            f"Differential artifact exceeds {MAX_DIFFERENTIAL_ARTIFACT_BYTES} bytes"
        )
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    fd = os.open(target, flags, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
    return target


def read_differential_artifact(run_dir: Path) -> DifferentialGateDecision | None:
    """Read and validate ``differential.json`` from ``run_dir`` if present; refuse symlinks."""
    if run_dir.is_symlink():
        raise ValueError("Differential artifact run_dir must not be a symlink")
    target = run_dir / DIFFERENTIAL_ARTIFACT_NAME
    if target.is_symlink():
        raise ValueError("differential.json must not be a symlink")
    if not target.exists():
        return None
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise ValueError(f"Could not open differential.json: {error}") from None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_DIFFERENTIAL_ARTIFACT_BYTES:
            raise ValueError("differential.json must be a regular file within size limits")
        raw = stream.read(MAX_DIFFERENTIAL_ARTIFACT_BYTES + 1)
    try:
        return DifferentialGateDecision.model_validate_json(raw)
    except ValidationError as error:
        raise ValueError(f"Invalid differential.json: {error}") from None


def _resolve_corpus_files(
    target: Any, corpus_paths: list[str], repo_root: Path | None
) -> list[Path]:
    bases = [target.config_path.resolve().parent]
    if repo_root is not None:
        bases.append(repo_root.resolve())
    found: list[Path] = []
    for rel in corpus_paths:
        for base in bases:
            candidate = base / rel
            if candidate.is_symlink() or not candidate.is_file():
                continue
            if candidate.resolve().is_relative_to(base):
                found.append(candidate)
                break
    return found


def run_post_confirmation_differential(
    target: Any,
    run_id: str,
    *,
    runner_factory: Callable[
        [Any, str | None], Callable[[DifferentialSpec], list[CaseObservation]]
    ]
    | None = None,
    repo_root: Path | None = None,
) -> DifferentialGateDecision | None:
    """Run configured differential checks on an accepted run and persist ``differential.json``."""
    policy: DifferentialPolicy = target.config.verification.differential_policy
    diff_cfg = target.config.differential
    if policy == "off" and diff_cfg is None:
        return None

    artifact_dir = Path(target.spec.environment.artifact_dir)
    run_dir = artifact_dir / run_id / run_id
    result_path = run_dir / "result.json"
    if (
        artifact_dir.is_symlink()
        or (artifact_dir / run_id).is_symlink()
        or run_dir.is_symlink()
        or result_path.is_symlink()
        or not result_path.is_file()
    ):
        return None
    workflow = WorkflowResult.model_validate_json(result_path.read_text(encoding="utf-8"))
    if workflow.final_verdict != "accepted" or not workflow.selected_patch:
        return None
    patch_digest = hashlib.sha256(workflow.selected_patch.encode("utf-8")).hexdigest()

    if diff_cfg is None:
        decision = evaluate_differential_gate(
            host_verified=True,
            host_verdict="accepted",
            policy=policy,
            verdict=None,
            patch_digest=patch_digest,
        )
        write_differential_artifact(run_dir, decision)
        return decision

    groups: list[list[DifferentialCase]] = []
    files = _resolve_corpus_files(target, list(diff_cfg.corpus_paths), repo_root)
    if files:
        try:
            comp = build_json_compliance_corpus(
                files,
                callable_module=diff_cfg.callable_module,
                callable_name=diff_cfg.callable_name,
                max_cases=diff_cfg.max_cases,
                seed=diff_cfg.seed,
            )
            groups.append(comp.cases)
        except ValueError:
            pass
    if diff_cfg.adversarial == "string":
        groups.append(build_adversarial_string_cases(seed=diff_cfg.seed))
    elif diff_cfg.adversarial == "table":
        groups.append(build_adversarial_table_cases(seed=diff_cfg.seed))

    merged = merge_cases(*groups, max_cases=diff_cfg.max_cases) if groups else []
    if not merged:
        empty_digest = hashlib.sha256(
            json.dumps(
                {
                    "callable_module": diff_cfg.callable_module,
                    "callable_name": diff_cfg.callable_name,
                    "seed": diff_cfg.seed,
                    "cases": [],
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        unsupported = DifferentialVerdict(
            status="unsupported",
            seed=diff_cfg.seed,
            corpus_sha256=empty_digest,
            cases_total=0,
            cases_compared=0,
            mismatches_total=0,
            mismatches_sample=[],
            baseline_repeatable=False,
            elapsed_seconds=0.0,
            limitations=list(DEFAULT_LIMITATIONS),
            reason="No differential cases could be built from the configured corpus.",
        )
        decision = evaluate_differential_gate(
            host_verified=True,
            host_verdict="accepted",
            policy=policy,
            verdict=unsupported,
            patch_digest=patch_digest,
        )
        write_differential_artifact(run_dir, decision)
        return decision

    spec = DifferentialSpec(
        callable_module=diff_cfg.callable_module,
        callable_name=diff_cfg.callable_name,
        seed=diff_cfg.seed,
        cases=merged,
        normalization=diff_cfg.normalization,
        max_cases=diff_cfg.max_cases,
        timeout_seconds=diff_cfg.timeout_seconds,
    )
    factory = runner_factory or (lambda env, patch: make_docker_runner(env, patch=patch))
    decision = verify_confirmed_patch_differential(
        spec=spec,
        patch_digest=patch_digest,
        baseline_runner=factory(target.spec.environment, None),
        candidate_runner=factory(target.spec.environment, workflow.selected_patch),
        policy=policy,
        check_baseline_repeatability=True,
        is_post_hoc_audit=False,
    )
    write_differential_artifact(run_dir, decision)
    return decision
