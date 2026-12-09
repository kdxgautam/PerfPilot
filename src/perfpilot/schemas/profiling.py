"""Typed diagnostic evidence; never a benchmarking result or verification verdict."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from perfpilot.schemas.benchmarking import Overhead
from perfpilot.schemas.execution import ExecutionResult, Model

Count = Annotated[int, Field(strict=True, ge=0)]
Seconds = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
PROTOCOL = "m3-profile-v1"


class ProfileConfig(Model):
    invocations: int = Field(default=1, strict=True, ge=1)
    timeout: float = Field(default=120, gt=0, allow_inf_nan=False)
    max_report_bytes: int = Field(default=8 * 1024**2, strict=True, ge=4096, le=64 * 1024**2)
    max_functions: int = Field(default=10000, strict=True, ge=1)
    max_edges: int = Field(default=50000, strict=True, ge=0)
    top_hotspots: int = Field(default=20, strict=True, ge=1)
    max_callers: int = Field(default=5, strict=True, ge=0)
    max_callees: int = Field(default=5, strict=True, ge=0)
    max_summary_bytes: int = Field(default=32 * 1024, strict=True, ge=256)
    repository_include: list[str] = Field(default_factory=lambda: ["*"])
    repository_exclude: list[str] = Field(default_factory=list)

    @field_validator("repository_include", "repository_exclude")
    @classmethod
    def relative_filters(cls, rules: list[str]) -> list[str]:
        for rule in rules:
            if (
                not rule
                or rule.startswith("/")
                or ".." in rule.split("/")
                or "\\" in rule
                or "\x00" in rule
            ):
                raise ValueError("Source filters must be repository-relative globs")
        return rules


class SourceKind(StrEnum):
    REPOSITORY = "repository_source"
    PROTECTED = "repository_protected"
    STDLIB = "standard_library"
    DEPENDENCY = "third_party"
    BUILTIN = "builtin_native"
    TRUSTED = "trusted_infrastructure"
    UNKNOWN = "unknown_dynamic"


class FunctionIdentity(Model):
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    runtime_filename: str
    line: Count
    name: str = Field(min_length=1)
    repository_path: str | None
    source_kind: SourceKind
    resolved: StrictBool
    potentially_editable: StrictBool
    resolution_reason: str


class FunctionProfile(Model):
    identity: FunctionIdentity
    primitive_calls: Count
    total_calls: Count
    self_seconds: Seconds
    cumulative_seconds: Seconds
    self_per_total_call: Seconds | None
    cumulative_per_primitive_call: Seconds | None
    self_time_fraction: Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)] | None
    caller_count: Count
    callee_count: Count

    @model_validator(mode="after")
    def counts_and_time(self) -> FunctionProfile:
        if (
            self.primitive_calls > self.total_calls
            or self.self_seconds > self.cumulative_seconds + 1e-9
        ):
            raise ValueError("Inconsistent function statistics")
        return self


class CallEdge(Model):
    caller_id: str
    callee_id: str
    primitive_calls: Count
    total_calls: Count
    self_seconds: Seconds
    cumulative_seconds: Seconds

    @model_validator(mode="after")
    def counts(self) -> CallEdge:
        if self.primitive_calls > self.total_calls:
            raise ValueError("Inconsistent edge call counts")
        return self


class ProfileReport(Model):
    protocol: Literal["m3-profile-v1"]
    report_complete: StrictBool
    workload_completed: StrictBool
    profile_started: StrictBool
    requested_invocations: Count
    completed_invocations: Count
    total_profile_seconds: Seconds
    total_calls: Count
    primitive_calls: Count
    original_function_count: Count
    original_edge_count: Count
    omitted_functions: Count
    omitted_edges: Count
    truncated: StrictBool
    truncation_reasons: list[str]
    retained_self_time_coverage: (
        Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)] | None
    )
    ranking_scope: Literal["original_profile", "retained_evidence"]
    rankings: dict[str, list[str]]
    functions: list[FunctionProfile]
    edges: list[CallEdge]
    conditions: dict[str, Any]
    runtime_paths: dict[str, list[str]]
    profiler: dict[str, Any]
    import_seconds: Seconds
    profile_elapsed_seconds: Seconds
    setup_seconds: Seconds = 0
    analysis_seconds: Seconds
    report_bytes: Count
    error: str | None


class ProfileStatus(StrEnum):
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    INFRASTRUCTURE_ERROR = "infrastructure_error"
    INVALID_REPORT = "invalid_report"


class HotspotSummary(Model):
    function: FunctionProfile
    ranking_reasons: list[str]
    callers: list[CallEdge]
    callees: list[CallEdge]
    omitted_callers: Count
    omitted_callees: Count


class ProfileResult(Model):
    profile_id: str
    benchmark_id: str
    repository: str
    revision: str
    workload_sha256: str
    config: ProfileConfig
    original_image_id: str | None = None
    prepared_image_id: str | None = None
    status: ProfileStatus = ProfileStatus.FAILED
    report: ProfileReport | None = None
    execution: ExecutionResult | None = None
    overhead: Overhead = Field(default_factory=Overhead)
    lock_wait_seconds: Seconds = 0
    hotspots: list[HotspotSummary] = Field(default_factory=list)
    summary_text: str = ""
    summary_truncated: bool = False
    error: str | None = None
    artifacts: dict[str, str] = Field(default_factory=dict)


# M19: deterministic opportunity analysis over an existing profile report. Every number is a
# measurement read from the aggregated cProfile graph or a ratio of two such measurements;
# every lead is an inference and is labeled as one.

RatioNote = Literal[
    "zero_denominator",
    "recursive_edge_exceeds_callee_cumulative",
    "recursive_edge_exceeds_caller_calls",
]


class EdgeMeasurement(Model):
    """One aggregated caller→callee edge. It is a graph relationship, not one call site."""

    caller_id: str
    callee_id: str
    edge_total_calls: Count
    edge_primitive_calls: Count
    edge_self_seconds: Seconds
    edge_cumulative_seconds: Seconds
    # Edge total calls divided by the caller's primitive (non-recursive) calls.
    calls_per_caller_call: float | None
    # Edge cumulative seconds divided by the callee's cumulative seconds, for this edge only.
    share_of_callee_cumulative: float | None
    ratio_notes: list[RatioNote] = Field(default_factory=list)


class CallerChain(Model):
    """Dominant-caller walk upward from one hotspot, one aggregated edge per hop."""

    hotspot_id: str
    hops: list[EdgeMeasurement]
    tied_callers: list[int]  # equally ranked alternative callers at each hop
    stop: Literal["entry", "cycle", "max_depth", "missing_edges", "weak_attribution"]


class OpportunityLead(Model):
    kind: Literal["local_hotspot", "upstream_aggregation", "high_repetition", "dependency_entry"]
    category_hint: Literal["local", "eliminate", "reduce_repetition", "algorithm", "reuse"]
    function_ids: list[str]
    measured: dict[str, float | int]
    question: str
    status: Literal["inferred"] = "inferred"


class ProfileCoverage(Model):
    truncated: StrictBool
    truncation_reasons: list[str]
    omitted_functions: Count
    omitted_edges: Count
    retained_self_time_coverage: float | None
    ranking_scope: str
    partial: StrictBool  # truncated, or some retained function lost caller edges


class OpportunityReport(Model):
    profile_id: str
    coverage: ProfileCoverage
    top_self_time: list[str]
    top_repository_cumulative: list[str]
    chains: list[CallerChain]
    leads: list[OpportunityLead]
    limitations: list[str]
