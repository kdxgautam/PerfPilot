"""Typed schemas for isolated differential verification (M25.1)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


DifferentialPolicy = Literal["off", "advisory", "required"]


class NormalizationConfig(_Model):
    strict_types: bool = True
    strict_whitespace: bool = True
    strict_ordering: bool = True
    float_abs_tol: float | None = Field(default=None, ge=0.0)
    compare_exception_type: bool = True
    compare_exception_message: bool = False


class DifferentialCase(_Model):
    case_id: str = Field(min_length=1, max_length=128)
    args: list[Any] = Field(default_factory=list)
    kwargs: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)


class DifferentialSpec(_Model):
    schema_version: Literal[1] = 1
    callable_module: str = Field(min_length=1, max_length=256)
    callable_name: str = Field(min_length=1, max_length=256)
    seed: int = 0
    cases: list[DifferentialCase] = Field(min_length=1, max_length=5000)
    normalization: NormalizationConfig = Field(default_factory=NormalizationConfig)
    max_cases: int = Field(default=2000, ge=1, le=5000)
    max_output_bytes: int = Field(default=64 * 1024, ge=256, le=1024 * 1024)
    timeout_seconds: int = Field(default=120, ge=5, le=600)


class CaseObservation(_Model):
    case_id: str
    status: Literal["ok", "exception", "unserializable", "oversized", "timeout"]
    type_name: str | None = None
    value: Any = None
    value_sha256: str | None = None
    exception_type: str | None = None
    exception_message: str | None = None


class CaseMismatch(_Model):
    case_id: str
    kind: Literal[
        "value_mismatch",
        "type_mismatch",
        "exception_mismatch",
        "status_mismatch",
        "oracle_error",
    ]
    baseline_summary: str
    candidate_summary: str
    tags: list[str] = Field(default_factory=list)


class DifferentialVerdict(_Model):
    schema_version: Literal[1] = 1
    status: Literal[
        "passed",
        "semantic_difference",
        "oracle_invalid",
        "unsupported",
        "timed_out",
        "error",
    ]
    seed: int
    corpus_sha256: str
    cases_total: int
    cases_compared: int
    mismatches_total: int
    mismatches_sample: list[CaseMismatch]
    baseline_repeatable: bool
    elapsed_seconds: float
    limitations: list[str]
    reason: str


ConfirmationLevel = Literal["not_confirmed", "test_confirmed", "differential_confirmed"]


class DifferentialGateDecision(_Model):
    schema_version: Literal[1] = 1
    policy: DifferentialPolicy
    host_verdict: str
    effective_verdict: str
    export_allowed: bool
    confirmation_level: ConfirmationLevel
    patch_digest: str | None = None
    differential: DifferentialVerdict | None = None
    reason: str
    is_post_hoc_audit: bool = False
