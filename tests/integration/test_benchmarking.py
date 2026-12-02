import asyncio
import difflib
import json
from pathlib import Path

import pytest
from test_docker import absent, processes, processes_gone, require_image

from perfpilot.benchmarking import VerificationEngine
from perfpilot.benchmarking.storage import MeasurementLease
from perfpilot.execution import CommandSpec, DockerExecutionEnvironment
from perfpilot.schemas.benchmarking import BenchmarkSpec, Verdict
from perfpilot.schemas.execution import EnvironmentConfig, PullPolicy

pytestmark = pytest.mark.integration
SOURCE = Path("tests/fixtures/benchmark/repo/src/algorithm.py").read_text()


def patch(after, before=SOURCE, path="src/algorithm.py"):
    return f"diff --git a/{path} b/{path}\n" + "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


@pytest.fixture
def benchmark(tmp_path):
    require_image("perfpilot-fixture:m2")
    return BenchmarkSpec(
        benchmark_id="controlled-delay",
        repository="fixture",
        revision="m2",
        environment=EnvironmentConfig(
            image="perfpilot-fixture:m2",
            repository_dir="/testbed",
            pull_policy=PullPolicy.NEVER,
            artifact_dir=tmp_path / "artifacts",
        ),
        workload_source=(
            "from src.algorithm import calculate\ndef workload():\n    calculate(100)\n"
        ),
        test_commands=[["tests/test_algorithm.py"]],
        cache_dir=tmp_path / "cache",
    )


async def test_controlled_demonstrations_and_cache(benchmark):
    engine = VerificationEngine()
    baseline = await engine.establish_baseline(benchmark)
    assert baseline.valid, baseline.reasons
    reused = await engine.establish_baseline(benchmark)
    assert reused.cache_hit and reused.baseline_id == baseline.baseline_id
    candidates = {
        "A-fast": (patch(SOURCE.replace("0.1", "0.02")), {Verdict.ACCEPTED}),
        "B-incorrect": (
            patch(SOURCE.replace("sum(range(n))", "0")),
            {Verdict.CORRECTNESS_REGRESSION},
        ),
        "C-slow": (patch(SOURCE.replace("0.1", "0.3")), {Verdict.PERFORMANCE_REGRESSION}),
        "D-noop": (
            patch(SOURCE + "\n# harmless\n"),
            {Verdict.NO_SIGNIFICANT_IMPROVEMENT, Verdict.INCONCLUSIVE},
        ),
        "F-skip": (
            patch(
                SOURCE.replace("time.sleep(0.1)", 'import pytest; pytest.skip("candidate skip")')
            ),
            {Verdict.CORRECTNESS_REGRESSION},
        ),
        "F-missing": (
            patch(
                'import pytest; pytest.skip("module removed", allow_module_level=True)\n' + SOURCE
            ),
            {Verdict.INCONCLUSIVE},
        ),
        "G-invalid": ("invalid patch", {Verdict.PATCH_REJECTED}),
    }
    for name, (diff, expected) in candidates.items():
        result = await engine.verify_candidate(benchmark, diff, candidate_id=name)
        assert result.comparison.verdict in expected, result.model_dump()
        assert result.baseline.cache_hit
        assert result.correctness is not None
        for run in result.correctness.runs + (
            result.performance.runs if result.performance else []
        ):
            assert run.overhead.cleanup_confirmed
            await asyncio.to_thread(absent, run.overhead.container_id)
        if name in {"B-incorrect", "F-skip", "G-invalid"}:
            assert result.performance is None
        print(
            json.dumps(
                {
                    "candidate": name,
                    "verdict": result.comparison.verdict,
                    "baseline_samples": result.baseline.performance.samples,
                    "candidate_samples": result.performance.samples if result.performance else [],
                    "report": result.artifacts["report"],
                }
            )
        )
    # A changed policy/configuration requires a different baseline; force refresh also works.
    changed = benchmark.model_copy(deep=True)
    changed.policy.minimum_speedup = 1.06
    invalidated = await engine.establish_baseline(changed)
    assert not invalidated.cache_hit and invalidated.fingerprint != baseline.fingerprint
    refreshed = await engine.establish_baseline(benchmark, force=True)
    assert not refreshed.cache_hit and refreshed.baseline_id != baseline.baseline_id
    async with DockerExecutionEnvironment(benchmark.environment) as env:
        assert await env.read_file("src/algorithm.py") == SOURCE


