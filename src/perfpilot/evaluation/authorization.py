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

from pydantic import Field, field_validator, model_validator

from perfpilot.agents.model_contract import ModelContract, catalog_failures
from perfpilot.schemas.execution import Model
from perfpilot.schemas.retrieval import SIE_REQUEST_CEILING, SIE_TOKEN_CEILING, SIE_USD_CEILING

LIVE_TASKS = ("sympy__sympy-26063",)
PROVIDER_MODELS = {"openai": "gpt-6.2-sol", "gemini": "gemini-4-neon"}
# Superlinked models are approved one at a time through a ModelContract, not a fixed list.
CONTRACT_PROVIDERS = ("superlinked",)
# Operator-set ceiling on Superlinked account spend across both ledgers: SIE retrieval and
# indexing in the SIE store plus Superlinked generation in the LLM ledger.
SUPERLINKED_COMBINED_CEILING = 20.0
MAX_CONFIGURABLE_BUDGET_USD = 200.0
MAX_SEARCHES = 12
LLM_CUMULATIVE_CEILING = 20.0
LLM_RUN_CEILING = 10.0
SHA256 = re.compile(r"^(sha256:)?[0-9a-f]{64}$")


def cumulative_budget_ceiling(default: float = SUPERLINKED_COMBINED_CEILING) -> float:
    """Operator-configurable cumulative budget ceiling via PERFPILOT_CUMULATIVE_BUDGET_USD."""
    raw = os.environ.get("PERFPILOT_CUMULATIVE_BUDGET_USD", "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError("PERFPILOT_CUMULATIVE_BUDGET_USD must be a valid number") from None
    if not (1.0 <= value <= MAX_CONFIGURABLE_BUDGET_USD):
        raise ValueError(
            "PERFPILOT_CUMULATIVE_BUDGET_USD must be between $1 and "
            f"${MAX_CONFIGURABLE_BUDGET_USD:.0f}"
        )
    return value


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
    provider: Literal["openai", "gemini", "superlinked"]
    model: str
    reasoning: Literal["medium", "none", "low", "high", "xhigh", "max", "model_default"] = "medium"
    # M18: required for contract providers; binds model, reasoning, context and price basis.
    model_contract: ModelContract | None = None
    superlinked_combined_usd: float | None = Field(
        default=None, gt=0, le=SUPERLINKED_COMBINED_CEILING
    )
    # M18: new manifests re-measure the baseline so model comparisons share fresh evidence;
    # manifests written before M18 omit the field and keep their original behavior.
    fresh_baseline: bool = False
    # M19: the investigation policy this single run is approved for. Manifests written before
    # M19 omit it and keep the M18 behavior.
    investigation_policy: Literal["m18", "m19"] = "m18"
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

    @model_validator(mode="after")
    def known_model(self) -> LiveAuthorization:
        if self.provider in PROVIDER_MODELS:
            if self.model != PROVIDER_MODELS[self.provider] or self.reasoning != "medium":
                raise ValueError("Unsupported model contract")
            if self.model_contract is not None or self.superlinked_combined_usd is not None:
                raise ValueError("Model contracts apply only to contract providers")
            return self
        contract = self.model_contract
        if contract is None or self.superlinked_combined_usd is None:
            raise ValueError("Contract providers require a model contract and combined ceiling")
        if contract.provider != self.provider or contract.model != self.model:
            raise ValueError("Model contract does not match the provider and model")
        if contract.reasoning_label != self.reasoning:
            raise ValueError("Model contract reasoning does not match the manifest")
        if not self.fresh_baseline:
            raise ValueError("Contract-provider runs require a fresh baseline measurement")
        return self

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
    llm_catalog: dict[str, Any] | None = None,
    superlinked_llm_exposure_usd: float = 0.0,
) -> list[str]:
    """Every failed prerequisite, identity or budget check; an empty list means authorized."""
    failures: list[str] = []
    if auth.authorization_status != "approved":
        failures.append("authorization_status is not approved")
    if task != auth.task or task not in LIVE_TASKS:
        failures.append("task is not authorized for live execution")
    return failures + _identity_and_budget(
        auth,
        spec=spec,
        image_status=image_status,
        index=index,
        representation_hash=representation_hash,
        sie_model=sie_model,
        sie_budget=sie_budget,
        llm_exposure_usd=llm_exposure_usd,
        artifact_root=artifact_root,
        llm_catalog=llm_catalog,
        superlinked_llm_exposure_usd=superlinked_llm_exposure_usd,
    )


