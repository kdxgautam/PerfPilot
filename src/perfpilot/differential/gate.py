"""Differential verification gate evaluation and artifact persistence (M25.3).

Enforces fail-closed semantics under ``policy="required"`` while keeping ``policy="off"``
backward-compatible with existing M2 test-confirmed runs and ``policy="advisory"`` non-blocking.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError

from perfpilot.differential.runner import run_differential
from perfpilot.schemas.differential import (
    CaseObservation,
    ConfirmationLevel,
    DifferentialGateDecision,
    DifferentialPolicy,
    DifferentialSpec,
    DifferentialVerdict,
)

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
