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
