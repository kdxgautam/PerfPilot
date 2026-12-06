"""The approved local algorithmic fixture (``perfpilot-fixture:m5``).

The specification matches ``examples/optimization_demo.py`` so the prepared-image identity is
unchanged; only the artifact and cache roots differ.
"""

from pathlib import Path

from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig, PullPolicy

FIXTURE_TASK = "algorithmic-fixture-v2"
FIXTURE_IMAGE = "perfpilot-fixture:m5"
FIXTURE_SOURCE_ROOTS = ["src"]


def algorithmic_fixture(*, artifact_dir: Path) -> BenchmarkSpec:
    return BenchmarkSpec(
        benchmark_id=FIXTURE_TASK,
        repository="fixture",
        revision="m5",
        environment=EnvironmentConfig(
            image=FIXTURE_IMAGE,
            repository_dir="/testbed",
            pull_policy=PullPolicy.NEVER,
            artifact_dir=artifact_dir,
        ),
        workload_source=(
            "from src.algorithmic import unique_members\n"
            "def workload():\n    unique_members(range(50000))\n"
        ),
        test_commands=[["tests/test_algorithmic.py"]],
        cache_dir=artifact_dir / "baselines",
    )
