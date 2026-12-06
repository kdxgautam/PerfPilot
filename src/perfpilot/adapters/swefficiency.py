"""Sanitized, operator-owned configuration for the one authorized cached task.

No evaluation harness imports, dataset-wide rows, reference patches or solution access.
"""

import hashlib
import json
from pathlib import Path

from perfpilot.schemas.benchmarking import BenchmarkSpec, PerformanceConfig
from perfpilot.schemas.execution import EnvironmentConfig, PullPolicy

# SymPy tests import `raises`, `skip` and `XFAIL` from these modules; a candidate that edits
# them could change test outcomes without touching a test file.
SYMPY_TEST_SUPPORT = ["sympy/testing", "sympy/utilities/pytest.py"]

# The explicit operator allowlist; adapter data files are never discovered dynamically.
APPROVED_TASKS = ("sympy__sympy-26063", "sympy__sympy-26710", "sympy__sympy-24884")


def sympy_26063(*, artifact_dir: Path = Path("artifacts/sympy-m2")) -> BenchmarkSpec:
    return sympy_task("sympy__sympy-26063", artifact_dir=artifact_dir)


def sympy_task(task: str, *, artifact_dir: Path) -> BenchmarkSpec:
    if task not in APPROVED_TASKS:
        raise ValueError("Unapproved benchmark task")
    data = json.loads(
        Path(__file__)
        .with_name("data")
        .joinpath(task.replace("sympy__", "").replace("-", "_") + ".json")
        .read_text()
    )
    if data["instance_id"] != task or data["repo"] != "sympy/sympy":
        raise ValueError("Invalid projected task identity")
    workload = data["workload"]
    # The sanitized dataset contains a top-level timeit harness. Only load its callable definition.
    source, separator, _ = workload.partition("\nruntimes = timeit.repeat(")
    if not separator:
        raise ValueError("Unexpected trusted workload format")
    setup_name = "setup" if task != "sympy__sympy-26063" else None
    if setup_name and "def setup():" not in source:
        raise ValueError("Missing trusted setup callable")
    return BenchmarkSpec(
        benchmark_id=data["instance_id"],
        repository=data["repo"],
        revision=data["base_commit"],
        environment=EnvironmentConfig(
            image=f"ghcr.io/swefficiency/swefficiency-images:{task}",
            repository_dir="/testbed",
            python_executable="/opt/miniconda3/envs/testbed/bin/python",
            writable_paths=["sympy"],
            protected_paths=[
                *EnvironmentConfig.model_fields["protected_paths"].get_default(
                    call_default_factory=True
                ),
                *SYMPY_TEST_SUPPORT,
            ],
            pull_policy=PullPolicy.NEVER,
            artifact_dir=artifact_dir,
        ),
        workload_source=source + "\n",
        workload_setup_callable=setup_name,
        performance=PerformanceConfig(
            iterations=1000 if task == "sympy__sympy-26710" else 1,
            setup_each_iteration=task == "sympy__sympy-26710",
        ),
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
