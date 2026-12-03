"""Fresh-baseline operator export through the existing M1 trusted-report boundary."""

from __future__ import annotations

import hashlib
import inspect
import json
import time
from pathlib import Path, PurePosixPath
from typing import Any

from perfpilot.benchmarking.engine import load_report
from perfpilot.benchmarking.storage import MeasurementLease
from perfpilot.execution import CommandSpec, container_helper
from perfpilot.execution.docker import DockerExecutionEnvironment
from perfpilot.retrieval import snapshot_runner
from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.profiling import ProfileResult
from perfpilot.schemas.retrieval import RetrievalConfig, SourceFile, SourceSnapshot


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        ).encode()
    ).hexdigest()


def policy_for(spec: BenchmarkSpec) -> dict[str, Any]:
    return spec.environment.model_dump(
        include={"writable_paths", "protected_paths", "inaccessible_paths", "excluded_image_paths"}
    )


def snapshot_identity(snapshot: SourceSnapshot) -> str:
    return digest(
        {
            "benchmark": snapshot.benchmark_id,
            "repository": snapshot.repository,
            "revision": snapshot.revision,
            "original_image": snapshot.original_image_id,
            "policy": snapshot.policy,
            "roots": snapshot.source_roots,
            "excludes": snapshot.source_excludes,
            "files": [(f.path, f.sha256, f.editable) for f in snapshot.files],
        }
    )


def validate_snapshot(
    snapshot: SourceSnapshot, spec: BenchmarkSpec, config: RetrievalConfig
) -> None:
    if (
        snapshot.id != snapshot_identity(snapshot)
        or snapshot.benchmark_id != spec.benchmark_id
        or snapshot.repository != spec.repository
        or snapshot.revision != spec.revision
        or snapshot.policy != policy_for(spec)
        or snapshot.source_roots != config.source_roots
        or snapshot.source_excludes != config.source_excludes
        or snapshot.workload_sha256 != hashlib.sha256(spec.workload_source.encode()).hexdigest()
    ):
        raise ValueError("Snapshot identity, policy or source scope mismatch")
    validate_files(
        json.dumps({"complete": True, "files": [f.model_dump() for f in snapshot.files]}),
        spec,
        config,
    )


def export_environment(spec: BenchmarkSpec, config: RetrievalConfig) -> DockerExecutionEnvironment:
    policy = (
        "from __future__ import annotations\nimport os,fnmatch\n"
        "from pathlib import PurePosixPath\nfrom typing import Any\n"
    )
    policy += "\n\n".join(
        inspect.getsource(f)
        for f in (
            container_helper.relative_path,
            container_helper.matches,
            container_helper.check_policy,
            container_helper.open_relative,
        )
    )
    settings = config.model_dump(exclude={"storage_dir"})
    settings["policy"] = policy_for(spec)
    isolated = spec.environment.model_copy(deep=True)
    isolated.environment = {}
    isolated.public_environment_keys = set()
    return DockerExecutionEnvironment(
        isolated,
        verification_bundle={
            "source_runner.py": Path(snapshot_runner.__file__).read_text(),
            "source_policy.py": policy,
            "settings.json": json.dumps(settings),
        },
        report_limit=config.export_bytes,
    )


def validate_files(raw: str, spec: BenchmarkSpec, config: RetrievalConfig) -> dict[str, Any]:
    result = load_report(raw)
    if result.get("complete") is not True or len(raw.encode()) > config.export_bytes:
        raise ValueError("Incomplete source export")
    files = [SourceFile.model_validate(f) for f in result["files"]]
    if not files or len(files) > config.max_files or len({f.path for f in files}) != len(files):
        raise ValueError("Invalid source file count")
    policy = policy_for(spec)
    for f in files:
        container_helper.check_policy(f.path, policy)
        if (
            not any(PurePosixPath(f.path).is_relative_to(root) for root in config.source_roots)
            or not f.path.endswith(".py")
            or container_helper.matches(
                f.path,
                [
                    *policy["protected_paths"],
                    *policy["inaccessible_paths"],
                    *config.source_excludes,
                ],
            )
        ):
            raise ValueError("Source export violates approved scope")
        data = f.content.encode(f.encoding)
        if (
            len(data) != f.byte_count
            or len(data) > config.max_file_bytes
            or hashlib.sha256(data).hexdigest() != f.sha256
            or len(f.content.splitlines()) != f.lines
        ):
            raise ValueError("Source hash/size mismatch")
        editable = True
        try:
            container_helper.check_policy(f.path, policy, write=True)
        except ValueError:
            editable = False
        if f.editable != editable:
            raise ValueError("Invalid editability")
    if sum(f.byte_count for f in files) > config.max_source_bytes:
        raise ValueError("Corpus size exceeded")
    result["files"] = files
    return result


