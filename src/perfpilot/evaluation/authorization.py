"""Operator live-run authorization. Never expose these functions as agent tools.

The checks generalize the corrected-24884 authorization in ``examples/evaluation_live.py``,
which reuses the shared helpers below: an exact identity match, budget fit against both
cumulative ledgers including unresolved reservations, and single use enforced by exclusive
creation of a consumption record before any paid request.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator

from perfpilot.schemas.execution import Model

LIVE_TASKS = ("sympy__sympy-26063",)
PROVIDER_MODELS = {"openai": "gpt-6.2-sol", "gemini": "gemini-4-neon"}
MAX_SEARCHES = 12
SIE_TOKEN_CEILING = 100_000_000
SIE_USD_CEILING = 5.0
SIE_REQUEST_CEILING = 3000
LLM_CUMULATIVE_CEILING = 20.0
LLM_RUN_CEILING = 10.0
SHA256 = re.compile(r"^(sha256:)?[0-9a-f]{64}$")


def representation_aggregate(representations: Iterable[str]) -> str:
    """Order-independent digest of the exact source texts approved for transmission."""
    hashes = sorted(hashlib.sha256(text.encode()).hexdigest() for text in representations)
    return hashlib.sha256("".join(hashes).encode()).hexdigest()


def llm_exposure(ledger: Path) -> float:
    """Settled plus unresolved LLM exposure, read without modifying the ledger."""
    if not ledger.is_file():
        return 0.0
    db = sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        value = db.execute(
            "SELECT coalesce(sum(coalesce(settled,reserved)),0) FROM attempts"
        ).fetchone()[0]
    finally:
        db.close()
    return float(value)


def sie_budget_readonly(store_dir: Path) -> dict[str, float | int]:
    """The SIE ledger totals, read without opening the store for writing."""
    path = store_dir / "index.sqlite"
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        settled, exposure, count, tokens, unknown = db.execute(
            "SELECT coalesce(sum(settled),0),coalesce(sum(coalesce(settled,reserved)),0),"
            "count(*),coalesce(sum(tokens),0),coalesce(sum(settled IS NULL),0) FROM requests"
        ).fetchone()
    finally:
        db.close()
    return {
        "settled_usd": settled,
        "settled_plus_reserved_usd": exposure,
        "http_attempts": count,
        "conservative_input_tokens": tokens,
        "unknown_charges": unknown,
    }


def retrieval_reservation(searches: int = MAX_SEARCHES) -> tuple[int, float]:
    """Conservative tokens and USD for query encoding plus reranking of every search."""
    tokens = searches * 30 * (8192 + 8192 + 512)
    return tokens, tokens * 0.0425 / 1_000_000 + searches * 0.00001


def encode_reservation(conservative_tokens: int, minimum_requests: int) -> tuple[int, float]:
    """Two attempts per new embedding batch, as reserved by the budgeted SIE client."""
    usd = 2 * (conservative_tokens * 0.06 / 1_000_000 + minimum_requests * 0.00001)
    return 2 * conservative_tokens, usd


def consume_once(path: Path, record: dict[str, Any]) -> None:
    """Atomically create the consumption record; a second or concurrent use fails."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        json.dump(record, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


class LiveAuthorization(Model):
    schema_version: Literal[1] = 1
    kind: Literal["perfpilot_live_authorization"] = "perfpilot_live_authorization"
    authorization_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    authorization_status: Literal["pending_operator_approval", "approved"]
    approved_live_runs: Literal[1] = 1
    task: Literal["sympy__sympy-26063"]
    repository: str
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    workload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    original_image_id: str
    prepared_images: dict[Literal["verify", "profile"], str]
    snapshot_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    index_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    chunks: int = Field(ge=1)
    representation_hashes_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sie_model_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    embedding_model: str
    embedding_revision: str
    reranking_model: str
    reranking_revision: str
    expected_new_embeddings: Literal[0] = 0
    provider: Literal["openai", "gemini"]
    model: str
    reasoning: Literal["medium"] = "medium"
    max_model_requests: int = Field(default=20, ge=1, le=20)
    max_searches: int = Field(default=MAX_SEARCHES, ge=0, le=MAX_SEARCHES)
    llm_run_usd: float = Field(gt=0, le=LLM_RUN_CEILING)
    llm_cumulative_usd: float = Field(gt=0, le=LLM_CUMULATIVE_CEILING)
    sie_cumulative_usd: float = Field(gt=0, le=SIE_USD_CEILING)
    sie_token_limit: int = Field(gt=0, le=SIE_TOKEN_CEILING)
    sie_request_limit: int = Field(gt=0, le=SIE_REQUEST_CEILING)
    artifact_root: str
    prepared_at: str
    basis: dict[str, Any] = Field(default_factory=dict)

    @field_validator("original_image_id")
    @classmethod
    def image_digest(cls, value: str) -> str:
        if not SHA256.fullmatch(value):
            raise ValueError("Original image must be a pinned sha256 identity")
        return value

    @field_validator("model")
    @classmethod
    def known_model(cls, value: str) -> str:
        if value not in PROVIDER_MODELS.values():
            raise ValueError("Unsupported model contract")
        return value

    def consumption_path(self, root: Path) -> Path:
        return root / "authorizations" / f"{self.authorization_id}.consumed.json"


