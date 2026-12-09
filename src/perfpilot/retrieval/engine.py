"""Baseline retrieval orchestration; local heavy work leases, external waits do not."""

from __future__ import annotations

import asyncio
import math
import time
from bisect import bisect_right
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from perfpilot.benchmarking.storage import MeasurementLease
from perfpilot.retrieval.chunking import (
    VERSION,
    chunk_snapshot,
    distribution,
    line_starts,
    lookup,
)
from perfpilot.retrieval.search import BM25, dense_search, fuse
from perfpilot.retrieval.snapshot import (
    acquire_snapshot,
    digest,
    validate_profile,
    validate_snapshot,
)
from perfpilot.retrieval.storage import Store
from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.profiling import ProfileResult
from perfpilot.schemas.retrieval import (
    CodeChunk,
    IndexManifest,
    InvestigationContext,
    RetrievalConfig,
    SearchResult,
    SourceSnapshot,
)


class CacheMiss(ValueError):
    """Cache-only indexing found chunks without an exact cached embedding."""

    def __init__(self, missing: int, total: int) -> None:
        super().__init__(
            f"{missing} of {total} chunks have no cached embedding for this exact contract; "
            "cache-only indexing refuses to generate embeddings"
        )
        self.missing = missing
        self.total = total


class Provider(Protocol):
    dimension: int
    model_key: str
    embedding_model: str
    reranking_model: str

    def cache_key(self, text: str) -> str: ...
    async def encode(
        self, items: list[tuple[str, str]], query: bool = False
    ) -> dict[str, NDArray[np.float32]]: ...
    async def query(self, text: str) -> NDArray[np.float32]: ...
    async def score(self, query: str, items: list[tuple[str, str]]) -> dict[str, float]: ...