async def acquire_snapshot(spec: BenchmarkSpec, config: RetrievalConfig) -> SourceSnapshot:
    env = export_environment(spec, config)
    start = time.monotonic()
    async with MeasurementLease() as lease:
        acquired = time.monotonic()
        async with env:
            prepared = time.monotonic()
            execution, raw, retrieval = await env.execute_with_report(
                CommandSpec(
                    args=[
                        env.config.python_executable,
                        "-B",
                        "-I",
                        "-S",
                        "/opt/perfpilot-verification/source_runner.py",
                        "{report_path}",
                    ],
                    timeout=config.export_timeout,
                )
            )
            if execution.exit_code != 0 or execution.timed_out or not raw:
                raise ValueError("Source export failed: " + execution.stderr[-1500:])
            result = validate_files(raw, spec, config)
            files = result["files"]
            identity = {
                "benchmark": spec.benchmark_id,
                "repository": spec.repository,
                "revision": spec.revision,
                "original_image": env.original_image_id,
                "policy": policy_for(spec),
                "roots": config.source_roots,
                "excludes": config.source_excludes,
                "files": [(f.path, f.sha256, f.editable) for f in files],
            }
            cleanup_start = time.monotonic()
        return SourceSnapshot(
            id=digest(identity),
            benchmark_id=spec.benchmark_id,
            repository=spec.repository,
            revision=spec.revision,
            original_image_id=str(env.original_image_id),
            prepared_image_id=str(env.prepared_image_id),
            workload_sha256=hashlib.sha256(spec.workload_source.encode()).hexdigest(),
            policy=policy_for(spec),
            source_roots=config.source_roots,
            source_excludes=config.source_excludes,
            files=files,
            skipped=result["skipped"],
            overhead={
                "total_seconds": time.monotonic() - start,
                "lease_wait_seconds": lease.wait_seconds,
                "preparation_seconds": prepared - acquired,
                "command_seconds": execution.duration_seconds,
                "retrieval_seconds": retrieval,
                "cleanup_seconds": time.monotonic() - cleanup_start,
                "export_bytes": len(raw.encode()),
                "cleanup_confirmed": env.container_id is None,
            },
        )


def validate_profile(snapshot: SourceSnapshot, spec: BenchmarkSpec, profile: ProfileResult) -> None:
    if (
        profile.report is None
        or profile.status not in {"succeeded", "partial"}
        or profile.original_image_id != snapshot.original_image_id
        or profile.revision != snapshot.revision
        or profile.repository != snapshot.repository
        or profile.benchmark_id != snapshot.benchmark_id
        or profile.workload_sha256 != snapshot.workload_sha256
        or spec.revision != snapshot.revision
        or spec.repository != snapshot.repository
        or spec.benchmark_id != snapshot.benchmark_id
        or hashlib.sha256(spec.workload_source.encode()).hexdigest() != snapshot.workload_sha256
        or policy_for(spec) != snapshot.policy
    ):
        raise ValueError("Profile and source provenance are incompatible")
    # M3 did not persist a policy digest. Independently revalidate every mapped function
    # against the operator spec used for this original-image snapshot.
    files = {f.path: f for f in snapshot.files}
    for function in profile.report.functions:
        i = function.identity
        if (
            i.repository_path in files
            and files[i.repository_path].editable != i.potentially_editable
        ):
            raise ValueError("M3 source editability disagrees with snapshot policy")
