"""Operator entry point for one approved M8–M9 SymPy task at a time."""

import argparse
import asyncio
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from perfpilot.adapters.swefficiency import sympy_task
from perfpilot.agents.openai_provider import OpenAIProvider
from perfpilot.agents.workflow import run_optimization
from perfpilot.evaluation import BaselinePreflight, baseline_preflight
from perfpilot.retrieval import RetrievalConfig, build_index
from perfpilot.retrieval.sie import SIEProvider, credentials, text_hash
from perfpilot.schemas.optimization import WorkflowConfig
from perfpilot.schemas.retrieval import InferenceConfig


def local_key() -> str:
    if os.environ.get("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"]
    for line in Path(".env.local").read_text().splitlines():
        if line.startswith("OPENAI_API_KEY="):
            return line.partition("=")[2].strip().strip('"').strip("'")
    raise ValueError("OpenAI key unavailable")


CORRECTED_24884_IMAGE = "sha256:f284988b4fb2039cb884ea7ae74eaa950604f82fb3a98e977a714ff1ff86eb37"


def authorize_corrected_run(
    out: Path, index: object, provider: SIEProvider, reuse: dict[str, int]
) -> None:
    """Consume the one approved run only after deterministic identity and budget checks."""
    from perfpilot.retrieval.engine import RetrievalIndex

    assert isinstance(index, RetrievalIndex)
    approved = json.loads((out / "live-authorization-manifest.json").read_text())
    if (
        approved.get("authorization_status") != "approved"
        or approved.get("approved_live_runs") != 1
    ):
        raise ValueError("One-run authorization manifest is not approved")
    if (
        approved["snapshot_id"] != index.snapshot.id
        or approved["index_id"] != index.id
        or approved["model_contract"]["model_key"] != provider.model_key
        or approved["corrected_image_id"] != CORRECTED_24884_IMAGE
        or approved["cache_hits"] != reuse["cache_hits"]
        or approved["cache_misses"] != reuse["cache_misses"]
        or approved["conservative_tokens_one_attempt"] != reuse["conservative_input_tokens"]
    ):
        raise ValueError("Approved source or embedding contract changed")
    representations = [text_hash(chunk.representation()) for chunk in index.chunks]
    aggregate = hashlib.sha256("".join(sorted(representations)).encode()).hexdigest()
    if aggregate != approved["representation_hashes_sha256"]:
        raise ValueError("Approved source representation hashes changed")
    budget = index.store.budget()
    llm_db = sqlite3.connect(
        Path("artifacts/llm-ledger.sqlite").resolve().as_uri() + "?mode=ro", uri=True
    )
    try:
        llm_exposure = llm_db.execute(
            "SELECT coalesce(sum(coalesce(settled,reserved)),0) FROM attempts"
        ).fetchone()[0]
    finally:
        llm_db.close()
    max_retrieval_tokens = 12 * 30 * (8192 + 8192 + 512)
    max_retrieval_usd = max_retrieval_tokens * 0.0425 / 1_000_000 + 12 * 0.00001
    encode_tokens = 2 * reuse["conservative_input_tokens"]
    encode_usd = 2 * (
        reuse["conservative_input_tokens"] * 0.06 / 1_000_000 + reuse["minimum_requests"] * 0.00001
    )
    if (
        budget["conservative_input_tokens"] + encode_tokens + max_retrieval_tokens > 100_000_000
        or budget["settled_plus_reserved_usd"] + encode_usd + max_retrieval_usd > 5
        or budget["http_attempts"] + 2 * reuse["minimum_requests"] + 12 > 3000
        or llm_exposure + 10 > 20
    ):
        raise ValueError("Approved token, request or financial reservations cannot fit")
    consumption = out / "live-run-consumed.json"
    with consumption.open("x") as stream:
        json.dump(
            {
                "task": approved["task"],
                "snapshot_id": index.snapshot.id,
                "approved_manifest": str(out / "live-authorization-manifest.json"),
                "status": "consumed_before_dispatch",
                "pre_dispatch_budget": budget,
                "llm_exposure_usd": llm_exposure,
                "max_encode_tokens": encode_tokens,
                "max_retrieval_tokens": max_retrieval_tokens,
                "max_encode_reservation_usd": encode_usd,
                "max_retrieval_reservation_usd": max_retrieval_usd,
            },
            stream,
            indent=2,
        )


