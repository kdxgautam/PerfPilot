
import pytest
from test_docker import require_image

from perfpilot.adapters.swefficiency import sympy_26063
from perfpilot.benchmarking.storage import MeasurementLease
from perfpilot.execution import CommandSpec
from perfpilot.execution.docker import DockerExecutionEnvironment
from perfpilot.profiling import profile_workload
from perfpilot.retrieval import RetrievalConfig, build_context, build_index
from perfpilot.retrieval.engine import profile_plan
from perfpilot.retrieval.snapshot import acquire_snapshot, validate_profile
from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig

pytestmark = pytest.mark.integration


@pytest.fixture
def retrieval_spec(tmp_path):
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
    )


async def test_export_profile_mapping_and_context(retrieval_spec, tmp_path):
    cfg = RetrievalConfig(storage_dir=tmp_path / "index")
    snapshot = await acquire_snapshot(retrieval_spec, cfg)
    assert snapshot.overhead["cleanup_confirmed"]
    assert all(f.path.startswith("src/") and "tests/" not in f.path for f in snapshot.files)
    index = await build_index(retrieval_spec, cfg, snapshot=snapshot)
    profile = await profile_workload(retrieval_spec)
    assert profile.prepared_image_id != snapshot.prepared_image_id
    validate_profile(snapshot, retrieval_spec, profile)
    plan = profile_plan(index, retrieval_spec, profile)
    assert plan["queries"] and plan["anchors"]
    context = await build_context(index, retrieval_spec, profile)
    assert context.anchors and not context.complete
    assert all(r["status"] == "lexical_fallback" for r in context.retrieval)
    assert context.serialized_bytes == len(context.model_dump_json().encode()) <= cfg.context_limit
    profile.revision = "other"
    with pytest.raises(ValueError):
        validate_profile(snapshot, retrieval_spec, profile)
    index.store.close()


@pytest.mark.parametrize("limit,accepted", [(8 * 1024**2, False), (64 * 1024**2, True)])
async def test_large_trusted_report_limits_remain_scoped(retrieval_spec, limit, accepted):
    # Same approved fixture image; a 9 MiB operator report cannot bypass the default 8 MiB.
    runner = 'import sys\nopen(sys.argv[1],"w").write("x"*(9*1024**2))\n'
    env = DockerExecutionEnvironment(
        retrieval_spec.environment, verification_bundle={"large.py": runner}, report_limit=limit
    )
    async with MeasurementLease():
        async with env:
            command = CommandSpec(
                args=[
                    env.config.python_executable,
                    "-B",
                    "-s",
                    "/opt/perfpilot-verification/large.py",
                    "{report_path}",
                ]
            )
            if accepted:
                result, raw, _ = await env.execute_with_report(command)
                assert result.exit_code == 0 and len(raw) == 9 * 1024**2
            else:
                with pytest.raises(Exception, match="limit"):
                    await env.execute_with_report(command)
        assert env.container_id is None


@pytest.mark.sympy
async def test_real_sympy_source_export(retrieval_spec, tmp_path):
    spec = sympy_26063(artifact_dir=tmp_path / "artifacts")
    require_image(spec.environment.image)
    snapshot = await acquire_snapshot(spec, RetrievalConfig(source_roots=["sympy"]))
    # Protected test-support modules are not exported; the recorded M4 snapshot had 802
    # files because it predates protecting the 435-byte sympy/utilities/pytest.py.
    assert len(snapshot.files) == 801
    assert sum(f.byte_count for f in snapshot.files) == 15346267 - 435
    assert not any(f.path == "sympy/utilities/pytest.py" for f in snapshot.files)
    assert snapshot.overhead["export_bytes"] > 8 * 1024**2
    assert snapshot.overhead["cleanup_confirmed"]
    assert not any("/tests/" in f.path or "/_antlr/" in f.path for f in snapshot.files)
    assert any(f.path == "sympy/matrices/repmatrix.py" for f in snapshot.files)


async def test_source_limits_fail_without_leaking_container(retrieval_spec):
    with pytest.raises(ValueError, match="Source export failed"):
        await acquire_snapshot(retrieval_spec, RetrievalConfig(max_source_bytes=10))
