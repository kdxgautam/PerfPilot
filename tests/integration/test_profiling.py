import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from test_docker import absent, image_exists, processes, processes_gone, require_image

from perfpilot.adapters.swefficiency import sympy_26063
from perfpilot.benchmarking import VerificationEngine
from perfpilot.benchmarking.storage import MeasurementLease
from perfpilot.execution import CommandSpec
from perfpilot.profiling import ProfileConfig, profile_workload
from perfpilot.profiling import engine as profiling_engine
from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig

pytestmark = pytest.mark.integration


@pytest.fixture
def profile_spec(tmp_path):
    require_image("perfpilot-fixture:m3")
    return BenchmarkSpec(
        benchmark_id="profile-fixture",
        repository="fixture",
        revision="m3",
        environment=EnvironmentConfig(
            image="perfpilot-fixture:m3",
            repository_dir="/testbed",
            pull_policy="never",
            artifact_dir=tmp_path / "artifacts",
        ),
        workload_source="from src.profile_work import wrapper\ndef workload():\n    wrapper()\n",
        test_commands=[["tests/test_algorithm.py"]],
        cache_dir=tmp_path / "cache",
    )


async def test_real_profile_graph_and_cache_isolation(profile_spec):
    profile_spec.cache_dir.mkdir()
    sentinel = profile_spec.cache_dir / "baseline-sentinel.json"
    sentinel.write_text('{"unchanged":true}')
    before = profile_spec.model_dump_json()
    mtime = sentinel.stat().st_mtime_ns
    result = await profile_workload(profile_spec)
    assert result.status == "succeeded", result.error
    report = result.report
    assert report.workload_completed and not report.truncated
    assert report.ranking_scope == "original_profile" and report.retained_self_time_coverage == 1
    assert report.report_bytes <= 8388608
    by_name = {}
    for function in report.functions:
        by_name.setdefault(function.identity.name, []).append(function)
    assert by_name["cheap"][0].total_calls == 200000
    assert by_name["recursive"][0].total_calls == 9
    assert by_name["recursive"][0].primitive_calls == 1
    assert by_name["mutual_a"][0].total_calls == 5
    assert by_name["mutual_b"][0].total_calls == 4
    assert len(by_name["same_name"]) == 2
    assert len({function.identity.id for function in by_name["same_name"]}) == 2
    wrapper = by_name["wrapper"][0]
    assert wrapper.cumulative_seconds > wrapper.self_seconds
    ids = {name: functions[0].identity.id for name, functions in by_name.items()}
    pairs = {(e.caller_id, e.callee_id) for e in report.edges}
    assert (ids["mutual_a"], ids["mutual_b"]) in pairs and (
        ids["mutual_b"],
        ids["mutual_a"],
    ) in pairs
    assert (ids["recursive"], ids["recursive"]) in pairs
    assert (ids["cpu_work"], ids["cheap"]) in pairs
    kinds = {function.identity.source_kind.value for function in report.functions}
    assert {
        "repository_source",
        "standard_library",
        "third_party",
        "builtin_native",
        "trusted_infrastructure",
    } <= kinds
    assert all(
        not f.identity.potentially_editable
        for f in report.functions
        if f.identity.source_kind != "repository_source"
    )
    assert profile_spec.model_dump_json() == before
    assert sentinel.read_text() == '{"unchanged":true}' and sentinel.stat().st_mtime_ns == mtime
    assert list(profile_spec.cache_dir.iterdir()) == [sentinel]
    assert result.overhead.cleanup_confirmed
    await asyncio.to_thread(absent, result.overhead.container_id)
    await asyncio.to_thread(image_exists, result.original_image_id)
    await asyncio.to_thread(image_exists, result.prepared_image_id)
    assert Path(result.artifacts["summary"]).read_text()
    print(
        json.dumps(
            {
                "fixture_profile": result.artifacts["report"],
                "bytes": report.report_bytes,
                "functions": len(report.functions),
                "edges": len(report.edges),
            }
        )
    )


@pytest.mark.parametrize(
    "source",
    [
        "from src.profile_work import failure as workload\n",
        'raise RuntimeError("import failed")\n',
        "async def workload(): pass\n",
    ],
)
async def test_workload_failures_and_partial_evidence(profile_spec, source):
    profile_spec.workload_source = source
    result = await profile_workload(profile_spec)
    assert result.status == "failed", result.error
    assert result.report.report_complete and not result.report.workload_completed
    assert result.report.error
    if "failure as" in source:
        assert result.report.functions and result.report.profile_started
    else:
        assert not result.report.functions and not result.report.profile_started
    assert result.overhead.cleanup_confirmed
    await asyncio.to_thread(absent, result.overhead.container_id)


async def test_bounded_profile_and_gc_invocations(profile_spec):
    profile_spec.performance.gc_enabled = True
    profile_spec.workload_source = (
        "import gc\nfrom src.profile_work import wrapper\n"
        "def workload():\n    assert gc.isenabled()\n    wrapper()\n"
    )
    result = await profile_workload(
        profile_spec,
        ProfileConfig(invocations=2, max_functions=8, max_edges=8, max_summary_bytes=256),
    )
    assert result.status == "partial", result.error
    assert result.report.completed_invocations == 2
    assert result.report.truncated and result.report.ranking_scope == "retained_evidence"
    assert len(result.report.functions) <= 8 and len(result.report.edges) <= 8
    assert result.report.omitted_functions > 0
    assert result.summary_truncated and len(result.summary_text.encode()) <= 256
    assert result.report.profiler["gc_enabled"] is True