def _identity_and_budget(
    auth: LiveAuthorization,
    *,
    spec: Any,
    image_status: dict[str, dict[str, Any]],
    index: Any,
    representation_hash: str,
    sie_model: dict[str, Any],
    sie_budget: dict[str, float | int],
    llm_exposure_usd: float,
    artifact_root: Path,
    llm_catalog: dict[str, Any] | None = None,
    superlinked_llm_exposure_usd: float = 0.0,
) -> list[str]:
    """Checks shared by the M14 and the M15 custom live authorizations."""
    failures: list[str] = []
    if auth.provider in PROVIDER_MODELS:
        if PROVIDER_MODELS[auth.provider] != auth.model:
            failures.append("provider and model do not match an approved contract")
    else:
        failures += model_contract_failures(
            auth, llm_catalog, sie_budget, superlinked_llm_exposure_usd
        )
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


def model_contract_failures(
    auth: LiveAuthorization,
    catalog_entry: dict[str, Any] | None,
    sie_budget: dict[str, float | int],
    superlinked_llm_exposure_usd: float,
) -> list[str]:
    """Contract-provider checks: the live catalog still matches, and the combined
    Superlinked spend (retrieval plus generation, both ledgers) fits the combined ceiling."""
    contract = auth.model_contract
    if contract is None or auth.superlinked_combined_usd is None:
        return ["model contract missing"]
    failures = catalog_failures(contract, catalog_entry)
    _, retrieval_usd = retrieval_reservation(auth.max_searches)
    combined = (
        float(sie_budget["settled_plus_reserved_usd"])
        + superlinked_llm_exposure_usd
        + retrieval_usd
        + auth.llm_run_usd
    )
    if combined > auth.superlinked_combined_usd:
        failures.append("combined Superlinked reservation cannot fit the combined ceiling")
    return failures


def llm_exposure_by_provider(ledger: Path, provider: str) -> float:
    """Settled plus unresolved LLM exposure for one provider, read without writing."""
    if not ledger.is_file():
        return 0.0
    db = sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
        if "provider" not in columns:
            return 0.0
        value = db.execute(
            "SELECT coalesce(sum(coalesce(settled,reserved)),0) FROM attempts WHERE provider=?",
            (provider,),
        ).fetchone()[0]
    finally:
        db.close()
    return float(value)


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


# M15: operator-provided repositories. Separate kinds, so neither loader accepts the other.

CUSTOM_LIVE_KIND = "perfpilot_custom_live_authorization"
INDEX_KIND = "perfpilot_index_authorization"
TASK_ID = r"^[a-z0-9][a-z0-9._-]{2,63}$"
HEX64 = r"^[0-9a-f]{64}$"


def _bounded_file(path: Path) -> str:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 256 * 1024:
        raise ValueError(f"Authorization {path} must be a regular file of at most 256 KiB")
    return path.read_text()


