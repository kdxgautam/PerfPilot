"""Export approved historical evidence into a bounded, read-only demo bundle."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from perfpilot.evaluation import EvaluationReport, import_run
from perfpilot.schemas.optimization import WorkflowResult

RUN_ID = re.compile(r"^[0-9a-f]{32}$")
CORRECTED = "dependency_corrected_numpy_1.26.4"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def approved_file(path: Path, root: Path) -> Path:
    """Reject traversals and symlinks before opening local operator evidence."""
    root = root.resolve(strict=True)
    candidate = path.absolute()
    if not candidate.is_relative_to(root):
        raise ValueError("Evidence outside approved artifact root")
    for item in (candidate, *candidate.parents):
        if item == root:
            break
        if item.is_symlink():
            raise ValueError("Symlink evidence is not allowed")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError("Invalid evidence reference")
    return resolved


def summary_correctness(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        key: value.get(key)
        for key in (
            "collected",
            "passed",
            "failed",
            "errors",
            "skipped",
            "xfailed",
            "xpassed",
            "complete",
            "reasons",
        )
    }


def summary_performance(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        key: value.get(key)
        for key in ("samples", "warmup_samples", "median", "cv", "reliable", "reasons")
    }


def verification(path: Path, root: Path) -> dict[str, Any]:
    raw = json.loads(approved_file(path, root).read_text())
    baseline = raw["baseline"]
    return {
        "verdict": raw["comparison"]["verdict"],
        "comparison": raw["comparison"],
        "threshold": raw["policy"]["minimum_speedup"],
        "baseline": {
            "valid": baseline["valid"],
            "fingerprint": baseline["fingerprint"],
            "correctness": summary_correctness(baseline["correctness"]),
            "performance": summary_performance(baseline["performance"]),
        },
        "correctness": summary_correctness(raw["correctness"]),
        "performance": summary_performance(raw["performance"]),
    }


def _read_profile(root: Path, profile_id: str, task: str) -> dict[str, Any]:
    matches = [p for p in (root / task).rglob("result.json") if p.parent.name == profile_id]
    if len(matches) != 1:
        raise ValueError(f"Expected one profile for {profile_id}; found {len(matches)}")
    raw = json.loads(approved_file(matches[0], root).read_text())
    report = raw["report"]
    return {
        "status": raw["status"],
        "profile_id": profile_id,
        "total_profile_seconds": report["total_profile_seconds"],
        "functions": report["functions"],
        "edges": report["edges"],
        "truncated": report["truncated"],
        "ranking_scope": report["ranking_scope"],
    }


def _source_for_ids(db: sqlite3.Connection, index_id: str, ids: set[str]) -> dict[str, Any]:
    sources: dict[str, Any] = {}
    for identifier in sorted(ids):
        row = db.execute(
            "SELECT data FROM chunks WHERE index_id=? AND id=?", (index_id, identifier)
        ).fetchone()
        if row:
            chunk = json.loads(row[0])
            if chunk["path"].startswith("sympy/") and chunk["editable"]:
                sources[identifier] = {
                    "id": identifier,
                    "path": chunk["path"],
                    "start_line": chunk["start_line"],
                    "end_line": chunk["end_line"],
                    "source": chunk["source"][:8192],
                    "truncated": len(chunk["source"]) > 8192,
                }
    return sources


def _profile_sources(
    db: sqlite3.Connection, index_id: str, profile: dict[str, Any]
) -> dict[str, Any]:
    selected = {
        f["identity"]["id"]: f
        for key in ("self_seconds", "cumulative_seconds")
        for f in sorted(profile["functions"], key=lambda row: -row[key])[:50]
    }
    sources: dict[str, Any] = {}
    for identifier, function in selected.items():
        identity = function["identity"]
        path = identity.get("repository_path")
        if not path or not path.startswith("sympy/"):
            continue
        row = db.execute(
            "SELECT data FROM chunks WHERE index_id=? AND "
            "json_extract(data,'$.path')=? AND "
            "json_extract(data,'$.start_line')<=? AND "
            "json_extract(data,'$.end_line')>=? LIMIT 1",
            (index_id, path, identity["line"], identity["line"]),
        ).fetchone()
        if row:
            chunk = json.loads(row[0])
            if chunk["editable"]:
                sources[identifier] = {
                    "id": identifier,
                    "path": path,
                    "start_line": chunk["start_line"],
                    "end_line": chunk["end_line"],
                    "source": chunk["source"][:8192],
                    "truncated": len(chunk["source"]) > 8192,
                }
    return sources


def _usage(root: Path) -> dict[str, Any]:
    sie = sqlite3.connect(f"file:{root / 'retrieval/index.sqlite'}?mode=ro", uri=True)
    llm = sqlite3.connect(f"file:{root / 'llm-ledger.sqlite'}?mode=ro", uri=True)
    try:
        if sie.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Invalid SIE ledger")
        if llm.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Invalid LLM ledger")
        s = sie.execute(
            "SELECT count(*),sum(tokens),sum(settled),sum(coalesce(settled,reserved)),"
            "sum(settled is null) FROM requests"
        ).fetchone()
        llm_row = llm.execute(
            "SELECT count(*),sum(settled),sum(coalesce(settled,reserved)),"
            "sum(settled is null) FROM attempts"
        ).fetchone()
    finally:
        sie.close()
        llm.close()
    return {
        "sie": dict(
            zip(
                ("requests", "conservative_tokens", "settled_usd", "exposure_usd", "unresolved"),
                s,
                strict=True,
            )
        ),
        "llm": dict(
            zip(
                ("requests", "conservative_tokens", "settled_usd", "exposure_usd", "unresolved"),
                (llm_row[0], None, *llm_row[1:]),
                strict=True,
            )
        ),
        "ceilings": {"sie_tokens": 100_000_000, "sie_usd": 5, "llm_usd": 20, "llm_per_run_usd": 10},
        "charge_types": {"sie": "provider_reported", "llm": "estimated"},
    }


def export_bundle(artifact_root: Path, destination: Path) -> dict[str, Any]:
    """Produce only whitelisted projections; never copy raw provider logs or ledgers."""
    root = artifact_root.resolve(strict=True)
    report_path = approved_file(root / "m8-m9/evaluation.json", root)
    report = EvaluationReport.model_validate_json(report_path.read_text())
    if len(report.tasks) != 3 or set(report.intended_tasks) != {t.task for t in report.tasks}:
        raise ValueError("Unexpected historical evaluation set")
    for name, expected in report.artifact_hashes.items():
        if digest(approved_file(Path(name), root)) != expected:
            raise ValueError("Historical artifact digest mismatch")
    index = sqlite3.connect(f"file:{root / 'retrieval/index.sqlite'}?mode=ro", uri=True)
    try:
        entries = []
        for outcome in report.tasks:
            workflow_path = approved_file(Path(outcome.workflow_artifact or ""), root)
            checked, _ = import_run(outcome.task, workflow_path)
            if (
                checked.verified != outcome.verified
                or checked.candidate_states != outcome.candidate_states
            ):
                raise ValueError("Evaluation and workflow verdicts differ")
            raw = WorkflowResult.model_validate_json(workflow_path.read_text())
            if not RUN_ID.fullmatch(raw.run_id):
                raise ValueError("Invalid workflow ID")
            namespace = (
                "m5-sympy"
                if outcome.task.endswith("26063")
                else "m8-m9/"
                + outcome.task
                + ("-corrected" if outcome.task.endswith("24884") else "")
            )
            profile = _read_profile(root, raw.profile_id or "", namespace)
            events_path = approved_file(workflow_path.with_name("events.jsonl"), root)
            events = [json.loads(line) for line in events_path.read_text().splitlines()]
            events = [
                {
                    key: value
                    for key, value in event.items()
                    if key
                    in {
                        "event",
                        "at",
                        "tool",
                        "query",
                        "reason",
                        "verdict",
                        "hypotheses",
                        "hypothesis",
                        "patch_digest",
                        "paths",
                    }
                }
                for event in events
            ]
            search_queries = {
                str(e.get("query"))
                for e in events
                if e.get("event") == "tool" and e.get("tool") == "search_code"
            }
            traces = []
            for (data,) in index.execute(
                "SELECT data FROM traces WHERE kind='search' AND json_extract(data,'$.index')=?",
                (raw.index_id,),
            ):
                row = json.loads(data)
                if row["query"] in search_queries:
                    traces.append(
                        {
                            "query": row["query"],
                            "status": row["status"],
                            "method": row["actual_method"],
                            "latency": row["latency"],
                            "models": row["models"],
                            "hits": [
                                {
                                    "chunk": {
                                        key: hit["chunk"].get(key)
                                        for key in ("id", "path", "start_line", "end_line")
                                    },
                                    **{
                                        key: hit.get(key)
                                        for key in (
                                            "lexical_rank",
                                            "dense_rank",
                                            "hybrid_rank",
                                            "reranked_rank",
                                            "lexical_score",
                                            "dense_score",
                                            "fusion_score",
                                            "reranker_score",
                                        )
                                    },
                                }
                                for hit in row["hits"][:8]
                            ],
                            "provenance": "matched_agent_tool_query",
                        }
                    )
            source_ids = {
                identifier
                for h in (raw.investigation.hypotheses if raw.investigation else [])
                for identifier in h.chunk_ids
            }
            for trace in traces:
                source_ids.update(hit["chunk"]["id"] for hit in trace["hits"])
            sources = _source_for_ids(index, raw.index_id or "", source_ids)
            sources.update(_profile_sources(index, raw.index_id or "", profile))
            candidates = []
            for n, attempt in enumerate(raw.attempts, 1):
                patch = approved_file(Path(attempt.patch_artifact or ""), root).read_text()
                if hashlib.sha256(patch.encode()).hexdigest() != attempt.patch_digest:
                    raise ValueError("Candidate digest mismatch")
                candidates.append(
                    {
                        "id": n,
                        "hypothesis_id": attempt.hypothesis_id,
                        "digest": attempt.patch_digest,
                        "verdict": attempt.verdict,
                        "reason": attempt.reason,
                        "speedup": attempt.speedup,
                        "patch": patch,
                        "initial": verification(Path(attempt.verification_artifact), root)
                        if attempt.verification_artifact
                        else None,
                        "final": verification(Path(raw.final_verification_artifact), root)
                        if raw.final_verification_artifact
                        and raw.selected_patch
                        and hashlib.sha256(raw.selected_patch.encode()).hexdigest()
                        == attempt.patch_digest
                        else None,
                    }
                )
            entries.append(
                {
                    "schema_version": 1,
                    "run_id": raw.run_id,
                    "task": outcome.task,
                    "environment_label": outcome.environment_label,
                    "revision": json.loads(
                        index.execute(
                            "SELECT data FROM snapshots WHERE id=(SELECT "
                            "json_extract(data,'$.snapshot_id') FROM indexes WHERE id=?)",
                            (raw.index_id,),
                        ).fetchone()[0]
                    )["revision"],
                    "provider": raw.provider,
                    "model": raw.model,
                    "workflow_status": raw.status,
                    "termination_reason": raw.status,
                    "historical": True,
                    "duration_seconds": raw.total_seconds,
                    "outcome": outcome.model_dump(
                        exclude={
                            "workflow_artifact",
                            "final_artifact",
                            "baseline_artifact",
                            "prior_baseline_artifact",
                            "timeline_artifact",
                        }
                    ),
                    "events": events,
                    "profile": profile,
                    "retrieval": {"traces": traces, "unattributed_traces_excluded": True},
                    "findings": raw.investigation.model_dump() if raw.investigation else None,
                    "findings_authority": "model_generated_host_validated_references",
                    "sources": sources,
                    "candidates": candidates,
                }
            )
        m4 = json.loads(approved_file(root / "m4-sympy-final.json", root).read_text())
        manifests = [
            json.loads(
                approved_file(
                    root / f"m8-m9/sympy__sympy-{task}/source-manifest.json", root
                ).read_text()
            )
            for task in ("26710", "24884-corrected")
        ]
        retrieval_evaluation = {
            "schema_version": 1,
            "corpus": "SymPy",
            "query_count": 12,
            "models": {
                name: {"revision": data.get("revision"), "dimensions": data.get("dims")}
                for name, data in m4["models"].items()
            },
            "indexes": [
                {
                    "task": "sympy__sympy-26063",
                    "chunks": m4["manifest"]["chunks"],
                    "cache_hits": None,
                },
                *[
                    {
                        "task": manifest["task"],
                        **{
                            key: manifest["embedding"][key]
                            for key in ("chunks", "cache_hits", "cache_misses")
                        },
                    }
                    for manifest in manifests
                ],
            ],
            "retrieval_store_bytes": sum(
                path.stat().st_size for path in (root / "retrieval").rglob("*") if path.is_file()
            ),
            "evaluation": m4["evaluation"],
        }
        # The M4 evaluation contains source chunks; retain only ranks and safe metadata.
        for row in retrieval_evaluation["evaluation"]["per_query"]:
            row["result"]["hits"] = [
                {
                    **{k: v for k, v in hit.items() if k != "chunk"},
                    "chunk": {
                        k: hit["chunk"].get(k)
                        for k in ("id", "path", "start_line", "end_line", "definition_id")
                    },
                }
                for hit in row["result"]["hits"]
            ]
        safety = json.loads(approved_file(root / "m8-m9/safety.json", root).read_text())
        for row in safety:
            row.pop("artifact", None)
            row["evidence_ref"] = f"safety.json#{row['scenario_id']}"
        usage = _usage(root)
    finally:
        index.close()
    destination.mkdir(parents=True, exist_ok=False)
    files = {
        "overview.json": {
            "schema_version": 1,
            "summary": report.summary(),
            "tasks": [entry["outcome"] for entry in entries],
        },
        "retrieval-evaluation.json": retrieval_evaluation,
        "safety.json": {
            "schema_version": 1,
            "simulated": safety,
            "real_denials": [
                {
                    "task": entry["task"],
                    "run_id": entry["run_id"],
                    "events": [
                        event
                        for event in entry["events"]
                        if event["event"] in ("candidate_denied", "tool_denied")
                    ],
                }
                for entry in entries
            ],
        },
        "usage.json": {"schema_version": 1, **usage},
    }
    files.update({f"runs/{entry['run_id']}.json": entry for entry in entries})
    hashes = {}
    for name, value in files.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
        hashes[name] = digest(path)
    manifest = {
        "schema_version": 1,
        "kind": "recorded_evaluation_evidence",
        "runs": [{"id": entry["run_id"], "task": entry["task"]} for entry in entries],
        "files": hashes,
    }
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    os.chmod(destination, 0o755)
    return manifest
