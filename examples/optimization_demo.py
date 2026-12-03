"""Offline algorithmic fixture, or explicit operator-authorized live validation."""

import argparse
import asyncio
import difflib
import hashlib
import os
from pathlib import Path

from perfpilot.adapters.swefficiency import sympy_26063
from perfpilot.agents.openai_provider import OpenAIProvider
from perfpilot.agents.provider import GeminiProvider
from perfpilot.agents.workflow import run_optimization
from perfpilot.retrieval import RetrievalConfig, RetrievalIndex, build_index
from perfpilot.retrieval.sie import SIEProvider, credentials
from perfpilot.retrieval.storage import Store
from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig
from perfpilot.schemas.optimization import WorkflowConfig
from perfpilot.schemas.retrieval import InferenceConfig


class FakeProvider:
    """Scripted offline evidence, never used for live autonomy."""

    requests = 0

    def __init__(self, index, profile):
        self.index = index
        self.profile = profile

    async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
        self.requests += 1
        chunk = next(c for c in self.index.chunks if c.qualified_name == "unique_members")
        if schema.__name__ == "InvestigationResult":
            # The fixture response is scripted and is never presented as live discovery.
            source_id = next(
                f.identity.id
                for f in self.profile.report.functions
                if f.identity.name == "unique_members"
            )
            return schema.model_validate(
                {
                    "bottleneck": "Repeated linear membership on integer inputs",
                    "observations": ["Membership scans the growing list"],
                    "hypotheses": [
                        {
                            "id": "fixture-h1",
                            "observation": "Repeated membership",
                            "mechanism": "Use a hash table for plain integers",
                            "risk": "Preserve equality and unhashable inputs",
                            "function_ids": [source_id],
                            "chunk_ids": [chunk.id],
                        }
                    ],
                    "uncertainty": "Scripted fixture finding",
                    "termination_reason": "fixture",
                }
            )
        old = next(f.content for f in self.index.snapshot.files if f.path == chunk.path)
        new = old.replace(
            "    seen = []\n",
            "    items = list(items)\n"
            "    if all(type(item) is int for item in items):\n"
            "        return list(dict.fromkeys(items))\n"
            "    seen = []\n",
        )
        diff = "diff --git a/src/algorithmic.py b/src/algorithmic.py\n" + "".join(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                new.splitlines(keepends=True),
                fromfile="a/src/algorithmic.py",
                tofile="b/src/algorithmic.py",
            )
        )
        return schema.model_validate(
            {
                "hypothesis_id": "fixture-h1",
                "rationale": "Fast path for ordinary integers",
                "patch": diff,
                "preservation": "Generic equality fallback remains",
                "risks": "None",
            }
        )


async def main(args):
    cfg = WorkflowConfig(model="gpt-6.2-sol" if args.provider == "openai" else "gemini-4-neon")
    if args.live and not args.authorize_live:
        print(
            f"Live authorization required: {cfg.model} via {args.provider}; "
            "public fixture/SymPy source; "
            "trusted SIE query broker; $10 LLM/run, $20 LLM cumulative, $5 SIE cumulative; "
            "75 million cumulative SIE conservative tokens; "
            "one fixture or SymPy run per invocation."
        )
        return
    spec = (
        sympy_26063(artifact_dir=Path("artifacts/m5-sympy"))
        if args.sympy
        else BenchmarkSpec(
            benchmark_id="algorithmic-fixture-v2",
            repository="fixture",
            revision="m5",
            environment=EnvironmentConfig(
                image="perfpilot-fixture:m5",
                repository_dir="/testbed",
                pull_policy="never",
                artifact_dir=Path("artifacts/m5-fixture"),
            ),
            workload_source=(
                "from src.algorithmic import unique_members\n"
                "def workload():\n    unique_members(range(50000))\n"
            ),
            test_commands=[["tests/test_algorithmic.py"]],
            cache_dir=Path("artifacts/m5-fixture/baselines-v2"),
        )
    )
    retrieval_cfg = RetrievalConfig(
        source_roots=["sympy"] if args.sympy else ["src"],
        storage_dir=Path("artifacts/retrieval")
        if args.live or args.sympy
        else Path(
            "artifacts/m5-fixture/index-"
            + hashlib.sha256(spec.workload_source.encode()).hexdigest()[:12]
        ),
    )
    if args.sympy:
        index = RetrievalIndex(
            Store(retrieval_cfg.storage_dir),
            "1f76e5bda0d6966398782324110f1332c85a6c812532af950e098d6e0718117a",
            retrieval_cfg,
        )
    else:
        index = await build_index(spec, retrieval_cfg)
    search = None
    model = None
    try:
        if args.live:
            url, key = credentials(Path(".env.local"))
            search = SIEProvider(
                index.store, url, key, config=InferenceConfig(token_limit=cfg.sie_token_allowance)
            )
            await search.preflight()
            search.approve([c.representation() for c in index.chunks], [])
            if not args.sympy:
                manifest = await index.embed(search)
                if manifest.state != "ready":
                    raise RuntimeError("Fixture index remains resumable")
            settings = {}
            for line in Path(".env.local").read_text().splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    key_name, value = line.split("=", 1)
                    settings[key_name.strip()] = value.strip().strip('"').strip("'")
            if args.provider == "openai":
                model = OpenAIProvider(
                    os.environ.get("OPENAI_API_KEY") or settings["OPENAI_API_KEY"],
                    model=cfg.model,
                    run_limit=cfg.llm_run_usd,
                    cumulative_limit=cfg.llm_cumulative_usd,
                )
            else:
                model = GeminiProvider(
                    settings["GOOGLE_CLOUD_PROJECT"],
                    model=cfg.model,
                    run_limit=cfg.llm_run_usd,
                    cumulative_limit=cfg.llm_cumulative_usd,
                )
        else:
            if args.sympy:
                raise ValueError("Offline scripted demonstration is fixture-only")
            from perfpilot.profiling import profile_workload

            profile = await profile_workload(spec)
            model = FakeProvider(index, profile)
        result = await run_optimization(
            spec,
            index,
            model,
            config=cfg,
            retrieval=search,
            profile=profile if not args.live else None,
            live_approved=args.authorize_live,
        )
        print(result.model_dump_json(indent=2))
    finally:
        if isinstance(model, (GeminiProvider, OpenAIProvider)):
            await model.close()
        if search is not None:
            await search.close()
        index.store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sympy", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--authorize-live", action="store_true")
    parser.add_argument("--provider", choices=["gemini", "openai"], default="gemini")
    asyncio.run(main(parser.parse_args()))