class IndexAuthorization(Model):
    """Approval to transmit one exact set of missing source representations to SIE once."""

    schema_version: Literal[1] = 1
    kind: Literal["perfpilot_index_authorization"] = "perfpilot_index_authorization"
    authorization_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    authorization_status: Literal["pending_operator_approval", "approved"]
    approved_index_runs: Literal[1] = 1
    task: str = Field(pattern=TASK_ID)
    repository: str
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    config_sha256: str = Field(pattern=HEX64)
    spec_sha256: str = Field(pattern=HEX64)
    original_image_id: str
    snapshot_image_key: str = Field(pattern=HEX64)
    snapshot_id: str = Field(pattern=HEX64)
    snapshot_files: int = Field(ge=1)
    source_bytes: int = Field(ge=1)
    index_id: str = Field(pattern=HEX64)
    chunks: int = Field(ge=1)
    representation_hashes_sha256: str = Field(pattern=HEX64)
    missing_embeddings: int = Field(ge=1)
    missing_representations_sha256: str = Field(pattern=HEX64)
    sie_model_key: str = Field(pattern=HEX64)
    embedding_model: str
    embedding_revision: str
    conservative_input_tokens: int = Field(ge=1)
    minimum_requests: int = Field(ge=1)
    max_new_tokens: int = Field(ge=1, le=SIE_TOKEN_CEILING)
    max_new_usd: float = Field(gt=0, le=SIE_USD_CEILING)
    max_new_requests: int = Field(ge=1, le=SIE_REQUEST_CEILING)
    sie_cumulative_usd: float = Field(gt=0, le=SIE_USD_CEILING)
    sie_token_limit: int = Field(gt=0, le=SIE_TOKEN_CEILING)
    sie_request_limit: int = Field(gt=0, le=SIE_REQUEST_CEILING)
    artifact_root: str
    retrieval_store: str = ""
    prepared_at: str
    basis: dict[str, Any] = Field(default_factory=dict)

    @field_validator("original_image_id")
    @classmethod
    def image_digest(cls, value: str) -> str:
        if not SHA256.fullmatch(value):
            raise ValueError("Original image must be a pinned sha256 identity")
        return value

    def consumption_path(self, root: Path) -> Path:
        return root / "authorizations" / f"{self.authorization_id}.consumed.json"


def load_index_authorization(path: Path) -> IndexAuthorization:
    return IndexAuthorization.model_validate_json(_bounded_file(path))


