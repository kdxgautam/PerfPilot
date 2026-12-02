"""Operator demonstration: fixture by default, cached official task with --sympy."""

import argparse
import asyncio
import difflib
import json
from pathlib import Path

from perfpilot.adapters.swefficiency import sympy_26063
from perfpilot.benchmarking import VerificationEngine
from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig


def make_patch(path: str, before: str, after: str) -> str:
    return f"diff --git a/{path} b/{path}\n" + "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


async def main(sympy: bool = False) -> None:
    from perfpilot.benchmarking.storage import MeasurementLease
    from perfpilot.execution import DockerExecutionEnvironment

    if sympy:
        spec = sympy_26063()
        path = "sympy/__init__.py"
        # Capture a safe original source file, never an evaluation patch or history.
        async with MeasurementLease():
            async with DockerExecutionEnvironment(spec.environment) as env:
                original = await env.read_file(path)
        patch = make_patch(path, original, original + "\n# PerfPilot harmless M2 verification\n")
    else:
        path = "src/algorithm.py"
        original = Path("tests/fixtures/benchmark/repo/src/algorithm.py").read_text()
        spec = BenchmarkSpec(
            benchmark_id="controlled-delay",
            repository="fixture",
            revision="m2",
            environment=EnvironmentConfig(
                image="perfpilot-fixture:m2",
                repository_dir="/testbed",
                pull_policy="never",
                artifact_dir=Path("artifacts/demo-m2"),
            ),
            workload_source=(
                "from src.algorithm import calculate\ndef workload():\n    calculate(100)\n"
            ),
            test_commands=[["tests/test_algorithm.py"]],
            cache_dir=Path("artifacts/demo-m2/baselines"),
        )
        patch = make_patch(path, original, original.replace("0.1", "0.02"))
    result = await VerificationEngine().verify_candidate(
        spec,
        patch,
        candidate_id="sympy-harmless" if sympy else "fixture-fast",
        refresh_baseline=True,
    )
    async with MeasurementLease():
        async with DockerExecutionEnvironment(spec.environment) as env:
            assert await env.read_file(path) == original
    print(
        json.dumps(
            {
                "verdict": result.comparison.verdict,
                "reasons": result.comparison.reasons,
                "baseline": result.baseline.performance.samples
                if result.baseline.performance
                else None,
                "candidate": result.performance.samples if result.performance else None,
                "comparison": result.comparison.model_dump(mode="json"),
                "baseline_correctness": result.baseline.correctness.model_dump(
                    exclude={"runs", "tests", "collected", "reconciliation"}
                ),
                "report": result.artifacts["report"],
                "restoration_verified": True,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--sympy", action="store_true", help="Use the cached authorized SymPy image"
    )
    asyncio.run(main(parser.parse_args().sympy))
