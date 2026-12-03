"""Local deterministic BM25, cosine and reciprocal rank fusion."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

import numpy as np
from numpy.typing import NDArray

from perfpilot.schemas.retrieval import CodeChunk, RetrievalConfig, SearchHit


def tokens(text: str) -> list[str]:
    result = []
    for word in re.findall(r"[\w]+(?:\.[\w]+)*", text):
        result.append(word.casefold())
        parts = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", word)
        parts = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", parts)
        components = [x.casefold() for x in re.split(r"[_.\s]+", parts) if x]
        if components != [word.casefold()]:
            result.extend(components)
    return result


class BM25:
    def __init__(self, chunks: list[CodeChunk], config: RetrievalConfig) -> None:
        self.chunks = {c.id: c for c in chunks}
        self.config = config
        self.lengths = {}
        self.postings: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for chunk in chunks:
            counts = Counter(tokens(chunk.representation()))
            self.lengths[chunk.id] = sum(counts.values())
            for term, count in counts.items():
                self.postings[term].append((chunk.id, count))
        self.average = sum(self.lengths.values()) / max(1, len(chunks))

    def search(self, query: str, exclude: set[str], limit: int) -> list[SearchHit]:
        # BM25 ranks the corpus, including deterministic zero-score ties. Returning
        # only matching postings silently shortens Recall@10 evaluation on small corpora.
        scores = {
            identifier: 0.0
            for identifier, chunk in self.chunks.items()
            if chunk.definition_id not in exclude
        }
        n = len(self.chunks)
        for term in sorted(set(tokens(query))):
            posting = self.postings.get(term, [])
            idf = math.log(1 + (n - len(posting) + 0.5) / (len(posting) + 0.5))
            for identifier, tf in posting:
                if self.chunks[identifier].definition_id in exclude:
                    continue
                denominator = tf + self.config.bm25_k1 * (
                    1
                    - self.config.bm25_b
                    + self.config.bm25_b * self.lengths[identifier] / max(1, self.average)
                )
                scores[identifier] += idf * tf * (self.config.bm25_k1 + 1) / denominator
        ranked = sorted(scores, key=lambda i: (-scores[i], i))
        # Collapse fragments before ranks so repeated windows cannot fill candidate slots.
        seen = set()
        hits: list[SearchHit] = []
        for identifier in ranked:
            chunk = self.chunks[identifier]
            if chunk.definition_id in seen:
                continue
            seen.add(chunk.definition_id)
            hits.append(
                SearchHit(chunk=chunk, lexical_rank=len(hits) + 1, lexical_score=scores[identifier])
            )
            if len(hits) == limit:
                break
        return hits


def dense_search(
    chunks: dict[str, CodeChunk],
    vectors: list[tuple[str, NDArray[np.float32]]],
    query: NDArray[np.float32],
    exclude: set[str],
    limit: int,
) -> list[SearchHit]:
    scored: list[tuple[str, float]] = []
    for start in range(0, len(vectors), 1024):
        block = vectors[start : start + 1024]
        matrix = np.stack([v for _, v in block])
        scores = matrix @ query
        scored.extend(
            (key, float(score))
            for (key, _), score in zip(block, scores, strict=True)
            if chunks[key].definition_id not in exclude
        )
    seen = set()
    hits: list[SearchHit] = []
    for key, score in sorted(scored, key=lambda pair: (-pair[1], pair[0])):
        chunk = chunks[key]
        if chunk.definition_id in seen:
            continue
        seen.add(chunk.definition_id)
        hits.append(SearchHit(chunk=chunk, dense_rank=len(hits) + 1, dense_score=score))
        if len(hits) == limit:
            break
    return hits


def fuse(lexical: list[SearchHit], dense: list[SearchHit], constant: int) -> list[SearchHit]:
    # Fuse definition-level candidates even when components choose different windows.
    merged: dict[str, SearchHit] = {}
    for group in (lexical, dense):
        for hit in group:
            key = hit.chunk.definition_id
            if key not in merged:
                merged[key] = hit.model_copy(deep=True)
            else:
                target = merged[key]
                if hit.dense_rank is not None:
                    target.dense_rank = hit.dense_rank
                    target.dense_score = hit.dense_score
                if hit.lexical_rank is not None:
                    target.lexical_rank = hit.lexical_rank
                    target.lexical_score = hit.lexical_score
    for hit in merged.values():
        hit.fusion_score = sum(
            1 / (constant + rank) for rank in [hit.lexical_rank, hit.dense_rank] if rank is not None
        )
    result = sorted(merged.values(), key=lambda h: (-(h.fusion_score or 0), h.chunk.id))
    for rank, hit in enumerate(result, 1):
        hit.hybrid_rank = rank
    return result