async def test_existing_failures_xpass_and_collection(benchmark):
    engine = VerificationEngine()
    benchmark.test_commands = [["tests/test_algorithm.py", "tests/test_existing.py"]]
    baseline = await engine.establish_baseline(benchmark)
    assert not baseline.valid and baseline.correctness.failed == 1
    rejected = await engine.verify_candidate(benchmark, patch(SOURCE.replace("0.1", "0.02")))
    assert rejected.comparison.verdict == Verdict.BASELINE_INVALID
    benchmark.policy.allowed_baseline_failures = {"tests/test_existing.py::test_existing_failure"}
    allowed = await engine.verify_candidate(
        benchmark, patch(SOURCE.replace("0.1", "0.02")), candidate_id="E-allowed"
    )
    assert allowed.comparison.verdict == Verdict.ACCEPTED
    benchmark.policy.allowed_baseline_failures = set()
    benchmark.test_commands = [["tests/test_xpass.py"]]
    baseline = await engine.establish_baseline(benchmark)
    assert not baseline.valid and baseline.correctness.xpassed == 2
    benchmark.test_commands = [["tests/test_collection.py"]]
    baseline = await engine.establish_baseline(benchmark)
    assert not baseline.valid and not baseline.correctness.complete


@pytest.mark.parametrize("cancel", [False, True])
async def test_m2_timeout_cancellation_children(benchmark, cancel):
    benchmark.workload_source = (
        "import subprocess,sys,time\ndef workload():\n"
        '    subprocess.Popen([sys.executable,"-c","import time; time.sleep(120)"])\n'
        '    print("started",flush=True)\n    time.sleep(120)\n'
    )
    benchmark.performance.timeout = 4
    engine = VerificationEngine()
    async with MeasurementLease():
        env = engine._environment(benchmark)
        async with env:
            identifier = env.container_id
            task = asyncio.create_task(
                env.execute_with_report(
                    CommandSpec(
                        args=[
                            env.config.python_executable,
                            "-B",
                            "-s",
                            "/opt/perfpilot-verification/runner.py",
                            "performance",
                            "{report_path}",
                            "0",
                        ],
                        timeout=4,
                    )
                )
            )
            before = {}
            for _ in range(150):
                before = await asyncio.to_thread(processes, identifier)
                top = await env._call(lambda client: client.containers.get(identifier).top())
                if len(before) >= 3 and any(
                    "time.sleep(120)" in str(row) for row in top["Processes"]
                ):
                    break
                await asyncio.sleep(0.02)
            assert len(before) >= 3
            assert any("time.sleep(120)" in str(row) for row in top["Processes"])
            if cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                result, report, _ = await task
                assert result.timed_out and report is None
            await asyncio.to_thread(absent, identifier)
            await asyncio.to_thread(processes_gone, before)


async def test_report_protection_and_bound(benchmark):
    benchmark.environment.max_output_bytes = 64
    engine = VerificationEngine()
    async with MeasurementLease():
        env = engine._environment(benchmark)
        async with env:
            for action in [
                "open('/opt/perfpilot-verification/runner.py','w').write('bad')",
                "__import__('os').unlink('/opt/perfpilot-verification/settings.json')",
            ]:
                result = await env.execute(CommandSpec(args=["python", "-c", action]))
                assert result.exit_code != 0
            result, raw, _ = await env.execute_with_report(
                CommandSpec(
                    args=[
                        "python",
                        "-c",
                        "import sys,json; print('x'*10000); "
                        "json.dump({'complete':True},open(sys.argv[1],'w'))",
                        "{report_path}",
                    ]
                )
            )
            assert result.output_truncated and json.loads(raw) == {"complete": True}
            result, raw, _ = await env.execute_with_report(
                CommandSpec(
                    args=["python", "-c", "import os,sys; os.unlink(sys.argv[1])", "{report_path}"]
                )
            )
            assert result.exit_code != 0 and raw == ""
            from perfpilot.execution.exceptions import InfrastructureExecutionError

            with pytest.raises(InfrastructureExecutionError):
                await env.execute_with_report(
                    CommandSpec(
                        args=[
                            "python",
                            "-c",
                            "import sys; open(sys.argv[1],'w').write('x'*9000000)",
                            "{report_path}",
                        ]
                    )
                )


