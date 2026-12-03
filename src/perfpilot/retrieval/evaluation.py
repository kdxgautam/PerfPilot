"""Operator-only frozen judgments; never part of source retrieval or agent context."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from perfpilot.retrieval.engine import Provider, RetrievalIndex


def load_evaluation(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != path.with_suffix(".sha256").read_text().strip():
        raise ValueError("Frozen evaluation changed")
    data = json.loads(raw)
    data["sha256"] = hashlib.sha256(raw).hexdigest()
    return data


def metrics(
    ranked: list[str], relevant: set[str], excluded: set[str] | None = None
) -> dict[str, float]:
    excluded = excluded or set()
    truth = relevant - excluded
    if not truth:
        raise ValueError("Discovery judgment has no non-anchor relevance")
    distinct = list(dict.fromkeys(i for i in ranked if i not in excluded))
    return {
        "recall_at_5": len(set(distinct[:5]) & truth) / len(truth),
        "recall_at_10": len(set(distinct[:10]) & truth) / len(truth),
        "mrr_at_10": next((1 / rank for rank, i in enumerate(distinct[:10], 1) if i in truth), 0.0),
    }


def resolve(index: RetrievalIndex, selectors: list[dict[str, str]]) -> set[str]:
    result: set[str] = set()
    for selector in selectors:
        found = index.lookup(path=selector["path"], symbol=selector["symbol"])
        if not found:
            raise ValueError("Frozen relevance location is missing: " + str(selector))
        result.update(c.definition_id for c in found)
    return result


async def evaluate(
    index: RetrievalIndex, corpus: str, data: dict[str, Any], provider: Provider | None
) -> dict[str, Any]:
    rows = []
    exact = []
    index.store.trace(
        "evaluation_frozen",
        {"sha256": data["sha256"], "index": index.id, "snapshot": index.snapshot.id},
    )
    for query in data["queries"]:
        if query["corpus"] != corpus:
            continue
        relevant = resolve(index, query["relevant"])
        excluded = resolve(index, query["anchors"])
        if query["kind"] != "discovery":
            found = {c.definition_id for c in index.lookup(symbol=query["query"])}
            exact.append(
                {
                    "id": query["id"],
                    "query": query["query"],
                    "expected": sorted(relevant),
                    "actual": sorted(found),
                    "passed": found == relevant,
                }
            )
            continue
        for method in ["bm25", "dense", "hybrid", "reranked"]:
            result = await index.search(
                query["query"], provider, method=method, limit=10, exclude=excluded
            )
            ranked = [h.chunk.definition_id for h in result.hits]
            row = {
                "id": query["id"],
                "method": method,
                "complete": result.status == "complete",
                "metrics": metrics(ranked, relevant, excluded),
                "relevant": sorted(relevant - excluded),
                "excluded_anchors": sorted(excluded),
                "result": result.model_dump(mode="json"),
            }
            rows.append(row)
    averages = {}
    for method in ["bm25", "dense", "hybrid", "reranked"]:
        group = [r for r in rows if r["method"] == method]
        averages[method] = {
            "completed": sum(r["complete"] for r in group),
            "queries": len(group),
            "all_requested_configuration_complete": all(r["complete"] for r in group),
            "observed_metrics": {
                key: sum(r["metrics"][key] for r in group) / max(1, len(group))
                for key in ["recall_at_5", "recall_at_10", "mrr_at_10"]
            },
        }
    comparisons = []
    for identifier in dict.fromkeys(r["id"] for r in rows):
        by = {r["method"]: r for r in rows if r["id"] == identifier}
        comparisons.append(
            {
                "id": identifier,
                "lexical_beats_dense_mrr": by["bm25"]["metrics"]["mrr_at_10"]
                > by["dense"]["metrics"]["mrr_at_10"],
                "rerank_mrr_delta": by["reranked"]["metrics"]["mrr_at_10"]
                - by["hybrid"]["metrics"]["mrr_at_10"],
                "dense_failed": not by["dense"]["complete"],
            }
        )
    report = {
        "index_id": index.id,
        "snapshot_id": index.snapshot.id,
        "judgments_sha256": data["sha256"],
        "exact": exact,
        "averages": averages,
        "per_query": rows,
        "comparisons": comparisons,
    }
    index.store.trace("evaluation", report)
    return report
