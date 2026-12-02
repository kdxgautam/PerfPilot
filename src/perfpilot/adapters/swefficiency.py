"""Sanitized, operator-owned configuration for the one authorized cached task.

No evaluation harness imports, dataset-wide rows, reference patches or solution access.
"""

import hashlib
import json
from pathlib import Path

from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig, PullPolicy


def sympy_26063(*, artifact_dir: Path = Path("artifacts/sympy-m2")) -> BenchmarkSpec:
    data = json.loads(Path(__file__).with_name("data").joinpath("sympy_26063.json").read_text())
    workload = data["workload"]
    # The sanitized dataset contains a top-level timeit harness. Only load its callable definition.
    source, separator, _ = workload.partition("\nruntimes = timeit.repeat(")
    if not separator:
        raise ValueError("Unexpected trusted workload format")
    return BenchmarkSpec(
        benchmark_id=data["instance_id"],
        repository=data["repo"],
        revision=data["base_commit"],
        environment=EnvironmentConfig(
            image="ghcr.io/swefficiency/swefficiency-images:sympy__sympy-26063",
            repository_dir="/testbed",
            python_executable="/opt/miniconda3/envs/testbed/bin/python",
            writable_paths=["sympy"],
            pull_policy=PullPolicy.NEVER,
            artifact_dir=artifact_dir,
        ),
        workload_source=source + "\n",
        test_commands=[sorted(data["covering_tests"])],
        historical_pass_to_pass=data["PASS_TO_PASS"],
        cache_dir=artifact_dir / "baselines",
        provenance={
            "dataset": "swefficiency/swefficiency",
            "version": data["version"],
            "workload_sha256": hashlib.sha256(workload.encode()).hexdigest(),
            "fields": "instance_id,repo,version,base_commit,workload,covering_tests,PASS_TO_PASS",
        },
    )
