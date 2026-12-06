"""Documented CLI exit codes and host-verdict mappings. Standard library only."""

from __future__ import annotations

from enum import IntEnum
from typing import Any


class ExitCode(IntEnum):
    OK = 0
    INTERNAL_ERROR = 1
    USAGE = 2
    NOT_ACCEPTED = 3
    INCONCLUSIVE = 4
    REFUSED = 5
    INFRASTRUCTURE = 6
    EVIDENCE_INVALID = 7
    INTERRUPTED = 130


class Refused(Exception):
    """A prerequisite or authorization check failed before any execution started."""

    def __init__(self, message: str, request: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.request = request


class UsageError(Exception):
    pass


NOT_ACCEPTED = {
    "patch_rejected",
    "correctness_regression",
    "performance_regression",
    "no_significant_improvement",
}
INFRASTRUCTURE = {"baseline_invalid", "execution_error"}


def verdict_exit(verdict: str) -> ExitCode:
    if verdict == "accepted":
        return ExitCode.OK
    if verdict == "inconclusive":
        return ExitCode.INCONCLUSIVE
    if verdict in INFRASTRUCTURE:
        return ExitCode.INFRASTRUCTURE
    return ExitCode.NOT_ACCEPTED


def profile_exit(status: str) -> ExitCode:
    if status == "succeeded":
        return ExitCode.OK
    if status == "partial":
        return ExitCode.INCONCLUSIVE
    if status == "cancelled":
        return ExitCode.INTERRUPTED
    return ExitCode.INFRASTRUCTURE


def workflow_exit(
    status: str, final_verdict: str | None, attempts: list[str], error: bool
) -> ExitCode:
    """Success only for an independently confirmed acceptance; never round inconclusive up."""
    if status == "cancelled":
        return ExitCode.INTERRUPTED
    if status == "accepted" and final_verdict == "accepted":
        return ExitCode.OK
    if error or status in {"invalid_baseline", "profile_failed"}:
        return ExitCode.INFRASTRUCTURE
    if (
        final_verdict == "inconclusive"
        or "inconclusive" in attempts
        or status.startswith("deadline_before")
    ):
        return ExitCode.INCONCLUSIVE
    return ExitCode.NOT_ACCEPTED
