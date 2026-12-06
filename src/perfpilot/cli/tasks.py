"""Explicit task catalog for the CLI: the local fixture plus the approved SymPy tasks."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from perfpilot.adapters.fixture import FIXTURE_IMAGE, FIXTURE_TASK
from perfpilot.adapters.swefficiency import APPROVED_TASKS
from perfpilot.cli.codes import UsageError
from perfpilot.cli.settings import ARTIFACT_ROOT

if TYPE_CHECKING:
    from perfpilot.schemas.benchmarking import BenchmarkSpec


@dataclass(frozen=True)
class Task:
    id: str
    kind: str
    image: str
    offline_optimize: bool
    note: str


TASKS = {
    FIXTURE_TASK: Task(
        FIXTURE_TASK,
        "local_fixture",
        FIXTURE_IMAGE,
        True,
        "Controlled fixture; scripted model responses with real Docker verification. "
        "Local image preparation allowed (no pulls).",
    ),
    **{
        task: Task(
            task,
            "sympy_benchmark",
            f"ghcr.io/swefficiency/swefficiency-images:{task}",
            False,
            "Real SymPy task. New image preparation requires an operator approval file; "
            "live optimization is not enabled in this CLI.",
        )
        for task in APPROVED_TASKS
    },
}


def get_task(task_id: str) -> Task:
    if task_id not in TASKS:
        raise UsageError(f"Unknown task {task_id!r}; run `perfpilot tasks` for the allowlist")
    return TASKS[task_id]


def artifact_dir(task_id: str, root: Path = ARTIFACT_ROOT) -> Path:
    return root / get_task(task_id).id


def build_spec(task_id: str, root: Path = ARTIFACT_ROOT) -> BenchmarkSpec:
    task = get_task(task_id)
    if task.kind == "local_fixture":
        from perfpilot.adapters.fixture import algorithmic_fixture

        return algorithmic_fixture(artifact_dir=artifact_dir(task.id, root))
    from perfpilot.adapters.swefficiency import sympy_task

    return sympy_task(task.id, artifact_dir=artifact_dir(task.id, root))
