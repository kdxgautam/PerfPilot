"""Typed schema for deterministic repository workload discovery (M24.1)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


EvidenceKind = Literal[
    "benchmark_script",
    "benchmark_fixture",
    "test_file",
    "public_api",
    "manifest",
    "doc",
    "existing_workload",
]

Relevance = Literal["high", "medium", "low"]


class EvidenceRef(_Model):
    path: str
    kind: EvidenceKind
    symbol: str | None = None
    line: int | None = None
    note: str = ""


class CandidateEntrypoint(_Model):
    module: str
    symbol: str
    kind: Literal["function", "method", "class", "benchmark_callable"]
    source_path: str
    line: int
    signature: str | None = None
    relevance: Relevance
    reason: str


class InputSource(_Model):
    path: str
    format: Literal[
        "json_benchmark_cases",
        "json_fixture",
        "benchmark_script",
        "pytest_benchmark",
        "asv_benchmark",
        "test_data",
        "existing_workload",
        "other",
    ]
    size_bytes: int
    item_count: int | None = None
    relevance: Relevance
    adapter: str | None = None
    summary: str


class AdapterCandidate(_Model):
    adapter_id: Literal["json_case_suite", "benchmark_script", "pytest_benchmark"]
    confidence: Relevance
    input_paths: list[str]
    entrypoint: str | None = None
    constraints: list[str] = Field(default_factory=list)
    reason: str


class WorkloadDiscoveryReport(_Model):
    schema_version: Literal[1] = 1
    repository_id: str | None = None
    revision: str | None = None
    status: Literal["discoverable_adapter", "discoverable_needs_generation", "undiscoverable"]
    confidence: Relevance
    preferred_source: Literal[
        "upstream_benchmark_fixture",
        "upstream_benchmark_script",
        "public_api_and_tests",
        "existing_workload",
        "none",
    ]
    committed_files_scanned: int
    truncated: bool
    entrypoints: list[CandidateEntrypoint]
    input_sources: list[InputSource]
    adapter_candidates: list[AdapterCandidate]
    manifests: list[str]
    docs: list[str]
    existing_workloads: list[str]
    constraints: list[str]
    unknowns: list[str]
    evidence: list[EvidenceRef]
    summary: str


class GeneratedWorkloadOutput(_Model):
    workload_source: str
    setup_callable: str = "setup"
    workload_callable: str = "workload"
    selected_apis: list[str]
    input_provenance: str
    expected_behavior: str
    rationale: str
    coverage_gaps: list[str]


class WorkloadGenerationDraft(_Model):
    schema_version: Literal[1] = 1
    repository_id: str
    revision: str
    mode: Literal["deterministic_adapter", "ai_assisted"]
    adapter_id: str | None = None
    provider: str | None = None
    model: str | None = None
    contract_id: str | None = None
    cost_usd: float = 0.0
    draft_sha256: str
    trusted: Literal[False] = False
    overwrites_existing_workload: bool
    discovery_summary: str
    evidence: list[EvidenceRef]
    output: GeneratedWorkloadOutput


class WorkloadGenerationPlan(_Model):
    schema_version: Literal[1] = 1
    kind: Literal["perfpilot_workload_generation_plan"] = "perfpilot_workload_generation_plan"
    plan_id: str
    repository_id: str
    revision: str
    provider: str
    model: str
    contract_id: str | None = None
    contract_sha256: str | None = None
    max_usd: float
    max_requests: Literal[1] = 1
    source_scope: list[str]
    focus_hint: str | None = None
    repair_problems: list[str] = Field(default_factory=list)
    context_sha256: str
    plan_sha256: str
    confirmation_phrase: str


class StaticCheckResult(_Model):
    valid: bool
    workload_sha256: str
    size_bytes: int
    setup_callable: str
    workload_callable: str
    imports: list[str]
    problems: list[str]
    warnings: list[str]


class RepetitionCalibration(_Model):
    initial_repetitions: int | None = None
    calibrated_repetitions: int | None = None
    target_min_seconds: float = 0.5
    target_max_seconds: float = 3.0
    measured_seconds: float | None = None
    multiplier: float = 1.0
    applied: bool = False
    reason: str


class ContainerSmokeResult(_Model):
    executed: bool
    setup_ok: bool
    workload_ok: bool
    repeatable: bool
    output_digest: str | None = None
    sample_seconds: list[float]
    median_seconds: float | None = None
    cv: float | None = None
    stable: bool
    profile_signal_ok: bool
    baseline_tests_ok: bool
    problems: list[str]


class WorkloadValidationRecord(_Model):
    schema_version: Literal[1] = 1
    repository_id: str
    revision: str
    image_id: str
    workload_sha256: str
    config_sha256: str
    validated_at: str
    valid: bool
    static: StaticCheckResult
    smoke: ContainerSmokeResult | None = None
    calibration: RepetitionCalibration | None = None
    repair_attempts: int = 0
    max_repair_attempts: int = 2
    problems: list[str]
