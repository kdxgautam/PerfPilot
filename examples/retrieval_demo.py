"""Operator retrieval demo; --live explicitly enables approved public SIE transmission.

Use the same --storage for every M4 live run to preserve the cumulative $5 ledger.
--index resumes a persisted corpus without exporting or embedding completed batches again.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

from perfpilot.adapters.swefficiency import sympy_26063
from perfpilot.benchmarking.storage import MeasurementLease
from perfpilot.retrieval import RetrievalConfig, RetrievalIndex, build_context, build_index
from perfpilot.retrieval.engine import profile_plan
from perfpilot.retrieval.evaluation import evaluate, load_evaluation
from perfpilot.retrieval.sie import SIEProvider, credentials
from perfpilot.retrieval.snapshot import validate_snapshot
from perfpilot.retrieval.storage import Store
from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig
from perfpilot.schemas.profiling import ProfileResult
from perfpilot.schemas.retrieval import InferenceConfig


async def main(args: argparse.Namespace) -> None:
    spec = (
        sympy_26063(artifact_dir=Path("artifacts/sympy-m4"))
        if args.sympy
        else BenchmarkSpec(
            benchmark_id="profile-fixture",
            repository="fixture",
            revision="m3",
            environment=EnvironmentConfig(
                image="perfpilot-fixture:m3",
                repository_dir="/testbed",
                pull_policy="never",
                artifact_dir=Path("artifacts/m4-fixture"),
            ),
            workload_source=(
                "from src.profile_work import wrapper\ndef workload():\n    wrapper()\n"
            ),
            test_commands=[["tests/test_algorithm.py"]],
        )
    )
    cfg = RetrievalConfig(
        source_roots=["sympy"] if args.sympy else ["src"],
        storage_dir=args.storage,
        batch_size=args.batch_size,
        concurrency=args.concurrency,
        indexing_timeout=args.timeout,
    )
    if args.index:
        async with MeasurementLease():
            index = RetrievalIndex(Store(cfg.storage_dir, cfg.storage_bytes), args.index, cfg)
            validate_snapshot(index.snapshot, spec, cfg)
    else:
        index = await build_index(spec, cfg)
    provider = None
    monitor = None
    start = time.monotonic()
    report = {"index_id": index.id, "snapshot_id": index.snapshot.id}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = load_evaluation(Path("tests/fixtures/retrieval/evaluation.json"))
        corpus = "sympy" if args.sympy else "fixture"
        profile = (
            ProfileResult.model_validate_json(args.profile.read_text()) if args.profile else None
        )
        if args.live:
            url, key = credentials(args.credentials)
            provider = SIEProvider(
                index.store,
                url,
                key,
                concurrency=cfg.concurrency,
                config=InferenceConfig(token_limit=args.token_limit),
            )
            report["models"] = await provider.preflight()
            queries = [q["query"] for q in data["queries"] if q["corpus"] == corpus]
            async with MeasurementLease():
                if profile:
                    queries += profile_plan(index, spec, profile)["queries"]
                provider.approve([c.representation() for c in index.chunks], queries)

            async def progress() -> None:
                while True:
                    print(
                        json.dumps(
                            {
                                "embedded": len(index.store.linked(index.id)),
                                "chunks": len(index.chunks),
                                "elapsed_seconds": time.monotonic() - start,
                                "budget": index.store.budget(),
                            }
                        ),
                        flush=True,
                    )
                    await asyncio.sleep(30)

            monitor = asyncio.create_task(progress())
            manifest = await index.embed(provider)
            report["manifest"] = manifest.model_dump(mode="json")
            if manifest.state != "ready":
                report["resumable"] = True
                raise SystemExit(2)
        if args.evaluate:
            report["evaluation"] = await evaluate(index, corpus, data, provider)
        if profile:
            context = await build_context(index, spec, profile, provider)
            report["context"] = context.model_dump(mode="json")
        report["manifest"] = index.store.manifest(index.id).model_dump(mode="json")
        if args.live and (
            (
                args.evaluate
                and any(
                    not row["all_requested_configuration_complete"]
                    for row in report["evaluation"]["averages"].values()
                )
            )
            or (profile and any(r["status"] != "complete" for r in context.retrieval))
        ):
            report["degraded"] = True
            raise SystemExit(3)
    except BaseException as error:
        report["error"] = type(error).__name__
        raise
    finally:
        if monitor:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        if provider:
            await provider.client.close()
        report.update(
            seconds=time.monotonic() - start,
            budget=index.store.budget(),
            storage_bytes=index.store.size(),
        )
        args.output.write_text(json.dumps(report, indent=2))
        print(
            json.dumps(
                {k: v for k, v in report.items() if k not in {"models", "evaluation", "context"}},
                indent=2,
            ),
            flush=True,
        )
        index.store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sympy", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--evaluate", action="store_true")
    parser.add_argument("--index")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--credentials", type=Path, default=Path(".env.local"))
    parser.add_argument("--storage", type=Path, default=Path("artifacts/retrieval"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/m4-demo.json"))
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=3600)
    parser.add_argument("--token-limit", type=int, default=50000000)
    asyncio.run(main(parser.parse_args()))
