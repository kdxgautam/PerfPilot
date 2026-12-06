"""Operator-only baseline profiling, isolated from verification and baseline caches."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import math
import time
import uuid
from collections import Counter
from pathlib import Path, PurePosixPath

from perfpilot.benchmarking import runner as measurement_runner
from perfpilot.benchmarking.engine import load_report, valid_conditions
from perfpilot.benchmarking.storage import MeasurementLease
from perfpilot.execution import container_helper
from perfpilot.execution.docker import DockerExecutionEnvironment
from perfpilot.profiling import analysis, runner
from perfpilot.schemas.benchmarking import PUBLIC_ENV, BenchmarkSpec
from perfpilot.schemas.execution import CommandSpec
from perfpilot.schemas.profiling import (
    CallEdge,
    HotspotSummary,
    ProfileConfig,
    ProfileReport,
    ProfileResult,
    ProfileStatus,
    SourceKind,
)


def environment(spec: BenchmarkSpec, config: ProfileConfig) -> DockerExecutionEnvironment:
    env = spec.environment.model_copy(deep=True)
    env.environment = {**PUBLIC_ENV, **env.environment}
    env.public_environment_keys |= set(PUBLIC_ENV)
    import json

    policy = env.model_dump(include={"writable_paths", "protected_paths", "inaccessible_paths"})
    settings = {
        "environment": {k: env.environment[k] for k in PUBLIC_ENV},
        "profile": config.model_dump(),
        "gc_enabled": spec.performance.gc_enabled,
        "callable": spec.workload_callable,
        "setup_callable": spec.workload_setup_callable,
        "policy": policy,
    }
    # Reuse only M1's read-only path/policy functions, not its privileged maintenance dispatcher.
    source_policy = (
        "from __future__ import annotations\nimport os,fnmatch\n"
        "from pathlib import PurePosixPath\nfrom typing import Any\n\n"
    )
    source_policy += "\n\n".join(
        inspect.getsource(function)
        for function in (
            container_helper.relative_path,
            container_helper.matches,
            container_helper.check_policy,
            container_helper.open_relative,
        )
    )
    bundle = {
        "profile_runner.py": Path(runner.__file__).read_text(),
        "profile_analysis.py": Path(analysis.__file__).read_text(),
        "measurement_runner.py": Path(measurement_runner.__file__).read_text(),
        "source_policy.py": source_policy,
        "workload.py": spec.workload_source,
        "settings.json": json.dumps(settings),
    }
    return DockerExecutionEnvironment(
        env, verification_bundle=bundle, report_limit=config.max_report_bytes
    )


async def preparation_status(
    spec: BenchmarkSpec, config: ProfileConfig | None = None
) -> dict[str, object]:
    """Report whether profiling would prepare a new image, without building it."""
    spec, config = normalized(spec, config)
    return await environment(spec, config).preparation_status()


def normalized(
    spec: BenchmarkSpec, config: ProfileConfig | None
) -> tuple[BenchmarkSpec, ProfileConfig]:
    """The exact revalidation profiling applies; it fixes the prepared-image identity."""
    return (
        BenchmarkSpec.model_validate(spec.model_dump()),
        ProfileConfig.model_validate((config or ProfileConfig()).model_dump()),
    )


def close(left: float | None, right: float | None) -> bool:
    return (
        left is None
        and right is None
        or (
            left is not None
            and right is not None
            and math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-12)
        )
    )


def validate_report(
    raw: str, spec: BenchmarkSpec, config: ProfileConfig, root: str
) -> ProfileReport:
    report = ProfileReport.model_validate(load_report(raw))
    if (
        not report.report_complete
        or report.report_bytes != len(raw.encode())
        or report.report_bytes > config.max_report_bytes
        or report.requested_invocations != config.invocations
        or report.completed_invocations > report.requested_invocations
        or report.workload_completed
        != (report.completed_invocations == report.requested_invocations and report.error is None)
        or not valid_conditions(spec, report.conditions)
        or report.runtime_paths.get("repository") != [root]
        or report.runtime_paths.get("trusted") != ["/opt/perfpilot-verification"]
        or report.profiler.get("name") != "cProfile"
        or report.profiler.get("timer") != "default elapsed high-resolution timer"
        or report.profiler.get("python_version") != report.conditions.get("python")
        or set(report.runtime_paths) != {"repository", "trusted", "third_party", "standard_library"}
        or any(
            not PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts
            for paths in report.runtime_paths.values()
            for path in paths
        )
        or report.profiler.get("gc_enabled") != spec.performance.gc_enabled
        or report.profiler.get("thread_scope") != "calling_thread"
        or report.profiler.get("builtins") is not True
        or report.profiler.get("subcalls") is not True
    ):
        raise ValueError("Incomplete or inconsistent profiling metadata")
    functions = {f.identity.id: f for f in report.functions}
    if (
        len(functions) != len(report.functions)
        or len(functions) > config.max_functions
        or len(report.edges) > config.max_edges
    ):
        raise ValueError("Duplicate functions or report count limits exceeded")
    for function in report.functions:
        identity = function.identity
        key = identity.runtime_filename, identity.line, identity.name
        if identity.id != analysis.function_id(key):
            raise ValueError("Function identity mismatch")
        if (
            not close(
                function.self_per_total_call,
                function.self_seconds / function.total_calls if function.total_calls else None,
            )
            or not close(
                function.cumulative_per_primitive_call,
                function.cumulative_seconds / function.primitive_calls
                if function.primitive_calls
                else None,
            )
            or not close(
                function.self_time_fraction,
                function.self_seconds / report.total_profile_seconds
                if report.total_profile_seconds
                else None,
            )
        ):
            raise ValueError("Inconsistent derived function metrics")
        editable = False
        filename = identity.runtime_filename
        runtime = PurePosixPath(filename)
        if not runtime.is_absolute():
            runtime = PurePosixPath(root) / runtime
        unsafe = (
            not filename
            or filename.startswith("<")
            or ".." in runtime.parts
            or "\\" in filename
            or "\x00" in filename
        )
        if filename == "~":
            expected = SourceKind.BUILTIN
        elif unsafe:
            expected = SourceKind.UNKNOWN
        elif runtime.is_relative_to(PurePosixPath(root)):
            rel = runtime.relative_to(PurePosixPath(root)).as_posix()
            protected = container_helper.matches(
                rel,
                [".git", *spec.environment.protected_paths, *spec.environment.inaccessible_paths],
            )
            expected = SourceKind.PROTECTED if protected else SourceKind.REPOSITORY
        elif identity.resolved:
            expected = SourceKind.UNKNOWN
            for category, roots in (
                (SourceKind.TRUSTED, report.runtime_paths["trusted"]),
                (SourceKind.DEPENDENCY, report.runtime_paths["third_party"]),
                (SourceKind.STDLIB, report.runtime_paths["standard_library"]),
            ):
                if any(runtime.is_relative_to(PurePosixPath(path)) for path in roots):
                    expected = category
                    break
        else:
            expected = SourceKind.UNKNOWN
        if (
            identity.source_kind != expected
            or (identity.resolved and expected in {SourceKind.BUILTIN, SourceKind.UNKNOWN})
            or (
                identity.resolved
                and expected in {SourceKind.REPOSITORY, SourceKind.PROTECTED}
                and identity.repository_path is None
            )
        ):
            raise ValueError("Source classification does not match runtime paths")
        if identity.repository_path is not None:
            relative = container_helper.relative_path(identity.repository_path)
            path = PurePosixPath(identity.runtime_filename)
            if not path.is_absolute():
                path = PurePosixPath(root) / path
            if (
                ".." in path.parts
                or path != PurePosixPath(root) / relative
                or not identity.resolved
            ):
                raise ValueError("Unsafe repository source mapping")
            protected = container_helper.matches(
                relative,
                [".git", *spec.environment.protected_paths, *spec.environment.inaccessible_paths],
            )
            expected_kind = SourceKind.PROTECTED if protected else SourceKind.REPOSITORY
            if identity.source_kind != expected_kind:
                raise ValueError("Incorrect repository source classification")
            try:
                container_helper.check_policy(relative, spec.environment.model_dump(), write=True)
                editable = True
            except ValueError:
                pass
        if identity.potentially_editable != editable:
            raise ValueError("Source editability violates M1 policy")
    pairs = {(edge.caller_id, edge.callee_id) for edge in report.edges}
    if len(pairs) != len(report.edges) or any(
        a not in functions or b not in functions for a, b in pairs
    ):
        raise ValueError("Duplicate or dangling call edges")
    incoming_counts = Counter(edge.callee_id for edge in report.edges)
    outgoing_counts = Counter(edge.caller_id for edge in report.edges)
    incoming_calls: Counter[str] = Counter()
    for edge in report.edges:
        incoming_calls[edge.callee_id] += edge.total_calls
    for identifier, function in functions.items():
        incoming = incoming_counts[identifier]
        outgoing = outgoing_counts[identifier]
        if (
            # Each recorded call has at most one caller, including recursive calls.
            incoming_calls[identifier] > function.total_calls
            or incoming > function.caller_count
            or outgoing > function.callee_count
            or (
                not report.truncated
                and (incoming != function.caller_count or outgoing != function.callee_count)
            )
        ):
            raise ValueError("Inconsistent caller/callee counts")
    retained_self = math.fsum(f.self_seconds for f in report.functions)
    if (
        report.primitive_calls > report.total_calls
        or report.original_function_count != len(functions) + report.omitted_functions
        or report.original_edge_count != len(report.edges) + report.omitted_edges
        or report.truncated != bool(report.omitted_functions or report.omitted_edges)
        or bool(report.truncation_reasons) != report.truncated
        or report.ranking_scope != ("retained_evidence" if report.truncated else "original_profile")
        or retained_self > report.total_profile_seconds + 1e-9
        or sum(f.total_calls for f in report.functions) > report.total_calls
        or sum(f.primitive_calls for f in report.functions) > report.primitive_calls
        or not close(
            report.retained_self_time_coverage,
            min(1.0, retained_self / report.total_profile_seconds)
            if report.total_profile_seconds
            else None,
        )
    ):
        raise ValueError("Inconsistent profile totals or truncation evidence")
    if not report.truncated and (
        not close(retained_self, report.total_profile_seconds)
        or sum(f.total_calls for f in report.functions) != report.total_calls
        or sum(f.primitive_calls for f in report.functions) != report.primitive_calls
    ):
        raise ValueError("Full profile totals do not match functions")
    expected_rankings = analysis.rankings(
        [f.model_dump(mode="json") for f in report.functions], config.model_dump()
    )
    if report.rankings != expected_rankings:
        raise ValueError("Profile ranking mismatch")
    if report.workload_completed and (
        not report.profile_started or not report.original_function_count
    ):
        raise ValueError("Successful workload has no profiling evidence")
    if not report.profile_started and (
        report.original_function_count
        or report.original_edge_count
        or report.completed_invocations
        or report.profile_elapsed_seconds
    ):
        raise ValueError("Unstarted profiler has statistics")
    return report


def summarize(
    report: ProfileReport, config: ProfileConfig
) -> tuple[list[HotspotSummary], str, bool]:
    functions = {f.identity.id: f for f in report.functions}
    raw_functions = {key: value.model_dump(mode="json") for key, value in functions.items()}
    edges = [edge.model_dump(mode="json") for edge in report.edges]
    summaries = []
    text = [
        f"Profile: {report.ranking_scope}; "
        f"{report.total_profile_seconds:.6f}s recorded elapsed time; "
        f"{report.total_calls} calls ({report.primitive_calls} primitive).",
        f"Retained {len(functions)}/{report.original_function_count} functions and "
        f"{len(edges)}/{report.original_edge_count} edges. "
        f"Workload completed: {report.workload_completed}.",
    ]
    for identifier in analysis.seed_ids(report.rankings):
        function = functions[identifier]
        reasons = [
            f"{name}: {ids.index(identifier) + 1}"
            for name, ids in report.rankings.items()
            if identifier in ids
        ]
        callers, callees = analysis.context(identifier, raw_functions, edges, config.model_dump())
        summaries.append(
            HotspotSummary(
                function=function,
                ranking_reasons=reasons,
                callers=[CallEdge.model_validate(edge) for edge in callers],
                callees=[CallEdge.model_validate(edge) for edge in callees],
                omitted_callers=function.caller_count - len(callers),
                omitted_callees=function.callee_count - len(callees),
            )
        )
        identity = function.identity
        location = identity.repository_path or identity.runtime_filename
        text.append(
            f"\n{location!r}:{identity.line} {identity.name!r} [{identity.source_kind.value}, "
            f"editable={identity.potentially_editable}] — {', '.join(reasons)}\n"
            f"  self={function.self_seconds:.6f}s, cumulative={function.cumulative_seconds:.6f}s, "
            f"calls={function.total_calls}, self fraction={function.self_time_fraction!r}"
        )
        for label, links, endpoint in (
            ("caller", callers, "caller_id"),
            ("callee", callees, "callee_id"),
        ):
            for edge in links:
                other = functions[edge[endpoint]].identity
                text.append(
                    f"  {label}: {(other.repository_path or other.runtime_filename)!r}:"
                    f"{other.line} {other.name!r}; {edge['total_calls']} calls, "
                    f"edge cumulative={edge['cumulative_seconds']:.6f}s"
                )
        if function.caller_count > len(callers) or function.callee_count > len(callees):
            text.append("  Context is bounded; additional relationships omitted.")
    rendered = "\n".join(text) + "\n"
    truncated = len(rendered.encode()) > config.max_summary_bytes
    if truncated:
        suffix = "\n[Human summary truncated; see structured evidence.]\n"
        rendered = (
            rendered.encode()[: config.max_summary_bytes - len(suffix.encode())].decode(
                "utf-8", "ignore"
            )
            + suffix
        )
    return summaries, rendered, truncated


async def profile_workload(
    spec: BenchmarkSpec, config: ProfileConfig | None = None
) -> ProfileResult:
    spec, config = normalized(spec, config)
    if spec.performance.method != "callable":
        raise ValueError("M3 profiles synchronous callable workloads only")
    result = ProfileResult(
        profile_id=uuid.uuid4().hex,
        benchmark_id=spec.benchmark_id,
        repository=spec.repository,
        revision=spec.revision,
        config=config,
        workload_sha256=hashlib.sha256(spec.workload_source.encode()).hexdigest(),
    )
    env = environment(spec, config)
    start = time.monotonic()
    async with MeasurementLease() as lease:
        result.lock_wait_seconds = lease.wait_seconds
        stage = time.monotonic()
        try:
            await env.start()
            result.overhead.preparation_seconds = time.monotonic() - stage
            result.original_image_id, result.prepared_image_id = (
                env.original_image_id,
                env.prepared_image_id,
            )
            result.overhead.container_id = env.container_id
            stage = time.monotonic()
            execution, raw, retrieval = await env.execute_with_report(
                CommandSpec(
                    args=[
                        env.config.python_executable,
                        "-B",
                        "-s",
                        "/opt/perfpilot-verification/profile_runner.py",
                        "{report_path}",
                    ],
                    timeout=config.timeout,
                )
            )
            result.execution = execution
            result.overhead.command_seconds = time.monotonic() - stage - retrieval
            result.overhead.retrieval_seconds = retrieval
            if execution.timed_out:
                result.status, result.error = (
                    ProfileStatus.TIMED_OUT,
                    "Profiling execution timed out",
                )
            elif raw:
                try:
                    assert env.config.repository_dir is not None
                    report = validate_report(raw, spec, config, env.config.repository_dir)
                    if (execution.exit_code == 0) != report.workload_completed:
                        raise ValueError("Runner exit and workload completion disagree")
                    result.report = report
                    result.overhead.workload_seconds = report.profile_elapsed_seconds
                    result.hotspots, result.summary_text, result.summary_truncated = summarize(
                        report, config
                    )
                    result.status = (
                        ProfileStatus.FAILED
                        if not report.workload_completed
                        else ProfileStatus.PARTIAL
                        if report.truncated
                        else ProfileStatus.SUCCEEDED
                    )
                    result.error = report.error
                except (ValueError, TypeError, KeyError) as error:
                    result.status, result.error = ProfileStatus.INVALID_REPORT, str(error)
            else:
                result.status, result.error = (
                    ProfileStatus.INVALID_REPORT,
                    "Missing profiling report",
                )
        except asyncio.CancelledError:
            result.status, result.error = ProfileStatus.CANCELLED, "Profiling cancelled"
            raise
        except Exception as error:
            result.status, result.error = (
                ProfileStatus.INFRASTRUCTURE_ERROR,
                f"{type(error).__name__}: {error}",
            )
        finally:
            if not result.overhead.preparation_seconds:
                result.overhead.preparation_seconds = time.monotonic() - stage
            elif not result.overhead.command_seconds:
                result.overhead.command_seconds = time.monotonic() - stage
            cleanup = time.monotonic()
            try:
                await env.stop()
                result.overhead.cleanup_confirmed = env.container_id is None
            except BaseException:
                result.status = ProfileStatus.INFRASTRUCTURE_ERROR
                result.error = "Cleanup did not complete normally; inspect environment artifacts"
                raise
            finally:
                result.overhead.cleanup_seconds = time.monotonic() - cleanup
                result.overhead.total_seconds = time.monotonic() - start
                result.artifacts["report"] = str(
                    env.artifacts.root / env.environment_id / result.profile_id / "result.json"
                )
                if result.summary_text:
                    result.artifacts["summary"] = await DockerExecutionEnvironment._finish(
                        asyncio.create_task(
                            env.artifacts.write(
                                result.profile_id, "summary.txt", result.summary_text
                            )
                        )
                    )
                await DockerExecutionEnvironment._finish(
                    asyncio.create_task(
                        env.artifacts.write_json(result.profile_id, result.model_dump(mode="json"))
                    )
                )
    return result