class RetrievalIndex:
    def __init__(self, store: Store, identifier: str, config: RetrievalConfig) -> None:
        self.store = store
        self.id = identifier
        self.config = config
        self.manifest = store.manifest(identifier)
        self.snapshot = store.snapshot(self.manifest.snapshot_id)
        self.chunks = store.chunks(identifier)
        self.by_id = {c.id: c for c in self.chunks}
        if len(self.chunks) != self.manifest.chunks:
            raise ValueError("Incomplete chunk index")
        self.bm25 = BM25(self.chunks, config)
        self._vectors: list[tuple[str, NDArray[np.float32]]] | None = None

    def lookup(self, **kwargs: Any) -> list[CodeChunk]:
        return lookup(self.chunks, **kwargs)

    def embedding_preflight(self, provider: Provider) -> dict[str, int]:
        """Count exact-contract cache reuse before approving any source transmission."""
        if not provider.model_key:
            raise ValueError("Model preflight required")
        hits = 0
        misses = 0
        conservative_tokens = 0
        for chunk in self.chunks:
            representation = chunk.representation()
            key = provider.cache_key(representation)
            if self.store.has_cached(key, provider.model_key, provider.dimension):
                hits += 1
            else:
                misses += 1
                conservative_tokens += len(representation.encode()) + 256
        return {
            "chunks": len(self.chunks),
            "cache_hits": hits,
            "cache_misses": misses,
            "conservative_input_tokens": conservative_tokens,
            "minimum_requests": math.ceil(misses / self.config.batch_size),
        }

    def cache_coverage(self, model_key: str, dimension: int) -> dict[str, int]:
        """Exact cache identity coverage for a model contract, without any provider."""
        hits = misses = tokens = 0
        for chunk in self.chunks:
            text = chunk.representation()
            if self.store.has_cached(digest([model_key, text]), model_key, dimension):
                hits += 1
            else:
                misses += 1
                tokens += len(text.encode()) + 256
        return {
            "chunks": len(self.chunks),
            "cache_hits": hits,
            "cache_misses": misses,
            "conservative_input_tokens": tokens,
        }

    async def link_from_cache(self, model_key: str, dimension: int) -> IndexManifest:
        """Strict cache-only indexing: link existing vectors, never request embeddings.

        Fails closed, without changing the index, if any chunk lacks a cached vector with the
        exact same model contract and representation.
        """
        manifest = self.store.manifest(self.id)
        if manifest.model_key not in {None, model_key}:
            raise ValueError("Index uses a different embedding contract")
        start = time.monotonic()
        async with MeasurementLease():
            entries = []
            missing = 0
            for chunk in self.chunks:
                key = digest([model_key, chunk.representation()])
                if self.store.has_cached(key, model_key, dimension):
                    entries.append((chunk.id, key))
                else:
                    missing += 1
            if missing:
                raise CacheMiss(missing, len(self.chunks))
            linked = self.store.linked(self.id)
            pending = [entry for entry in entries if entry[0] not in linked]
            for offset in range(0, len(pending), 512):
                self.store.link_cached(self.id, pending[offset : offset + 512])
            manifest.model_key = model_key
            manifest.dimension = dimension
            manifest.embedded = len(self.store.linked(self.id))
            manifest.error = None
            manifest.state = "ready" if manifest.embedded == manifest.chunks else "resumable"
            manifest.durations["cache_link_seconds"] = time.monotonic() - start
            self.store.update(manifest)
            self.store.trace(
                "indexing",
                {
                    "index": self.id,
                    "mode": "cache_only",
                    "state": manifest.state,
                    "cache_hits": len(entries),
                    "new_embeddings": 0,
                    "embedded": manifest.embedded,
                    "seconds": time.monotonic() - start,
                },
            )
        self.manifest = manifest
        self._vectors = None
        return manifest

    async def embed(
        self, provider: Provider, selected: list[CodeChunk] | None = None
    ) -> IndexManifest:
        if not provider.model_key:
            raise ValueError("Model preflight required")
        manifest = self.store.manifest(self.id)
        if manifest.model_key not in {None, provider.model_key}:
            raise ValueError("Index uses a different embedding contract")
        manifest.model_key = provider.model_key
        manifest.dimension = provider.dimension
        manifest.state = "embedding"
        manifest.error = None
        self.store.update(manifest)
        start = time.monotonic()
        cache_hits = 0
        new = 0
        missing = []
        queue = asyncio.Queue[list[CodeChunk]]()
        failed = False

        async def prepare() -> None:
            nonlocal cache_hits
            linked = self.store.linked(self.id)
            cached_links: list[tuple[str, str]] = []
            async with MeasurementLease():
                for chunk in selected if selected is not None else self.chunks:
                    key = provider.cache_key(chunk.representation())
                    if not self.store.has_cached(key, provider.model_key, provider.dimension):
                        missing.append(chunk)
                    else:
                        if chunk.id not in linked:
                            cached_links.append((chunk.id, key))
                            if len(cached_links) >= 512:
                                self.store.link_cached(self.id, cached_links)
                                cached_links.clear()
                        cache_hits += 1
                if cached_links:
                    self.store.link_cached(self.id, cached_links)
            for a in range(0, len(missing), self.config.batch_size):
                queue.put_nowait(missing[a : a + self.config.batch_size])

        async def worker() -> None:
            nonlocal new, failed
            while not queue.empty() and not failed:
                try:
                    batch = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                before = time.monotonic()
                try:
                    result = await provider.encode([(c.id, c.representation()) for c in batch])
                    if set(result) != {c.id for c in batch}:
                        raise ValueError("Embedding batch identity mismatch")

                    async def persist() -> None:
                        nonlocal new
                        async with MeasurementLease():
                            self.store.save_vectors(
                                self.id,
                                [
                                    (c.id, provider.cache_key(c.representation()), result[c.id])
                                    for c in batch
                                ],
                                provider.model_key,
                                provider.dimension,
                            )
                            new += len(batch)
                            self.store.trace(
                                "embedding_batch",
                                {
                                    "index": self.id,
                                    "chunks": len(batch),
                                    "seconds": time.monotonic() - before,
                                },
                            )

                    saving = asyncio.create_task(persist())
                    try:
                        await asyncio.shield(saving)
                    except asyncio.CancelledError:
                        # Completed paid responses survive cancellation while waiting for
                        # the measurement lease. Final persistence can extend cleanup time.
                        await saving
                        raise
                except BaseException:
                    failed = True
                    raise

        tasks = []
        cancelled = False
        try:
            async with asyncio.timeout(self.config.indexing_timeout):
                await prepare()
                tasks = [asyncio.create_task(worker()) for _ in range(self.config.concurrency)]
                outcomes = await asyncio.gather(*tasks, return_exceptions=True)
                for outcome in outcomes:
                    if isinstance(outcome, BaseException):
                        raise outcome
        except asyncio.CancelledError:
            cancelled = True
            manifest.error = "Indexing cancelled; resume completed batches"
        except Exception as error:
            manifest.error = type(error).__name__ + ": " + str(error)[:300]
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            manifest.embedded = len(self.store.linked(self.id))
            manifest.state = (
                "ready"
                if manifest.embedded == manifest.chunks and manifest.error is None
                else "resumable"
            )
            manifest.durations["last_embedding_seconds"] = time.monotonic() - start
            manifest.durations["total_embedding_seconds"] = (
                manifest.durations.get("total_embedding_seconds", 0) + time.monotonic() - start
            )
            self.store.update(manifest)
            self.manifest = manifest
            self._vectors = None
            self.store.trace(
                "indexing",
                {
                    "index": self.id,
                    "state": manifest.state,
                    "cache_hits": cache_hits,
                    "new_embeddings": new,
                    "embedded": manifest.embedded,
                    "error": manifest.error,
                    "seconds": time.monotonic() - start,
                },
            )
        if cancelled:
            raise asyncio.CancelledError
        return manifest

    async def search(
        self,
        query: str,
        provider: Provider | None = None,
        *,
        method: str = "reranked",
        limit: int | None = None,
        exclude: set[str] | None = None,
    ) -> SearchResult:
        if method not in {"bm25", "dense", "hybrid", "reranked"}:
            raise ValueError("Unknown retrieval method")
        if not query.strip() or len(query.encode()) > 8192:
            raise ValueError("Query is empty or oversized")
        limit = limit or self.config.discovery_results
        if not 1 <= limit <= 100:
            raise ValueError("Invalid result limit")
        exclude = exclude or set()
        start = time.monotonic()
        latency = {}
        failures = []
        status = "complete"
        actual = method
        async with MeasurementLease():
            before = time.monotonic()
            lexical = self.bm25.search(query, exclude, max(limit, self.config.lexical_depth))
            latency["lexical_seconds"] = time.monotonic() - before
        hits = lexical
        models = {}
        if method != "bm25":
            try:
                self.manifest = self.store.manifest(self.id)
                if (
                    provider is None
                    or self.manifest.state != "ready"
                    or self.manifest.model_key != provider.model_key
                ):
                    raise ValueError("Compatible complete dense index unavailable")
                before = time.monotonic()
                vector = await provider.query(query)
                latency["query_encoding_seconds"] = time.monotonic() - before
                async with MeasurementLease():
                    before = time.monotonic()
                    if self._vectors is None:
                        self._vectors = self.store.vectors(
                            self.id, provider.model_key, provider.dimension
                        )
                    if len(self._vectors) != len(self.chunks):
                        raise ValueError("Incomplete dense index")
                    dense = dense_search(
                        self.by_id,
                        self._vectors,
                        vector,
                        exclude,
                        max(limit, self.config.dense_depth),
                    )
                    hits = (
                        dense
                        if method == "dense"
                        else fuse(lexical, dense, self.config.rrf_constant)
                    )
                    latency["dense_fusion_seconds"] = time.monotonic() - before
                models["embedding"] = provider.embedding_model
            except Exception as error:
                status = "lexical_fallback"
                actual = "bm25"
                failures.append(type(error).__name__ + ": " + str(error)[:300])
                hits = lexical
        if method == "reranked" and actual != "bm25":
            try:
                assert provider is not None
                pool = hits[: max(limit, self.config.rerank_pool)]
                before = time.monotonic()
                scores = await provider.score(
                    query, [(h.chunk.id, h.chunk.representation()) for h in pool]
                )
                if set(scores) != {h.chunk.id for h in pool} or any(
                    not math.isfinite(s) for s in scores.values()
                ):
                    raise ValueError("Invalid reranking scores")
                hits = sorted(pool, key=lambda h: (-scores[h.chunk.id], h.chunk.id))
                for rank, hit in enumerate(hits, 1):
                    hit.reranked_rank = rank
                    hit.reranker_score = scores[hit.chunk.id]
                latency["reranking_seconds"] = time.monotonic() - before
                models["reranking"] = provider.reranking_model
            except Exception as error:
                status = "hybrid_degraded"
                actual = "hybrid"
                failures.append(type(error).__name__ + ": " + str(error)[:300])
        latency["total_seconds"] = time.monotonic() - start
        result = SearchResult(
            query=query,
            requested_method=method,
            actual_method=actual,
            status=status,  # type: ignore[arg-type]
            hits=hits[:limit],
            failures=failures,
            latency=latency,
            models=models,
        )
        self.store.trace("search", {"index": self.id, **result.model_dump(mode="json")})
        return result


