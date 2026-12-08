"""Operator-approved model contracts for Superlinked (SIE Serverless) generation.

A contract pins one catalog model and everything that decides its behavior and cost: the
reasoning setting for tool rounds and for structured answers, the context and output allowance,
the per-request timeout, and the price basis. Prices are either the published Serverless list
price or an explicit operator-declared ceiling for models without a published price; an unknown
price is never treated as zero. The contract also binds a digest of the model's catalog entry,
so any catalog change (capabilities, routing, partner, context, revision) invalidates approval.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from perfpilot.schemas.execution import Model

SUPERLINKED_URL = "https://api.superlinked.com"
REASONING_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
# Catalog fields that define the model contract; volatile load and queue state is excluded.
CONTRACT_FIELDS = (
    "name",
    "revision",
    "context_length",
    "max_output_tokens",
    "capabilities",
    "routing",
    "partner",
    "inputs",
    "outputs",
)
CREDIT_USD = 0.00001  # one Superlinked credit
MAX_CONTRACT_BYTES = 16 * 1024


def _canonical(value: Any) -> Any:
    """Catalog string lists are sets (``inputs`` was observed reordering between reads)."""
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        items = [_canonical(item) for item in value]
        return sorted(items) if all(isinstance(item, str) for item in items) else items
    return value


def catalog_digest(entry: dict[str, Any]) -> str:
    """Canonical digest of a catalog entry's contract fields."""
    contract = {key: _canonical(entry.get(key)) for key in CONTRACT_FIELDS}
    text = json.dumps(contract, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


class ModelContract(Model):
    schema_version: Literal[1] = 1
    provider: Literal["superlinked"] = "superlinked"
    model: str = Field(min_length=3, max_length=200, pattern=r"^[A-Za-z0-9._/:-]+$")
    # Sent as reasoning_effort on tool rounds; None means the model's own default applies.
    reasoning_effort: Literal["none", "low", "medium", "high", "xhigh", "max"] | None = None
    # Sent on the final structured request; None omits the field (the catalog's
    # grammar_effort then applies).
    structured_reasoning_effort: Literal["none", "low", "medium", "high", "xhigh", "max"] | None = (
        None
    )
    min_context_tokens: int = Field(default=131_072, ge=32_768, le=2_000_000)
    max_output_tokens: int = Field(default=16_384, ge=1_024, le=32_768)
    # Relay models can need more than 90 s for long reasoning; Superlinked recommends at least
    # 150 s per attempt. Longer timeouts keep their reservation unresolved if they expire.
    request_timeout_seconds: Literal[90, 150, 180] = 90
    price_basis: Literal["published", "operator_ceiling"]
    input_usd_per_million: float = Field(gt=0, le=100, allow_inf_nan=False)
    output_usd_per_million: float = Field(gt=0, le=400, allow_inf_nan=False)
    price_source: str = Field(min_length=3, max_length=300)
    catalog_digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def coherent(self) -> ModelContract:
        if self.price_basis == "operator_ceiling" and "ceiling" not in self.price_source.lower():
            raise ValueError("An operator ceiling price must say so in price_source")
        return self

    @property
    def reasoning_label(self) -> str:
        return self.reasoning_effort or "model_default"

    def reservation_usd(self, input_bytes: int) -> float:
        """Conservative cost of one request: bytes as tokens, plus a full output allowance."""
        return (
            (input_bytes + 4096) * self.input_usd_per_million
            + self.max_output_tokens * self.output_usd_per_million
        ) / 1_000_000

    def usage_usd(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (
            prompt_tokens * self.input_usd_per_million
            + completion_tokens * self.output_usd_per_million
        ) / 1_000_000


def load_contract(path: Path) -> ModelContract:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_CONTRACT_BYTES:
        raise ValueError(f"Model contract {path} must be a regular file of at most 16 KiB")
    return ModelContract.model_validate_json(path.read_text())


def catalog_failures(contract: ModelContract, entry: dict[str, Any] | None) -> list[str]:
    """Every way the live catalog entry fails the approved contract; empty means usable."""
    if entry is None:
        return [f"model {contract.model} is not in the authenticated catalog"]
    failures = []
    if entry.get("name") != contract.model:
        failures.append("catalog entry name differs from the contract model")
    if catalog_digest(entry) != contract.catalog_digest:
        failures.append("catalog contract changed (capabilities, routing, context or revision)")
    capabilities = entry.get("capabilities") or {}
    if capabilities.get("tools") is not True:
        failures.append("model does not support tool calling")
    if "json_schema" not in (capabilities.get("grammar") or []):
        failures.append("model does not support json_schema structured output")
    efforts = (capabilities.get("reasoning") or {}).get("effort") or []
    for effort in (contract.reasoning_effort, contract.structured_reasoning_effort):
        if effort is not None and effort not in efforts:
            failures.append(f"reasoning_effort {effort!r} is not supported by the model")
    if (entry.get("context_length") or 0) < contract.min_context_tokens:
        failures.append("model context is smaller than the contract allowance")
    if (entry.get("max_output_tokens") or 0) < contract.max_output_tokens:
        failures.append("model output limit is smaller than the contract allowance")
    if entry.get("state") == "failed":
        failures.append("model is in a failed state")
    return failures


async def fetch_catalog_entry(base_url: str, key: str, model: str) -> dict[str, Any] | None:
    """Free, documented catalog read (GET /v1/models); no inference and no ledger write."""
    import httpx

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            base_url.rstrip("/") + "/v1/models",
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        )
    response.raise_for_status()
    for entry in response.json().get("models", []):
        if entry.get("name") == model:
            return dict(entry)
    return None
