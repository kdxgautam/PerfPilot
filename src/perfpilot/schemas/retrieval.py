"""Operator-owned retrieval inputs and bounded, provenance-bearing results."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator

from perfpilot.execution.container_helper import relative_path
from perfpilot.schemas.execution import Model


class RetrievalConfig(Model):
    source_roots: list[str] = Field(default_factory=lambda: ["src"])
    source_excludes: list[str] = Field(
        default_factory=lambda: [
            "testing",
            "benchmarks",
            "__pycache__",
            ".pytest_cache",
            "build",
            "dist",
            "*.egg-info",
            "conftest.py",
            "_antlr",
        ]
    )
    max_file_bytes: int = Field(default=1024**2, ge=1, le=1024**2)
    max_files: int = Field(default=5000, ge=1, le=5000)
    max_source_bytes: int = Field(default=32 * 1024**2, ge=1, le=32 * 1024**2)
    export_bytes: int = Field(default=64 * 1024**2, ge=1024, le=64 * 1024**2)
    export_timeout: float = Field(default=120, gt=0, allow_inf_nan=False)
    chunk_bytes: int = Field(default=4096, ge=256, le=16384)
    context_bytes: int = Field(default=1024, ge=0, le=4096)
    overlap_fraction: float = Field(default=0.1, ge=0, le=0.25)
    max_chunks: int = Field(default=50000, ge=1, le=50000)
    storage_bytes: int = Field(default=2 * 1024**3, ge=65536, le=2 * 1024**3)
    storage_dir: Path = Path("artifacts/retrieval")
    batch_size: int = Field(default=32, ge=1, le=256)
    concurrency: int = Field(default=2, ge=1, le=8)
    indexing_timeout: float = Field(default=3600, gt=0, allow_inf_nan=False)
    bm25_k1: float = Field(default=1.5, gt=0, allow_inf_nan=False)
    bm25_b: float = Field(default=0.75, ge=0, le=1)
    lexical_depth: int = Field(default=30, ge=10, le=100)
    dense_depth: int = Field(default=30, ge=10, le=100)
    rrf_constant: int = Field(default=60, ge=1)
    rerank_pool: int = Field(default=30, ge=10, le=100)
    discovery_results: int = Field(default=8, ge=1, le=100)
    hotspot_seeds: int = Field(default=6, ge=1, le=20)
    context_limit: int = Field(default=48000, ge=1024, le=128000)

    @field_validator("source_roots", "source_excludes")
    @classmethod
    def paths(cls, values: list[str]) -> list[str]:
        for value in values:
            relative_path(value)
        if len(values) != len(set(values)):
            raise ValueError("Duplicate source rules")
        return values


class SourceFile(Model):
    path: str
    content: str
    sha256: str
    byte_count: int
    lines: int
    editable: bool
    encoding: str = "utf-8"

    @field_validator("path")
    @classmethod
    def safe_path(cls, value: str) -> str:
        return relative_path(value)


class SourceSnapshot(Model):
    id: str
    benchmark_id: str
    repository: str
    revision: str
    original_image_id: str
    prepared_image_id: str
    workload_sha256: str
    policy: dict[str, Any]
    source_roots: list[str]
    source_excludes: list[str]
    files: list[SourceFile]
    skipped: list[dict[str, str]]
    overhead: dict[str, Any] = Field(default_factory=dict)


class CodeChunk(Model):
    id: str
    definition_id: str
    snapshot_id: str
    revision: str
    path: str
    module: str
    qualified_name: str
    name: str
    kind: str
    start_line: int
    end_line: int
    start_offset: int
    end_offset: int
    definition_start: int
    definition_end: int
    parent: str | None
    signature: str
    docstring: str | None
    source: str
    context: str
    content_hash: str
    editable: bool

    def representation(self) -> str:
        return (
            f"Path: {self.path}\nSymbol: {self.module}.{self.qualified_name}\n"
            f"Kind: {self.kind}\n{self.context}\n{self.source}"
        )


class IndexManifest(Model):
    id: str
    snapshot_id: str
    state: Literal["lexical_ready", "embedding", "resumable", "ready"] = "lexical_ready"
    chunks: int
    embedded: int = 0
    model_key: str | None = None
    dimension: int | None = None
    skipped: list[dict[str, str]] = Field(default_factory=list)
    durations: dict[str, float] = Field(default_factory=dict)
    error: str | None = None


class SearchHit(Model):
    chunk: CodeChunk
    lexical_rank: int | None = None
    dense_rank: int | None = None
    hybrid_rank: int | None = None
    reranked_rank: int | None = None
    lexical_score: float | None = None
    dense_score: float | None = None
    fusion_score: float | None = None
    reranker_score: float | None = None


class SearchResult(Model):
    query: str
    requested_method: str
    actual_method: str
    status: Literal["complete", "hybrid_degraded", "lexical_fallback"]
    hits: list[SearchHit]
    failures: list[str] = Field(default_factory=list)
    latency: dict[str, float] = Field(default_factory=dict)
    models: dict[str, str] = Field(default_factory=dict)


class InvestigationContext(Model):
    snapshot_id: str
    benchmark_id: str
    revision: str
    profile_id: str
    queries: list[str]
    anchors: list[dict[str, Any]]
    discoveries: list[dict[str, Any]]
    relationships: list[dict[str, Any]]
    mappings: list[dict[str, Any]]
    retrieval: list[dict[str, Any]]
    omissions: list[str]
    complete: bool
    estimated_tokens: int = 0
    serialized_bytes: int = 0
    token_accounting: str = "ceil(serialized UTF-8 bytes / 4); not model tokenization"


# Operator-set cumulative SIE ceilings (raised December 8, 2026 from $5, 100 M tokens and
# 3,000 requests). Ledger rows and unresolved reservations always count against them.
SIE_USD_CEILING = 20.0
SIE_TOKEN_CEILING = 500_000_000
SIE_REQUEST_CEILING = 10_000


class InferenceConfig(Model):
    embedding_model: str = "Qwen/Qwen3-Embedding-4B"
    reranking_model: str = "Qwen/Qwen3-Reranker-4B"
    dimension: int = Field(default=2560, ge=1, le=8192)
    embedding_price_per_million: float = Field(default=0.06, gt=0, allow_inf_nan=False)
    reranking_price_per_million: float = Field(default=0.0425, gt=0, allow_inf_nan=False)
    ceiling_usd: float = Field(default=5, gt=0, le=SIE_USD_CEILING, allow_inf_nan=False)
    request_limit: int = Field(default=3000, ge=1, le=SIE_REQUEST_CEILING)
    token_limit: int = Field(default=50000000, ge=1, le=SIE_TOKEN_CEILING)
    attempts: int = Field(default=3, ge=1, le=3)
    attempt_timeout: float = Field(default=150, gt=0, le=150)
    operation_timeout: float = Field(default=450, gt=0, le=450)
