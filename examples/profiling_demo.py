"""Run one baseline profile: controlled fixture, or the cached SymPy task with --sympy."""

import argparse
import asyncio
import json
from pathlib import Path

from perfpilot.adapters.swefficiency import sympy_26063
from perfpilot.profiling import ProfileConfig, profile_workload
from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig


async def main(sympy: bool) -> None:
    spec = (
        sympy_26063(artifact_dir=Path("artifacts/sympy-m3"))
        if sympy
        else BenchmarkSpec(
            benchmark_id="profile-fixture",
            repository="fixture",
            revision="m3",
            environment=EnvironmentConfig(
                image="perfpilot-fixture:m3",
                repository_dir="/testbed",
                pull_policy="never",
                artifact_dir=Path("artifacts/profile-demo"),
            ),
            workload_source=(
                "from src.profile_work import wrapper\ndef workload():\n    wrapper()\n"
            ),
            test_commands=[["tests/test_algorithm.py"]],
        )
    )
    result = await profile_workload(spec, ProfileConfig())
    print(result.summary_text)
    report = result.report
    print(
        json.dumps(
            {
                "status": result.status,
                "error": result.error,
                "profile_bytes": report.report_bytes if report else None,
                "functions": len(report.functions) if report else 0,
                "edges": len(report.edges) if report else 0,
                "truncated": report.truncated if report else None,
                "coverage": report.retained_self_time_coverage if report else None,
                "overhead": result.overhead.model_dump(),
                "artifacts": result.artifacts,
            },
            indent=2,
        )
    )
    if result.status not in {"succeeded", "partial"}:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sympy", action="store_true")
    asyncio.run(main(parser.parse_args().sympy))
