"""Explicit task catalog for the CLI: the local fixture plus the approved SymPy tasks.

Operator repositories (M15) are not added to this catalog. They are resolved from a validated
TOML file each time, so a registered id can never be shadowed and nothing is discovered.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from perfpilot.adapters.fixture import FIXTURE_IMAGE, FIXTURE_TASK
from perfpilot.adapters.swefficiency import APPROVED_TASKS
from perfpilot.cli.codes import UsageError
from perfpilot.cli.settings import ARTIFACT_ROOT

if TYPE_CHECKING:
    from perfpilot.adapters.custom import CustomTarget
    from perfpilot.schemas.benchmarking import BenchmarkSpec


@dataclass(frozen=True)
class Task:
    id: str
    kind: str
    image: str
    offline_optimize: bool
    note: str
    # Set only for operator repositories, whose artifacts live under <root>/custom/<id>.
    artifacts: Path | None = None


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


def task_artifacts(task: Task, root: Path = ARTIFACT_ROOT) -> Path:
    return task.artifacts if task.artifacts is not None else artifact_dir(task.id, root)


def load_target(config: Path, root: Path, storage: Path | None = None) -> CustomTarget:
    """Validate an operator TOML file; registered ids cannot be reused."""
    from perfpilot.adapters.custom import CustomConfigError, load_custom

    try:
        target = load_custom(config, artifact_root=root, storage_dir=storage)
    except CustomConfigError as error:
        raise UsageError(f"{config}: {error}") from None
    if target.id in TASKS:
        raise UsageError(f"Custom task id {target.id!r} collides with a registered task")
    return target


def custom_task(target: CustomTarget) -> Task:
    from perfpilot.adapters.custom import KIND

    return Task(
        target.id,
        KIND,
        target.image_reference,
        False,
        "Operator repository from a TOML config. Every image preparation, source "
        "transmission and live run needs its own operator approval.",
        target.spec.environment.artifact_dir,
    )


def resolve(
    task_id: str | None, config: Path | None, root: Path = ARTIFACT_ROOT
) -> tuple[Task, BenchmarkSpec]:
    """Exactly one of a registered task id or an operator config."""
    if (task_id is None) == (config is None):
        raise UsageError("Pass exactly one of --task or --config")
    if config is not None:
        target = load_target(config, root)
        return custom_task(target), target.spec
    task = get_task(str(task_id))
    return task, build_spec(task.id, root)