async def build_index(
    spec: BenchmarkSpec, config: RetrievalConfig, *, snapshot: SourceSnapshot | None = None
) -> RetrievalIndex:
    snapshot = snapshot or await acquire_snapshot(spec, config)
    start = time.monotonic()
    async with MeasurementLease():
        validate_snapshot(snapshot, spec, config)
        chunks, skipped = chunk_snapshot(snapshot, config)
        identifier = digest(
            [
                snapshot.id,
                VERSION,
                config.chunk_bytes,
                config.context_bytes,
                config.overlap_fraction,
            ]
        )
        store = Store(config.storage_dir, config.storage_bytes)
        manifest = IndexManifest(
            id=identifier,
            snapshot_id=snapshot.id,
            chunks=len(chunks),
            skipped=skipped,
            durations={"chunking_seconds": time.monotonic() - start},
        )
        store.save_index(snapshot, manifest, chunks)
        store.trace(
            "corpus",
            {
                "snapshot": snapshot.id,
                "files": len(snapshot.files),
                "source_bytes": sum(f.byte_count for f in snapshot.files),
                "lines": sum(f.lines for f in snapshot.files),
                **distribution(chunks),
            },
        )
        return RetrievalIndex(store, identifier, config)


def profile_plan(
    index: RetrievalIndex, spec: BenchmarkSpec, profile: ProfileResult
) -> dict[str, Any]:
    validate_profile(index.snapshot, spec, profile)
    assert profile.report is not None
    functions = {f.identity.id: f for f in profile.report.functions}
    seeds = []
    rankings = list(profile.report.rankings.values())
    for rank in range(max(map(len, rankings), default=0)):
        for ids in rankings:
            if rank < len(ids) and ids[rank] not in seeds:
                seeds.append(ids[rank])
    anchors = []
    mappings = []
    queries = []
    relationships: list[dict[str, Any]] = []
    seen = set()
    by_definition: dict[str, dict[str, Any]] = {}
    for seed in seeds[: index.config.hotspot_seeds]:
        incoming = sorted(
            [e for e in profile.report.edges if e.callee_id == seed],
            key=lambda e: (
                functions[e.caller_id].identity.repository_path is None,
                -e.cumulative_seconds,
                e.caller_id,
            ),
        )[:2]
        outgoing = sorted(
            [e for e in profile.report.edges if e.caller_id == seed],
            key=lambda e: (-e.cumulative_seconds, e.callee_id),
        )[:2]
        ids = [seed, *[e.caller_id for e in incoming], *[e.callee_id for e in outgoing]]
        resolved = []
        for identifier in dict.fromkeys(ids):
            identity = functions[identifier].identity
            found = (
                index.lookup(path=identity.repository_path, line=identity.line)
                if identity.repository_path
                else []
            )
            mappings.append(
                {
                    "function_id": identifier,
                    "path": identity.repository_path,
                    "line": identity.line,
                    "definition_ids": sorted({c.definition_id for c in found}),
                    "status": "resolved"
                    if len({c.definition_id for c in found}) == 1
                    else "ambiguous"
                    if found
                    else "unresolved",
                }
            )
            for c in found:
                resolved.append(c)
                evidence = {
                    "function_id": identifier,
                    "name": identity.name,
                    "line": identity.line,
                    "total_calls": functions[identifier].total_calls,
                    "self_seconds": functions[identifier].self_seconds,
                    "cumulative_seconds": functions[identifier].cumulative_seconds,
                }
                if c.definition_id not in seen:
                    seen.add(c.definition_id)
                    anchor: dict[str, Any] = {
                        "chunk": c,
                        "reason": "hotspot" if identifier == seed else "runtime_neighbor",
                        "runtime": [],
                    }
                    anchors.append(anchor)
                    by_definition[c.definition_id] = anchor
                anchor = by_definition[c.definition_id]
                if identifier not in {item["function_id"] for item in anchor["runtime"]}:
                    anchor["runtime"].append(evidence)
        relationships.extend(e.model_dump() for e in [*incoming, *outgoing])
        if resolved:
            c = resolved[0]
            query = (
                f"Find Python implementation and supporting helpers for "
                f"{c.module}.{c.qualified_name}. "
                f"Signature: {c.signature}. {(c.docstring or '')[:300]} "
                f"Related runtime symbols: {', '.join(dict.fromkeys(x.name for x in resolved))}."
            )
            query = query.encode()[:1500].decode("utf-8", "ignore")
            if query not in queries:
                queries.append(query)
    return {
        "anchors": anchors,
        "mappings": mappings,
        "queries": queries,
        "relationships": relationships,
        "exclude": seen,
    }