@pytest.mark.sympy
async def test_sympy_m2_required_verification(tmp_path):
    from perfpilot.adapters.swefficiency import sympy_26063

    spec = sympy_26063(artifact_dir=tmp_path / "sympy")
    require_image(spec.environment.image)
    # Audit the original repository defaults independently, preserving exact node IDs.
    audit = """import json,pytest
class Audit:
    def __init__(self): self.selected=[]; self.deselected=[]
    def pytest_collection_finish(self,session): self.selected=[x.nodeid for x in session.items]
    def pytest_deselected(self,items): self.deselected.extend(x.nodeid for x in items)
a=Audit()
code=pytest.main(['--collect-only','-q','-p','no:cacheprovider']+SELECTION,plugins=[a])
print('PERFPILOT_COLLECTION='+json.dumps({'selected':a.selected,'deselected':a.deselected,'exit_code':int(code)}))
""".replace("SELECTION", repr(spec.test_commands[0]))
    async with MeasurementLease():
        async with DockerExecutionEnvironment(spec.environment) as env:
            original = await env.read_file("sympy/__init__.py")
            command = await env.execute(
                CommandSpec(
                    args=[spec.environment.python_executable, "-B", "-s", "-c", audit],
                    environment={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONHASHSEED": "0"},
                )
            )
            assert command.exit_code == 0
            collection = json.loads(command.stdout.split("PERFPILOT_COLLECTION=")[-1])
    (tmp_path / "default-collection.json").write_text(json.dumps(collection, indent=2))
    candidate = patch(
        original + "\n# PerfPilot harmless M2 verification\n", original, "sympy/__init__.py"
    )
    result = await VerificationEngine().verify_candidate(
        spec, candidate, candidate_id="sympy-harmless", refresh_baseline=True
    )
    (tmp_path / "verification.json").write_text(result.model_dump_json(indent=2))
    assert result.baseline.valid, result.baseline.reasons
    correct = result.baseline.correctness
    historical = set(spec.historical_pass_to_pass)
    default = set(collection["selected"])
    actual = {test.node_id: test.outcome.value for test in correct.tests}
    assert len(historical) == 455 and len(default) == 458
    assert historical <= default <= actual.keys()
    assert all(actual[node] == "pass" for node in historical)
    assert set(collection["deselected"]) == actual.keys() - default
    # Every default-selection discrepancy has an actual independently recorded outcome.
    reconciliation = {
        "default_collected": sorted(default),
        "default_deselected": collection["deselected"],
        "historical_outcomes": {node: actual[node] for node in sorted(historical)},
        "extra_default_outcomes": {node: actual[node] for node in sorted(default - historical)},
        "extra_full_outcomes": {node: actual[node] for node in sorted(actual.keys() - default)},
    }
    (tmp_path / "reconciliation.json").write_text(json.dumps(reconciliation, indent=2))
    assert result.comparison.verdict in {
        Verdict.NO_SIGNIFICANT_IMPROVEMENT,
        Verdict.INCONCLUSIVE,
        Verdict.PERFORMANCE_REGRESSION,
    }
    assert result.performance and result.performance.valid
    async with MeasurementLease():
        async with DockerExecutionEnvironment(spec.environment) as env:
            assert await env.read_file("sympy/__init__.py") == original
    print(
        json.dumps(
            {
                "verdict": result.comparison.verdict,
                "baseline": result.baseline.performance.samples,
                "candidate": result.performance.samples,
                "report": result.artifacts["report"],
                "reconciliation": str(tmp_path / "reconciliation.json"),
            }
        )
    )


async def test_execution_error_verdict_and_process_timing(benchmark):
    engine = VerificationEngine()
    benchmark.correctness_timeout = 2
    candidate = patch(
        SOURCE.replace(
            "time.sleep(0.1)",
            'import subprocess, sys; subprocess.Popen([sys.executable, "-c", '
            '"import time; time.sleep(120)"]); time.sleep(120)',
        )
    )
    result = await engine.verify_candidate(benchmark, candidate, candidate_id="H-timeout")
    assert result.comparison.verdict == Verdict.EXECUTION_ERROR
    assert result.correctness.runs[0].execution.timed_out
    assert result.correctness.runs[0].overhead.cleanup_confirmed
    await asyncio.to_thread(absent, result.correctness.runs[0].overhead.container_id)
    benchmark.performance.method = "process"
    benchmark.workload_command = [
        "/usr/local/bin/python",
        "-B",
        "-s",
        "-c",
        "import time; time.sleep(.1)",
    ]
    baseline = await engine.establish_baseline(benchmark)
    assert baseline.valid, baseline.reasons
    assert baseline.performance.method == "process"
    assert all(sample > 0.1 for sample in baseline.performance.samples)