def check_index_authorization(
    auth: IndexAuthorization,
    *,
    target: Any,
    snapshot_status: dict[str, Any],
    index: Any,
    representation_hash: str,
    missing_hash: str,
    coverage: dict[str, int],
    sie_model: dict[str, Any],
    sie_budget: dict[str, float | int],
    artifact_root: Path,
) -> list[str]:
    """Every failed identity or budget check for one index transmission; empty means go."""
    failures: list[str] = []
    if auth.authorization_status != "approved":
        failures.append("authorization_status is not approved")
    expected = {
        "task": target.id,
        "repository": target.spec.repository,
        "revision": target.spec.revision,
        "config_sha256": target.config_sha256,
        "spec_sha256": target.spec_sha256,
        "original_image_id": target.image_id,
    }
    failures += [f"{k} changed" for k, v in expected.items() if getattr(auth, k) != v]
    if Path(auth.artifact_root) != artifact_root:
        failures.append("artifact_root differs from the task artifact directory")
    if snapshot_status.get("original_image_id") != auth.original_image_id:
        failures.append("snapshot: original image identity changed or absent")
    if not snapshot_status.get("prepared_present"):
        failures.append("snapshot: prepared image is absent (no preparation)")
    if snapshot_status.get("prepared_key") != auth.snapshot_image_key:
        failures.append("snapshot: prepared image identity changed")
    manifest = getattr(index, "manifest", None)
    if index is None or manifest is None:
        failures.append("retrieval index unavailable")
    else:
        if index.id != auth.index_id or manifest.snapshot_id != auth.snapshot_id:
            failures.append("retrieval index or snapshot identity changed")
        if manifest.chunks != auth.chunks or len(index.chunks) != auth.chunks:
            failures.append("retrieval index chunk count changed")
        if manifest.model_key not in {None, auth.sie_model_key}:
            failures.append("retrieval index uses a different embedding contract")
        if representation_hash != auth.representation_hashes_sha256:
            failures.append("source representations changed")
        if (
            coverage.get("cache_misses") != auth.missing_embeddings
            or missing_hash != auth.missing_representations_sha256
            or coverage.get("conservative_input_tokens") != auth.conservative_input_tokens
        ):
            failures.append("the missing embedding set changed")
    if sie_model.get("model_key") != auth.sie_model_key:
        failures.append("SIE model contract changed (embedding revision or parameters)")
    if sie_model.get("embedding_revision") != auth.embedding_revision:
        failures.append("SIE embedding revision changed")
    batches = -(-int(coverage.get("cache_misses", 0)) // target.retrieval.batch_size)
    if auth.minimum_requests != batches or auth.max_new_requests < 2 * batches:
        failures.append("approved request count does not match the missing batches")
    tokens, usd = encode_reservation(auth.conservative_input_tokens, auth.minimum_requests)
    if auth.max_new_tokens < tokens or auth.max_new_usd < usd:
        failures.append("approved limits are below the conservative encoding reservation")
    if float(sie_budget["settled_plus_reserved_usd"]) + auth.max_new_usd > auth.sie_cumulative_usd:
        failures.append("SIE spend reservation cannot fit the cumulative ceiling")
    if int(sie_budget["conservative_input_tokens"]) + auth.max_new_tokens > auth.sie_token_limit:
        failures.append("SIE token reservation cannot fit the token limit")
    if int(sie_budget["http_attempts"]) + auth.max_new_requests > auth.sie_request_limit:
        failures.append("SIE request reservation cannot fit the request limit")
    if auth.consumption_path(artifact_root).exists():
        failures.append("authorization already consumed")
    return failures


class CustomLiveAuthorization(LiveAuthorization):
    """One cache-only live investigation of an operator repository (M15)."""

    kind: Literal["perfpilot_custom_live_authorization"] = "perfpilot_custom_live_authorization"  # type: ignore[assignment]
    task: str = Field(pattern=TASK_ID)  # type: ignore[assignment]
    config_sha256: str = Field(pattern=HEX64)
    spec_sha256: str = Field(pattern=HEX64)
    image_reference: str
    retrieval_roots: list[str]
    retrieval_store: str = ""
    # Re-measure the baseline at the start of the run instead of reusing a cached one.
    fresh_baseline: Literal[True] = True


def load_custom_authorization(path: Path) -> CustomLiveAuthorization:
    return CustomLiveAuthorization.model_validate_json(_bounded_file(path))


def check_custom_authorization(
    auth: CustomLiveAuthorization,
    *,
    target: Any,
    image_status: dict[str, dict[str, Any]],
    index: Any,
    representation_hash: str,
    sie_model: dict[str, Any],
    sie_budget: dict[str, float | int],
    llm_exposure_usd: float,
    artifact_root: Path,
    llm_catalog: dict[str, Any] | None = None,
    superlinked_llm_exposure_usd: float = 0.0,
) -> list[str]:
    """The M14 identity and budget checks plus the custom configuration binding."""
    failures: list[str] = []
    if auth.authorization_status != "approved":
        failures.append("authorization_status is not approved")
    if auth.task != target.id or auth.task in LIVE_TASKS:
        failures.append("task does not match the operator configuration")
    expected = {
        "config_sha256": target.config_sha256,
        "spec_sha256": target.spec_sha256,
        "image_reference": target.image_reference,
        "original_image_id": target.image_id,
        "retrieval_roots": list(target.retrieval.source_roots),
    }
    failures += [f"{k} changed" for k, v in expected.items() if getattr(auth, k) != v]
    return failures + _identity_and_budget(
        auth,
        spec=target.spec,
        image_status=image_status,
        index=index,
        representation_hash=representation_hash,
        sie_model=sie_model,
        sie_budget=sie_budget,
        llm_exposure_usd=llm_exposure_usd,
        artifact_root=artifact_root,
        llm_catalog=llm_catalog,
        superlinked_llm_exposure_usd=superlinked_llm_exposure_usd,
    )