@pytest.mark.parametrize("cancel", [False, True])
async def test_profile_timeout_and_cancellation_terminate_children(
    profile_spec, monkeypatch, cancel
):
    profile_spec.workload_source = "from src.profile_work import sleeper as workload\n"
    created = []
    original = profiling_engine.environment

    def capture(spec, config):
        env = original(spec, config)
        created.append(env)
        return env

    monkeypatch.setattr(profiling_engine, "environment", capture)
    task = asyncio.create_task(profile_workload(profile_spec, ProfileConfig(timeout=4)))
    before = {}
    for _ in range(250):
        if created and created[0].status == "running":
            env = created[0]
            top = await env._call(lambda client: client.containers.get(env.container_id).top())
            if any("time.sleep(120)" in str(row) for row in top["Processes"]):
                before = await asyncio.to_thread(processes, env.container_id)
                break
        await asyncio.sleep(0.02)
    assert len(before) >= 3, "Real workload parent and sleeping child must start"
    identifier = created[0].container_id
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        persisted = [
            json.loads(p.read_text())
            for p in profile_spec.environment.artifact_dir.rglob("result.json")
        ]
        result = next(data for data in persisted if "profile_id" in data)
        assert result["status"] == "cancelled" and result["overhead"]["cleanup_confirmed"]
    else:
        result = await task
        assert result.status == "timed_out" and result.report is None
        assert result.overhead.cleanup_confirmed
    await asyncio.to_thread(absent, identifier)
    await asyncio.to_thread(processes_gone, before)


async def test_profile_shares_benchmark_lease(profile_spec, monkeypatch):
    original = profiling_engine.environment
    created = []

    def capture(spec, config):
        env = original(spec, config)
        created.append(env)
        return env

    monkeypatch.setattr(profiling_engine, "environment", capture)
    verification = VerificationEngine()
    entered = asyncio.Event()

    async def fake_identity(spec):
        entered.set()
        raise RuntimeError("stop before any benchmark execution")

    monkeypatch.setattr(verification, "_identity", fake_identity)
    async with MeasurementLease():
        profile_task = asyncio.create_task(profile_workload(profile_spec))
        baseline_task = asyncio.create_task(verification.establish_baseline(profile_spec))
        await asyncio.sleep(0.1)
        assert created and created[0].container_id is None and not entered.is_set()
        baseline_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await baseline_task
    assert (await profile_task).status == "succeeded"


async def test_protected_profiling_bundle(profile_spec):
    async with MeasurementLease():
        async with profiling_engine.environment(profile_spec, ProfileConfig()) as env:
            for path in (
                "profile_runner.py",
                "profile_analysis.py",
                "source_policy.py",
                "workload.py",
                "settings.json",
            ):
                result = await env.execute(
                    CommandSpec(
                        args=[
                            "python",
                            "-c",
                            f"open('/opt/perfpilot-verification/{path}','w').write('bad')",
                        ]
                    )
                )
                assert result.exit_code != 0
            result = await env.execute(
                CommandSpec(args=["python", "-c", "open('/opt/perfpilot/config.json').read()"])
            )
            assert result.exit_code != 0


@pytest.mark.sympy
async def test_sympy_m3_required_profile(tmp_path):
    spec = sympy_26063(artifact_dir=tmp_path / "sympy-profile")
    require_image(spec.environment.image)
    workload = spec.workload_source
    result = await profile_workload(spec)
    assert result.status == "succeeded", result.error
    report = result.report
    assert report.profiler["python_version"].startswith("3.10.18")
    assert result.workload_sha256 == hashlib.sha256(workload.encode()).hexdigest()
    assert spec.workload_source == workload and not spec.cache_dir.exists()
    assert report.requested_invocations == report.completed_invocations == 1
    assert report.report_complete and not report.truncated
    assert report.retained_self_time_coverage == 1
    assert all(len(report.rankings[name]) >= 10 for name in report.rankings)
    assert any(
        h.function.identity.source_kind in {"builtin_native", "third_party"} and h.callers
        for h in result.hotspots
    )
    functions = {f.identity.id: f for f in report.functions}
    assert any(
        functions[e.caller_id].identity.potentially_editable
        and functions[e.callee_id].identity.source_kind in {"builtin_native", "third_party"}
        for e in report.edges
    )
    assert result.overhead.cleanup_confirmed
    await asyncio.to_thread(absent, result.overhead.container_id)
    await asyncio.to_thread(image_exists, result.original_image_id)
    await asyncio.to_thread(image_exists, result.prepared_image_id)
    (tmp_path / "profile-report-path.txt").write_text(result.artifacts["report"])
    print(
        json.dumps(
            {
                "sympy_profile": result.artifacts["report"],
                "bytes": report.report_bytes,
                "functions": len(report.functions),
                "edges": len(report.edges),
                "seconds": report.profile_elapsed_seconds,
                "coverage": report.retained_self_time_coverage,
            }
        )
    )


async def test_missing_image_is_explicit_infrastructure_failure(profile_spec):
    import uuid

    profile_spec.environment.image = "perfpilot-m3-absent:" + uuid.uuid4().hex
    result = await profile_workload(profile_spec)
    assert result.status == "infrastructure_error"
    assert "ImagePreparationError" in result.error
    assert result.report is None and result.overhead.cleanup_confirmed
    assert result.original_image_id is None
    assert Path(result.artifacts["report"]).is_file()