def caller_context_query(
    index: RetrievalIndex, profile: ProfileResult, function_ids: list[str]
) -> str | None:
    """M19 generic discovery query about why an upstream function does its work.

    ``function_ids`` come from an analyzer lead, ordered from the farthest caller to the
    hotspot. The query names the nearest mapped ancestor and, when mapped, its own caller. It is
    built only from indexed code metadata (names, signatures, docstrings), never from the
    workload, a task or a known change.
    """
    assert profile.report is not None
    functions = {f.identity.id: f for f in profile.report.functions}

    def chunk(identifier: str) -> CodeChunk | None:
        identity = functions[identifier].identity if identifier in functions else None
        if identity is None or not identity.repository_path:
            return None
        found = index.lookup(path=identity.repository_path, line=identity.line)
        return found[0] if len({c.definition_id for c in found}) == 1 else None

    upstream = [c for c in (chunk(i) for i in function_ids[:-1]) if c is not None]
    if not upstream:
        return None
    target = upstream[-1]
    caller = upstream[-2] if len(upstream) > 1 else None
    query = (
        f"Find code that calls {target.module}.{target.qualified_name} or uses its result, and "
        f"the conditions under which it does its work. Signature: {target.signature}. "
        f"{(target.docstring or '')[:300]} "
    )
    if caller is not None:
        query += (
            f"Caller: {caller.module}.{caller.qualified_name}. Signature: {caller.signature}. "
            f"{(caller.docstring or '')[:300]}"
        )
    return query.strip().encode()[:1500].decode("utf-8", "ignore")


