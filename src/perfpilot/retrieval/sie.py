"""Host-only SIE adapter, explicit content approval and durable per-attempt budgeting.

The only private SDK adaptation is _post: the SDK exposes no public per-attempt
budget hook. Pin 0.11.5 and exercise this boundary with the real SDK and fake HTTP.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import os
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
from aiohttp import ClientError
from numpy.typing import NDArray
from sie_sdk import SIEAsyncClient  # type: ignore[import-untyped]
from sie_sdk.client._shared import (  # type: ignore[import-untyped]
    parse_request_metadata,
    parse_terminal_msgpack_object,
)

from perfpilot.retrieval.snapshot import digest
from perfpilot.retrieval.storage import BudgetExhausted, Store, normalize
from perfpilot.schemas.retrieval import InferenceConfig

INSTRUCTION = (
    "Retrieve Python source code that implements the described behavior "
    "or supports the named functions."
)
EMBED = "Qwen/Qwen3-Embedding-4B"
RERANK = "Qwen/Qwen3-Reranker-4B"


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def model_contract(
    models: list[dict[str, Any]], config: InferenceConfig, base_url: str
) -> tuple[dict[str, Any], str]:
    """Validate the listed SIE models and derive the embedding cache identity."""
    selected = {
        m["name"]: m
        for m in models
        if m.get("name") in {config.embedding_model, config.reranking_model}
    }
    if len(selected) != 2:
        raise ValueError("Required SIE models unavailable")
    embedding = selected[config.embedding_model]
    dimension = embedding.get("dims", {}).get("dense")
    if dimension != config.dimension or "dense" not in embedding.get("outputs", []):
        raise ValueError("Unexpected embedding model contract")
    if "score" not in selected[config.reranking_model].get("outputs", []):
        raise ValueError("Reranker unavailable")
    if any(
        not m.get("revision") or (m.get("max_sequence_length") or 0) < 8192
        for m in selected.values()
    ):
        raise ValueError("Missing model revision or insufficient context")
    key = digest(
        [
            base_url,
            config.embedding_model,
            embedding["revision"],
            config.dimension,
            "default",
            INSTRUCTION,
            "representation-v1",
            "float32",
        ]
    )
    return selected, key


async def model_metadata(
    base_url: str, key: str, config: InferenceConfig | None = None
) -> dict[str, Any]:
    """Documented model listing (GET /v1/models): no inference, reservation or store write."""
    cfg = config or InferenceConfig()
    client = SIEAsyncClient(base_url, api_key=key, timeout_s=30)
    try:
        models = await client.list_models()
    finally:
        await client.close()
    selected, model_key = model_contract(models, cfg, base_url)
    return {
        "model_key": model_key,
        "embedding_model": cfg.embedding_model,
        "embedding_revision": selected[cfg.embedding_model]["revision"],
        "reranking_model": cfg.reranking_model,
        "reranking_revision": selected[cfg.reranking_model]["revision"],
        "dimension": cfg.dimension,
    }


def credentials(path: Path | None = None) -> tuple[str, str]:
    values = {}
    if path is not None:
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if k.strip() in {
                    "SUPERLINKED_API_URL",
                    "SUPERLINKED_API_KEY",
                    "SIE_API_KEY",
                    "SIE_BASE_URL",
                }:
                    values[k.strip()] = v.strip().strip('"').strip("'")
    values.update(
        {
            k: v
            for k, v in os.environ.items()
            if k in {"SUPERLINKED_API_URL", "SUPERLINKED_API_KEY", "SIE_API_KEY", "SIE_BASE_URL"}
        }
    )
    url = values.get(
        "SIE_BASE_URL", values.get("SUPERLINKED_API_URL", "https://api.superlinked.com")
    )
    key = values.get("SIE_API_KEY", values.get("SUPERLINKED_API_KEY", ""))
    if not key or url.rstrip("/") != "https://api.superlinked.com":
        raise ValueError("Live M4 requires the approved SIE endpoint and host credential")
    return url, key


@dataclass
class RequestScope:
    kind: str
    model: str
    tokens: int
    price: float
    attempts: int = 0


_scope: contextvars.ContextVar[RequestScope | None] = contextvars.ContextVar(
    "sie_request", default=None
)


class BudgetedClient(SIEAsyncClient):
    def __init__(
        self,
        store: Store,
        base_url: str,
        key: str,
        concurrency: int = 2,
        config: InferenceConfig | None = None,
        **kwargs: Any,
    ) -> None:
        cfg = config or InferenceConfig()
        super().__init__(
            base_url,
            api_key=key,
            timeout_s=cfg.attempt_timeout,
            max_concurrency=concurrency,
            **kwargs,
        )
        self.store = store
        self.ceiling = cfg.ceiling_usd
        self.request_limit = cfg.request_limit
        self.token_limit = cfg.token_limit
        self.max_attempts = cfg.attempts

    async def _post(self, url: str, **kwargs: Any) -> Any:
        # The SDK retries admission failures itself but does not retry gateway 502s.
        # Every physical attempt has its own reservation; uncertain charges remain held.
        while True:
            try:
                response = await self._attempt(url, **kwargs)
            except (ClientError, TimeoutError, OSError):
                scope = _scope.get()
                if scope is None or scope.attempts >= self.max_attempts:
                    raise
                await asyncio.sleep(min(scope.attempts, 2))
                continue
            scope = _scope.get()
            if (
                response.status_code not in {502, 504}
                or scope is None
                or scope.attempts >= self.max_attempts
            ):
                return response
            await asyncio.sleep(min(scope.attempts, 2))

    async def _attempt(self, url: str, **kwargs: Any) -> Any:
        scope = _scope.get()
        if scope is None:
            raise ValueError("Inference requires a budgeted request scope")
        if scope.attempts >= self.max_attempts:
            raise ValueError("SIE retry limit reached")
        scope.attempts += 1
        reservation = scope.tokens * scope.price / 1_000_000 + 0.00001
        request = self.store.reserve(
            scope.kind,
            scope.model,
            reservation,
            scope.tokens,
            self.ceiling,
            self.request_limit,
            self.token_limit,
        )
        start = time.monotonic()
        try:
            response = await super()._post(url, **kwargs)
        except BaseException as error:
            self.store.settle(
                request,
                None,
                "ambiguous",
                {"latency": time.monotonic() - start, "error_type": type(error).__name__},
            )
            raise
        # Read request-scoped billing headers once, not once per encoded item.
        body = None
        if response.status_code < 400 and getattr(response, "content", None):
            body = parse_terminal_msgpack_object(response, owner="budget")
        metadata = dict(parse_request_metadata(response.headers, body) or {})
        amount = None
        credit = metadata.get("credits_debited_decimal", metadata.get("credits_debited"))
        if credit is not None:
            amount = float(Decimal(str(credit)) * Decimal("0.00001"))
        error_code = response.headers.get("x-sie-error-code", "")
        if amount is None and response.status_code in {400, 401, 402, 403, 404, 413, 422, 429}:
            amount = 0.0  # documented pre-admission refusal, no inference performed
        self.store.settle(
            request,
            amount,
            "response",
            {
                "http_status": response.status_code,
                "error_code": error_code,
                "latency": time.monotonic() - start,
                "request": metadata,
                "provider_limits": {
                    k: response.headers.get(k)
                    for k in ["x-sie-ratelimit-rps", "x-sie-ratelimit-concurrency"]
                },
            },
        )
        if amount is not None and amount > reservation:
            raise ValueError("Provider charge exceeded conservative reservation; stop live work")
        return response


class SIEProvider:
    def __init__(
        self,
        store: Store,
        base_url: str,
        key: str,
        embedding_model: str = EMBED,
        reranking_model: str = RERANK,
        concurrency: int = 2,
        config: InferenceConfig | None = None,
    ) -> None:
        self.config = config or InferenceConfig(
            embedding_model=embedding_model, reranking_model=reranking_model
        )
        self.max_attempts = self.config.attempts
        self.store = store
        self.client = BudgetedClient(
            store, base_url, key, concurrency=concurrency, config=self.config
        )
        self.base_url = base_url
        self.embedding_model = self.config.embedding_model
        self.reranking_model = self.config.reranking_model
        self.dimension = self.config.dimension
        self.model_key = ""
        self.catalog: dict[str, Any] = {}
        self.documents: set[str] = set()
        self.queries: set[str] = set()
        self.query_cache: dict[str, NDArray[np.float32]] = {}

    def approve(self, documents: list[str], queries: list[str]) -> None:
        """Operator-only approval of exact public text; not an agent tool."""
        self.documents.update(text_hash(t) for t in documents)
        self.queries.update(text_hash(t) for t in queries)

    async def preflight(self) -> dict[str, Any]:
        models = await self.client.list_models()
        selected, self.model_key = model_contract(models, self.config, self.base_url)
        self.catalog = selected
        self.store.trace(
            "model_preflight",
            {
                "models": selected,
                "prices_usd_per_million_tokens": {
                    self.embedding_model: self.config.embedding_price_per_million,
                    self.reranking_model: self.config.reranking_price_per_million,
                },
            },
        )
        return selected

    def cache_key(self, text: str) -> str:
        if not self.model_key:
            raise ValueError("SIE preflight required")
        return digest([self.model_key, text])

    async def encode(
        self, items: list[tuple[str, str]], query: bool = False
    ) -> dict[str, NDArray[np.float32]]:
        if not items:
            return {}
        allowed = self.queries if query else self.documents
        if any(text_hash(text) not in allowed for _, text in items):
            raise ValueError("Unapproved source transmission")
        if len({i for i, _ in items}) != len(items):
            raise ValueError("Duplicate item IDs")
        if any(len(t.encode()) > 8192 for _, t in items):
            raise ValueError("SIE input bound exceeded")
        scope = RequestScope(
            "query" if query else "encode",
            self.embedding_model,
            sum(len(t.encode()) + 256 for _, t in items),
            self.config.embedding_price_per_million,
        )
        token = _scope.set(scope)
        start = time.monotonic()
        try:
            async with asyncio.timeout(self.config.operation_timeout):
                result = await self.client.encode(
                    self.embedding_model,
                    [{"id": i, "text": t} for i, t in items],
                    output_types=["dense"],
                    output_dtype="float32",
                    is_query=query,
                    instruction=INSTRUCTION if query else None,
                    provision_timeout_s=self.config.operation_timeout,
                    max_oom_retries=0,
                    wait_for_capacity=False,
                )
            if len(result) != len(items) or {r.get("id") for r in result} != {i for i, _ in items}:
                raise ValueError("Embedding response identity mismatch")
            output = {}
            for row in result:
                if row.get("model", self.embedding_model) != self.embedding_model:
                    raise ValueError("Embedding model mismatch")
                output[str(row["id"])] = normalize(row.get("dense"), self.dimension)
            self.store.trace(
                "encode",
                {
                    "ids": [i for i, _ in items],
                    "query": query,
                    "model": self.embedding_model,
                    "latency": time.monotonic() - start,
                    "attempts": scope.attempts,
                },
            )
            return output
        except BudgetExhausted:
            raise
        except Exception as error:
            raise RuntimeError("SIE operation failed: " + type(error).__name__) from None
        finally:
            _scope.reset(token)

    async def query(self, text: str) -> NDArray[np.float32]:
        key = self.cache_key(text)
        if key not in self.query_cache:
            self.query_cache[key] = (await self.encode([(key, text)], query=True))[key]
        return self.query_cache[key]

    async def score(self, query: str, items: list[tuple[str, str]]) -> dict[str, float]:
        if text_hash(query) not in self.queries or any(
            text_hash(t) not in self.documents for _, t in items
        ):
            raise ValueError("Unapproved reranking transmission")
        if len({i for i, _ in items}) != len(items):
            raise ValueError("Duplicate score IDs")
        if not items or len(query.encode()) > 8192 or any(len(t.encode()) > 8192 for _, t in items):
            raise ValueError("SIE input bound exceeded")
        scope = RequestScope(
            "score",
            self.reranking_model,
            sum(len(t.encode()) + len(query.encode()) + 512 for _, t in items),
            self.config.reranking_price_per_million,
        )
        token = _scope.set(scope)
        start = time.monotonic()
        try:
            async with asyncio.timeout(self.config.operation_timeout):
                response = await self.client.score(
                    self.reranking_model,
                    {"id": text_hash(query), "text": query},
                    [{"id": i, "text": t} for i, t in items],
                    instruction=INSTRUCTION,
                    provision_timeout_s=self.config.operation_timeout,
                    max_oom_retries=0,
                    wait_for_capacity=False,
                )
            result = validate_scores(response, [i for i, _ in items], self.reranking_model)
            if response.get("query_id", text_hash(query)) != text_hash(query):
                raise ValueError("Reranker query identity mismatch")
            self.store.trace(
                "score",
                {
                    "query": query,
                    "ids": [i for i, _ in items],
                    "scores": result,
                    "model": self.reranking_model,
                    "latency": time.monotonic() - start,
                    "attempts": scope.attempts,
                },
            )
            return result
        except BudgetExhausted:
            raise
        except Exception as error:
            raise RuntimeError("SIE operation failed: " + type(error).__name__) from None
        finally:
            _scope.reset(token)

    async def close(self) -> None:
        await self.client.close()


def validate_scores(response: dict[str, Any], ids: list[str], model: str) -> dict[str, float]:
    rows = response.get("scores", [])
    if (
        response.get("model") != model
        or len(rows) != len(ids)
        or {r.get("item_id") for r in rows} != set(ids)
        or {r.get("rank") for r in rows} != set(range(len(ids)))
        or any(type(r.get("rank")) is not int for r in rows)
    ):
        raise ValueError("Reranker response identity/rank mismatch")
    scores = {}
    previous = float("inf")
    for row in sorted(rows, key=lambda r: r["rank"]):
        score = row.get("score")
        if (
            isinstance(score, bool)
            or not isinstance(score, (float, int))
            or not np.isfinite(score)
            or score > previous
        ):
            raise ValueError("Invalid reranker score ordering")
        previous = score
        scores[row["item_id"]] = float(score)
    return scores