def load_authorization(path: Path) -> LiveAuthorization:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 256 * 1024:
        raise ValueError(f"Authorization {path} must be a regular file of at most 256 KiB")
    return LiveAuthorization.model_validate_json(path.read_text())


def check_authorization(
    auth: LiveAuthorization,
    *,
    task: str,
    spec: Any,
    image_status: dict[str, dict[str, Any]],
    index: Any,
    representation_hash: str,
    sie_model: dict[str, Any],
    sie_budget: dict[str, float | int],
    llm_exposure_usd: float,
    artifact_root: Path,
) -> list[str]:
    """Every failed prerequisite, identity or budget check; an empty list means authorized."""
    failures: list[str] = []
    if auth.authorization_status != "approved":
        failures.append("authorization_status is not approved")
    if task != auth.task or task not in LIVE_TASKS:
        failures.append("task is not authorized for live execution")
    if PROVIDER_MODELS[auth.provider] != auth.model:
        failures.append("provider and model do not match an approved contract")
    if Path(auth.artifact_root) != artifact_root:
        failures.append("artifact_root differs from the configured CLI artifact directory")
    expected = {
        "repository": spec.repository,
        "revision": spec.revision,
        "workload_sha256": hashlib.sha256(spec.workload_source.encode()).hexdigest(),
    }
    failures += [f"{k} changed" for k, v in expected.items() if getattr(auth, k) != v]
    for purpose in ("verify", "profile"):
        status = image_status.get(purpose) or {}
        if status.get("original_image_id") != auth.original_image_id:
            failures.append(f"{purpose}: original image identity changed or absent")
        if not status.get("prepared_present"):
            failures.append(f"{purpose}: approved prepared image is absent (no preparation)")
        if status.get("prepared_key") != auth.prepared_images.get(purpose):
            failures.append(f"{purpose}: prepared image identity changed")
    manifest = getattr(index, "manifest", None)
    if index is None or manifest is None:
        failures.append("retrieval index unavailable")
    else:
        if index.id != auth.index_id or manifest.snapshot_id != auth.snapshot_id:
            failures.append("retrieval index or snapshot identity changed")
        if manifest.state != "ready" or manifest.embedded != manifest.chunks:
            failures.append("retrieval index is not completely embedded")
        if manifest.chunks != auth.chunks or manifest.model_key != auth.sie_model_key:
            failures.append("retrieval index embedding contract changed")
        if representation_hash != auth.representation_hashes_sha256:
            failures.append("approved source representations changed")
    if sie_model.get("model_key") != auth.sie_model_key:
        failures.append("SIE model contract changed (embedding revision or parameters)")
    if sie_model.get("reranking_revision") != auth.reranking_revision:
        failures.append("SIE reranker revision changed")
    tokens, usd = retrieval_reservation(auth.max_searches)
    if float(sie_budget["settled_plus_reserved_usd"]) + usd > auth.sie_cumulative_usd:
        failures.append("SIE spend reservation cannot fit the cumulative ceiling")
    if int(sie_budget["conservative_input_tokens"]) + tokens > auth.sie_token_limit:
        failures.append("SIE token reservation cannot fit the token limit")
    if int(sie_budget["http_attempts"]) + 2 * auth.max_searches * 3 > auth.sie_request_limit:
        failures.append("SIE request reservation cannot fit the request limit")
    if llm_exposure_usd + auth.llm_run_usd > auth.llm_cumulative_usd:
        failures.append("LLM run reservation cannot fit the cumulative ceiling")
    if auth.consumption_path(artifact_root).exists():
        failures.append("authorization already consumed")
    return failures


def consumption_record(
    auth: LiveAuthorization, *, sie_budget: dict[str, Any], llm_exposure_usd: float
) -> dict[str, Any]:
    tokens, usd = retrieval_reservation(auth.max_searches)
    return {
        "authorization_id": auth.authorization_id,
        "task": auth.task,
        "status": "consumed_before_dispatch",
        "consumed_at": datetime.now(UTC).isoformat(),
        "pid": os.getpid(),
        "pre_dispatch_sie_budget": sie_budget,
        "pre_dispatch_llm_exposure_usd": llm_exposure_usd,
        "max_retrieval_tokens": tokens,
        "max_retrieval_reservation_usd": usd,
        "llm_run_limit_usd": auth.llm_run_usd,
    }
