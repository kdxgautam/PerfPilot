"""``perfpilot repo`` commands for operator-provided repositories (M15).

``repo check`` is read-only: it validates the TOML, inspects the operator's image without
running it, and reports which prepared images exist, using the same non-building probes as
``doctor``. It never builds, pulls, exports source or contacts a provider.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from perfpilot.cli.codes import ExitCode, Refused
from perfpilot.cli.output import Reporter
from perfpilot.cli.settings import Paths
from perfpilot.cli.tasks import custom_task, load_target


def inspect_image(reference: str) -> dict[str, Any] | None:
    """Local image metadata only; never pulls."""
    from contextlib import closing

    import docker
    from docker.errors import ImageNotFound

    with closing(docker.from_env(timeout=30)) as client:
        try:
            image = client.images.get(reference)
        except ImageNotFound:
            return None
        config = image.attrs.get("Config") or {}
        return {
            "id": image.id,
            "tags": list(image.tags),
            "working_dir": config.get("WorkingDir") or "",
            "volumes": sorted((config.get("Volumes") or {}).keys()),
            "onbuild": list(config.get("OnBuild") or []),
            "user": config.get("User") or "",
        }


async def snapshot_status(spec: Any, retrieval: Any) -> dict[str, Any]:
    from perfpilot.retrieval.snapshot import export_environment

    return dict(await export_environment(spec, retrieval).preparation_status())


def image_findings(target: Any, by_reference: dict[str, Any] | None) -> list[str]:
    """Every reason the operator image is not usable as pinned; empty means usable."""
    problems = []
    if by_reference is None:
        problems.append(
            f"Image {target.image_reference} is not present locally. Build it yourself "
            "(see docs/custom-repositories.md); PerfPilot never builds or pulls images."
        )
    elif by_reference["id"] != target.image_id:
        problems.append(
            f"Image {target.image_reference} is {by_reference['id']}, not the pinned "
            f"{target.image_id}. Review the rebuilt image, then update image.id."
        )
    if by_reference is not None:
        if by_reference["volumes"]:
            problems.append("Image declares VOLUME entries: " + ", ".join(by_reference["volumes"]))
        if by_reference["onbuild"]:
            problems.append("Image declares ONBUILD triggers")
    return problems


async def check(config: Path, paths: Paths, reporter: Reporter, runtime: Any) -> int:
    target = load_target(config, runtime.root, paths.retrieval)
    task = custom_task(target)
    inspect = runtime.extra.get("inspect_image", inspect_image)
    by_reference = inspect(target.image_reference)
    problems = image_findings(target, by_reference)
    spec, env = target.spec, target.spec.environment
    states: dict[str, dict[str, Any]] = {}
    if not problems:
        for purpose in ("verify", "profile"):
            states[purpose] = await runtime.preparation_status(spec, purpose)
        probe = runtime.extra.get("snapshot_status", snapshot_status)
        states["snapshot"] = await probe(spec, target.retrieval)
    rows = [
        f"task: {target.id} · {spec.repository} @ {spec.revision[:12]}",
        f"image: {target.image_reference} pinned to {target.image_id[:19]}…",
        f"repository: {env.repository_dir} · python {env.python_executable}",
        f"workload: {target.config.workload.file} · callable {spec.workload_callable}"
        + (f" · setup {spec.workload_setup_callable}" if spec.workload_setup_callable else ""),
        "tests: " + " | ".join(" ".join(selection) for selection in spec.test_commands),
        "writable: " + ", ".join(env.writable_paths),
        "protected (defaults plus config): " + ", ".join(env.protected_paths),
        "retrieval roots: " + ", ".join(target.retrieval.source_roots),
        f"minimum speedup: {spec.policy.minimum_speedup}× · samples "
        f"{spec.performance.min_samples}–{spec.performance.max_samples}, CV ≤ "
        f"{spec.performance.max_cv}",
        f"spec sha256: {target.spec_sha256}",
        f"artifacts: {task.artifacts}",
    ]
    for purpose, state in states.items():
        present = "present" if state.get("prepared_present") else "needs approval"
        key = str(state.get("prepared_key"))[:16]
        rows.append(f"prepared {purpose} image: {present} · key {key}…")
    rows += [f"PROBLEM: {p}" for p in problems]
    reporter.section("CUSTOM REPOSITORY CHECK (read-only)", rows)
    payload = {
        "task": target.id,
        "config_sha256": target.config_sha256,
        "workload_sha256": target.workload_sha256,
        "spec_sha256": target.spec_sha256,
        "image_reference": target.image_reference,
        "image_id": target.image_id,
        "image": by_reference,
        "preparation": {
            purpose: {
                "prepared_present": bool(state.get("prepared_present")),
                "prepared_key": state.get("prepared_key"),
            }
            for purpose, state in states.items()
        },
        "problems": problems,
    }
    if problems:
        raise Refused("Custom repository check failed: " + " ".join(problems), payload)
    reporter.result("repo check", ExitCode.OK, payload)
    return ExitCode.OK