async def build_context(
    index: RetrievalIndex,
    spec: BenchmarkSpec,
    profile: ProfileResult,
    provider: Provider | None = None,
) -> InvestigationContext:
    async with MeasurementLease():
        plan = profile_plan(index, spec, profile)
    results = []
    for query in plan["queries"]:
        results.append(await index.search(query, provider, exclude=plan["exclude"]))
    context = InvestigationContext(
        snapshot_id=index.snapshot.id,
        benchmark_id=spec.benchmark_id,
        revision=spec.revision,
        profile_id=profile.profile_id,
        queries=plan["queries"],
        anchors=[],
        discoveries=[],
        relationships=plan["relationships"],
        mappings=plan["mappings"],
        retrieval=[
            {
                "query": r.query,
                "status": r.status,
                "actual_method": r.actual_method,
                "failures": r.failures,
            }
            for r in results
        ],
        omissions=[],
        complete=all(r.status == "complete" for r in results),
    )

    def fits() -> bool:
        return len(context.model_dump_json().encode()) <= index.config.context_limit - 512

    occupied: dict[str, list[tuple[int, int]]] = {}

    def add(chunk: CodeChunk, target: list[dict[str, Any]], reason: Any) -> bool:
        # Send original source only once; trim overlap at character offsets.
        spans = [(chunk.start_offset, chunk.end_offset)]
        for lo, hi in occupied.get(chunk.path, []):
            spans = [
                part
                for a, b in spans
                for part in [(a, min(b, lo)), (max(a, hi), b)]
                if part[0] < part[1]
            ]
        if not spans:
            return False
        file = next(f for f in index.snapshot.files if f.path == chunk.path)
        starts = line_starts(file.content)
        item = {
            "chunk_id": chunk.id,
            "definition_id": chunk.definition_id,
            "path": chunk.path,
            "qualified_name": chunk.qualified_name,
            "editable": chunk.editable,
            "spans": [
                {
                    "start_offset": a,
                    "end_offset": b,
                    "start_line": bisect_right(starts, a),
                    "end_line": bisect_right(starts, b - 1),
                    "source": file.content[a:b],
                }
                for a, b in spans
            ],
            "context": chunk.context,
            "reason": reason,
        }
        target.append(item)
        if not fits():
            target.pop()
            context.complete = False
            if "Source omitted for context budget" not in context.omissions:
                context.omissions.append("Source omitted for context budget")
            return False
        occupied.setdefault(chunk.path, []).extend(spans)
        return True

    anchor_budget = index.config.context_limit * 2 // 3
    for a in plan["anchors"]:
        if len(context.model_dump_json().encode()) > anchor_budget:
            context.omissions.append("Additional anchors omitted for context budget")
            context.complete = False
            break
        add(a["chunk"], context.anchors, {"type": a["reason"], "runtime": a["runtime"]})
    seen = set(plan["exclude"])
    for rank in range(index.config.discovery_results):
        for result in results:
            if (
                rank >= len(result.hits)
                or len(context.discoveries) >= index.config.discovery_results
            ):
                continue
            hit = result.hits[rank]
            if hit.chunk.definition_id in seen:
                continue
            seen.add(hit.chunk.definition_id)
            add(
                hit.chunk,
                context.discoveries,
                {
                    "query": result.query,
                    "method": result.actual_method,
                    **hit.model_dump(exclude={"chunk"}),
                },
            )
    if len(context.discoveries) < min(index.config.discovery_results, len(seen - plan["exclude"])):
        context.omissions.append("Discovery source omitted for context budget")
    while len(context.model_dump_json().encode()) > index.config.context_limit - 128:
        context.complete = False
        if "Metadata omitted for context budget" not in context.omissions:
            context.omissions.append("Metadata omitted for context budget")
        if context.relationships:
            context.relationships.pop()
        elif context.mappings:
            context.mappings.pop()
        elif context.queries:
            context.queries.pop()
        elif context.retrieval:
            context.retrieval.pop()
        else:
            raise ValueError("Context budget too small")
    for _ in range(5):
        context.serialized_bytes = len(context.model_dump_json().encode())
        context.estimated_tokens = math.ceil(context.serialized_bytes / 4)
    index.store.trace("context", context.model_dump(mode="json"))
    return context
