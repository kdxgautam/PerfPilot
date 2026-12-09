"""Export approved historical evidence into a bounded, read-only demo bundle."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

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


HISTORICAL_EVENT_KEYS = frozenset(
    {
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
)
# Metadata the M13 journal adds for new runs. It carries counts, timings, verdicts and public
# function names only; host paths ("artifact"), model prose ("claim") and source text stay out.
DEMONSTRATION_EVENT_KEYS = HISTORICAL_EVENT_KEYS | {
    "stage",
    "attempt",
    "valid",
    "cache_hit",
    "tests_passed",
    "tests_failed",
    "median_seconds",
    "cv",
    "status",
    "hotspots",
    "method",
    "hits",
    "result",
    "phase",
    "response_type",
    "requests",
    "elapsed_seconds",
    "tokens",
    "speedup",
    "observed_speedup_band",
    "reasons",
    "final_verdict",
    "final_speedup",
    "attempts",
    "total_seconds",
    "authoritative",
    # M19: analyzer lead kinds, review ids and advisory flag codes, selection reasons and tool
    # response sizes. Review text stays in its sidecar and is exported separately, labeled.
    "leads",
    "partial",
    "caller_query",
    "reviewed",
    "flags",
    "advisory",
    "key",
    "response_bytes",
    "investigation_policy",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuditCheck(_Strict):
    label: str = Field(min_length=1, max_length=200)
    result: str = Field(min_length=1, max_length=300)


class RelatedResult(_Strict):
    label: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=80)
    status: Literal["verified_not_semantically_equivalent", "unverified", "verified"]
    note: str = Field(min_length=1, max_length=600)


class DemonstrationAnnotation(_Strict):
    """Operator-reviewed context shown with a demonstration. It never changes recorded data;
    it adds the audit, limitations and related results that a reader needs next to it."""

    title: str = Field(min_length=1, max_length=120)
    headline: str = Field(min_length=1, max_length=400)
    featured: bool = False
    audit: list[AuditCheck] = Field(default_factory=list, max_length=10)
    limitations: list[str] = Field(default_factory=list, max_length=8)
    related_results: list[RelatedResult] = Field(default_factory=list, max_length=6)
    evidence: list[str] = Field(default_factory=list, max_length=8)

    def model_post_init(self, _: Any) -> None:
        if any(not 0 < len(item) <= 600 for item in self.limitations):
            raise ValueError("Each limitation must be 1-600 characters")
        if any(not re.fullmatch(r"docs/[A-Za-z0-9_./-]+", item) for item in self.evidence):
            raise ValueError("Evidence links must be repository docs paths")


def _review_sidecar(workflow: Path, root: Path) -> dict[str, Any] | None:
    """Model-written, advisory M19 reviews: category, root-cause label and preconditions."""
    events_path = approved_file(workflow.with_name("events.jsonl"), root)
    for line in events_path.read_text().splitlines():
        event = json.loads(line)
        if event.get("event") != "hypothesis_reviews" or not event.get("artifact"):
            continue
        data = json.loads(approved_file(Path(event["artifact"]), root).read_text())
        return {
            "authority": "model_generated_advisory",
            "reviews": [
                {
                    "hypothesis_id": str(r["hypothesis_id"])[:64],
                    "category": r["category"],
                    "root_cause_or_symptom": r["root_cause_or_symptom"],
                    "preconditions": str(r["preconditions"])[:1000],
                    "expected_impact": str(r["expected_impact"])[:500],
                }
                for r in data.get("reviews", [])
            ],
            "flags": {
                str(k)[:64]: [str(f)[:120] for f in v] for k, v in data.get("flags", {}).items()
            },
        }
    return None


def _run_entry(
    root: Path,
    index: sqlite3.Connection,
    outcome: Any,
    workflow_path: Path,
    namespace: str,
    *,
    event_keys: frozenset[str] = HISTORICAL_EVENT_KEYS,
    workflow_searches: bool = False,
    trace_window: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Whitelisted projection of one validated workflow run."""
    checked, _ = import_run(outcome.task, workflow_path)
    if (
        checked.verified != outcome.verified
        or checked.candidate_states != outcome.candidate_states
    ):
        raise ValueError("Evaluation and workflow verdicts differ")
    raw = WorkflowResult.model_validate_json(workflow_path.read_text())
    if not RUN_ID.fullmatch(raw.run_id):
        raise ValueError("Invalid workflow ID")
    profile = _read_profile(root, raw.profile_id or "", namespace)
    events_path = approved_file(workflow_path.with_name("events.jsonl"), root)
    events = [json.loads(line) for line in events_path.read_text().splitlines()]
    events = [{key: value for key, value in event.items() if key in event_keys} for event in events]
    search_queries = {
        str(e.get("query"))
        for e in events
        if e.get("event") == "tool" and e.get("tool") == "search_code"
    }
    workflow_queries = (
        {str(e.get("query")) for e in events if e.get("event") == "search"}
        if workflow_searches
        else set()
    )
    rows = [
        json.loads(data)
        for (row_id, data) in index.execute(
            "SELECT id, data FROM traces WHERE kind='search' AND json_extract(data,'$.index')=?",
            (raw.index_id,),
        )
        # Later runs reuse identical query text, so a run can be limited to the trace rows
        # written between its recorded pre-run and post-run store snapshots.
        if trace_window is None or trace_window[0] < row_id <= trace_window[1]
    ]
    # The journal caps recorded queries at 200 characters. A capped workflow query is
    # attributed only when exactly one trace for this index starts with it.
    for query in list(workflow_queries):
        if len(query) == 200 and not any(r["query"] == query for r in rows):
            matches = [r["query"] for r in rows if r["query"].startswith(query)]
            workflow_queries.discard(query)
            if len(matches) == 1:
                workflow_queries.add(matches[0])
    traces = []
    for row in rows:
        if row["query"] in search_queries or row["query"] in workflow_queries:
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
                    "provenance": "matched_agent_tool_query"
                    if row["query"] in search_queries
                    else "matched_workflow_search_event",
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
    return {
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
            namespace = (
                "m5-sympy"
                if outcome.task.endswith("26063")
                else "m8-m9/"
                + outcome.task
                + ("-corrected" if outcome.task.endswith("24884") else "")
            )
            entries.append(_run_entry(root, index, outcome, workflow_path, namespace))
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


DEMONSTRATION_KIND = "live_cli_demonstration"


def _write_entry(path: Path, value: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    return digest(path)


def _new_embeddings(index: sqlite3.Connection, index_id: str) -> list[dict[str, Any]]:
    """Recorded indexing traces for the run's index; never inferred from the absence of rows."""
    rows = []
    for (data,) in index.execute(
        "SELECT data FROM traces WHERE kind='indexing' AND json_extract(data,'$.index')=?",
        (index_id,),
    ):
        row = json.loads(data)
        rows.append(
            {
                key: row.get(key)
                for key in ("mode", "state", "cache_hits", "new_embeddings", "embedded")
            }
        )
    return rows


def export_demonstration(
    artifact_root: Path,
    bundle: Path,
    workflow_path: Path,
    outcome_record: Path,
    task: str,
    *,
    interface: str = "perfpilot interactive CLI",
    annotation: dict[str, Any] | None = None,
    trace_window: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Add one separate live CLI demonstration to an existing bundle without changing any
    existing entry. The three-case evaluation files and their hashes are left byte-identical,
    and the demonstration never enters ``overview.json`` or its denominator."""
    root = artifact_root.resolve(strict=True)
    bundle = bundle.resolve(strict=True)
    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("schema_version") != 1 or manifest.get("kind") != (
        "recorded_evaluation_evidence"
    ):
        raise ValueError("Unsupported evidence bundle")
    for name, expected in manifest["files"].items():
        if digest(bundle / name) != expected:
            raise ValueError(f"Existing bundle entry {name} does not match its hash")
    workflow = approved_file(workflow_path, root)
    record = json.loads(approved_file(outcome_record, root).read_text())
    raw = WorkflowResult.model_validate_json(workflow.read_text())
    known = {row["id"] for row in [*manifest["runs"], *manifest.get("demonstrations", [])]}
    if raw.run_id in known:
        raise ValueError("Run is already in the bundle")
    if record.get("run_id") != raw.run_id or record.get("status") != raw.status:
        raise ValueError("Outcome record does not describe this workflow run")
    from perfpilot.evaluation.authorization import load_authorization

    identifier = outcome_record.name.removesuffix(".outcome.json")
    auth = load_authorization(approved_file(outcome_record.with_name(f"{identifier}.json"), root))
    consumed = json.loads(
        approved_file(outcome_record.with_name(f"{identifier}.consumed.json"), root).read_text()
    )
    if (
        auth.authorization_id != identifier
        or auth.authorization_status != "approved"
        or auth.task != task
        or auth.index_id != raw.index_id
        or consumed.get("authorization_id") != identifier
        or consumed.get("status") != "consumed_before_dispatch"
    ):
        raise ValueError("Authorization records do not match this demonstration")
    outcome, _ = import_run(task, workflow)
    index = sqlite3.connect(f"file:{root / 'retrieval/index.sqlite'}?mode=ro", uri=True)
    try:
        entry = _run_entry(
            root,
            index,
            outcome,
            workflow,
            f"cli/{task}",
            event_keys=DEMONSTRATION_EVENT_KEYS,
            workflow_searches=True,
            trace_window=trace_window,
        )
        searches = sum(1 for e in entry["events"] if e.get("event") == "search")
        if trace_window is not None and len(entry["retrieval"]["traces"]) != searches:
            raise ValueError("Trace window does not attribute every workflow search exactly")
        indexing = _new_embeddings(index, raw.index_id or "")
    finally:
        index.close()
    if not indexing:
        raise ValueError("No recorded indexing trace for the demonstration index")
    if interface not in {"perfpilot interactive CLI", "perfpilot CLI"}:
        raise ValueError("Unknown demonstration interface")
    note = DemonstrationAnnotation.model_validate(annotation) if annotation is not None else None
    reviews = _review_sidecar(workflow, root)
    # Superlinked generation is settled from its billing header; other adapters estimate.
    llm_charge = "provider_reported" if raw.provider == "superlinked" else "adapter_estimate"
    accounting = record["accounting"]
    llm_increase = accounting["llm_exposure_after_usd"] - accounting["llm_exposure_before_usd"]
    sie_increase = accounting["sie_exposure_after_usd"] - accounting["sie_exposure_before_usd"]
    demonstration = {
        "kind": DEMONSTRATION_KIND,
        "counts_toward_evaluation": False,
        "interface": interface,
        "authorization": "operator_approved_single_use",
        "authorized_limits": {
            "approved_live_runs": auth.approved_live_runs,
            "consumed_before_dispatch": True,
            "max_model_requests": auth.max_model_requests,
            "max_searches": auth.max_searches,
            "llm_run_usd": auth.llm_run_usd,
            "llm_cumulative_usd": auth.llm_cumulative_usd,
            "sie_cumulative_usd": auth.sie_cumulative_usd,
            "sie_token_limit": auth.sie_token_limit,
            "sie_request_limit": auth.sie_request_limit,
            "expected_new_embeddings": auth.expected_new_embeddings,
            "max_retrieval_reservation_usd": consumed["max_retrieval_reservation_usd"],
        },
        "accounting": {
            "llm_exposure_before_usd": accounting["llm_exposure_before_usd"],
            "llm_exposure_after_usd": accounting["llm_exposure_after_usd"],
            "llm_increase_usd": llm_increase,
            "sie_exposure_before_usd": accounting["sie_exposure_before_usd"],
            "sie_exposure_after_usd": accounting["sie_exposure_after_usd"],
            "sie_increase_usd": sie_increase,
            "total_increase_usd": llm_increase + sie_increase,
            "llm_tokens": [
                {key: int(usage.get(key, 0)) for key in ("input", "output", "thinking")}
                for usage in accounting["llm_usage"]
            ],
            "charge_types": {"llm": llm_charge, "sie": "provider_reported"},
        },
        "indexing": indexing,
        "new_embeddings": sum(int(row["new_embeddings"] or 0) for row in indexing),
    }
    # Fields added in M19 appear only on runs that carry them; earlier entries are unchanged.
    policy = getattr(auth, "investigation_policy", "m18")
    if policy != "m18" or auth.model_contract is not None:
        demonstration["investigation_policy"] = policy
        demonstration["reasoning"] = auth.reasoning
    if reviews is not None:
        demonstration["hypothesis_reviews"] = reviews
    if note is not None:
        demonstration["annotation"] = note.model_dump()
    entry["demonstration"] = demonstration
    name = f"runs/{raw.run_id}.json"
    hashes = {name: _write_entry(bundle / name, entry)}
    listing_path = bundle / "demonstrations.json"
    listing: dict[str, Any] = (
        json.loads(listing_path.read_text())
        if "demonstrations.json" in manifest["files"]
        else {"schema_version": 1, "items": []}
    )
    out = entry["outcome"]
    listing["items"].append(
        {
            "run_id": raw.run_id,
            "task": task,
            "provider": raw.provider,
            "model": raw.model,
            "recorded_at": entry["events"][0].get("at") if entry["events"] else None,
            "duration_seconds": raw.total_seconds,
            "verified": out["verified"],
            "speedup": out["speedup"],
            "final_correctness_passes": out["final_correctness_passes"],
            "baseline_median_seconds": out["baseline_median_seconds"],
            "candidate_median_seconds": out["candidate_median_seconds"],
            "observed_speedup_band": out["observed_speedup_band"],
            "tool_calls": out["tool_calls"],
            "model_requests": out["model_requests"],
            **demonstration,
        }
    )
    listing_text = json.dumps(listing, ensure_ascii=False, separators=(",", ":")) + "\n"
    temporary = listing_path.with_suffix(".json.tmp")
    temporary.write_text(listing_text)
    os.replace(temporary, listing_path)
    hashes["demonstrations.json"] = digest(listing_path)
    manifest["files"].update(hashes)
    manifest.setdefault("demonstrations", []).append(
        {"id": raw.run_id, "task": task, "kind": DEMONSTRATION_KIND}
    )
    temporary = manifest_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(manifest, indent=2) + "\n")
    os.replace(temporary, manifest_path)
    return manifest