async def run(task: str, authorize_live: bool, corrected: bool, reuse_baseline: bool) -> None:
    if corrected and task != "sympy__sympy-24884":
        raise ValueError("Dependency correction is approved only for task 24884")
    artifact_name = task + "-corrected" if corrected else task
    spec = sympy_task(task, artifact_dir=Path("artifacts/m8-m9") / artifact_name)
    if corrected:
        spec.environment.image = CORRECTED_24884_IMAGE
    out = spec.environment.artifact_dir
    out.mkdir(parents=True, exist_ok=True)
    baseline_path = out / "baseline-preflight.json"
    if authorize_live or reuse_baseline:
        baseline = BaselinePreflight.model_validate_json(baseline_path.read_text())
        if baseline.task != task:
            raise ValueError("Baseline preflight task mismatch")
    else:
        baseline = await baseline_preflight(spec)
        baseline_path.write_text(baseline.model_dump_json(indent=2) + "\n")
    if not baseline.valid:
        print(baseline.model_dump_json(indent=2))
        return
    if task.endswith("26710") and (
        baseline.variability is None
        or baseline.variability > 0.05
        or baseline.median_aggregate_seconds is None
        or baseline.median_aggregate_seconds < 1.0
        or baseline.execution_seconds > 600
    ):
        print("Baseline protocol requires review before candidate generation")
        return
    config = RetrievalConfig(source_roots=["sympy"])
    index = await build_index(spec, config)
    search = None
    model = None
    try:
        url, key = credentials(Path(".env.local"))
        token_limit = 100_000_000 if corrected else 75_000_000
        attempts = 2 if corrected else 3
        search = SIEProvider(
            index.store,
            url,
            key,
            config=InferenceConfig(token_limit=token_limit, attempts=attempts),
        )
        await search.preflight()
        reuse = index.embedding_preflight(search)
        manifest = {
            "task": task,
            "revision": spec.revision,
            "snapshot_id": index.snapshot.id,
            "index_id": index.id,
            "provider": "openai",
            "model": "gpt-6.2-sol",
            "reasoning": "medium",
            "source_roots": ["sympy"],
            "embedding": reuse,
            "llm_run_usd": 10,
            "llm_cumulative_usd": 20,
            "sie_cumulative_usd": 5,
            "sie_tokens_cumulative": token_limit,
            "sie_ledger": index.store.budget(),
            "authorized_live_runs": 1 if authorize_live else 0,
        }
        (out / "source-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        print(json.dumps(manifest, indent=2))
        if not authorize_live:
            return
        if corrected:
            authorize_corrected_run(out, index, search, reuse)
        elif (
            reuse["conservative_input_tokens"] + index.store.budget()["conservative_input_tokens"]
            > token_limit
        ):
            raise ValueError("SIE token allowance insufficient for indexing")
        search.approve([chunk.representation() for chunk in index.chunks], [])
        indexed = await index.embed(search)
        if indexed.state != "ready":
            raise RuntimeError("Dense index incomplete; no autonomous run")
        cfg = WorkflowConfig(model="gpt-6.2-sol", sie_token_allowance=token_limit)
        model = OpenAIProvider(
            local_key(),
            model=cfg.model,
            run_limit=cfg.llm_run_usd,
            cumulative_limit=cfg.llm_cumulative_usd,
        )
        result = await run_optimization(
            spec, index, model, config=cfg, retrieval=search, live_approved=True
        )
        print(result.model_dump_json(indent=2))
    finally:
        if model is not None:
            await model.close()
        if search is not None:
            await search.close()
        index.store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=["sympy__sympy-26710", "sympy__sympy-24884"])
    parser.add_argument("--authorize-live", action="store_true")
    parser.add_argument("--dependency-corrected", action="store_true")
    parser.add_argument("--reuse-baseline", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.task, args.authorize_live, args.dependency_corrected, args.reuse_baseline))
