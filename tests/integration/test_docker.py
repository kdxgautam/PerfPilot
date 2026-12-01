import asyncio
import difflib
import json
import os
from contextlib import closing
from pathlib import Path

import docker
import pytest
from docker.errors import DockerException, NotFound

from perfpilot.execution import CommandSpec, DockerExecutionEnvironment, EnvironmentConfig
from perfpilot.execution.exceptions import InfrastructureExecutionError, UnsafeRepositoryPath
from perfpilot.schemas.execution import EnvironmentStatus, ExecutionStatus, PullPolicy

pytestmark = pytest.mark.integration


def require_image(image):
    try:
        with closing(docker.from_env(timeout=10)) as client:
            client.ping()
            return client.images.get(image).id
    except (DockerException, OSError) as error:
        pytest.skip(f"Docker/image prerequisite unavailable for {image}: {type(error).__name__}")


@pytest.fixture
def config(tmp_path):
    image = os.environ.get("PERFPILOT_FIXTURE_IMAGE", "perfpilot-fixture:m1")
    require_image(image)
    return EnvironmentConfig(
        image=image,
        repository_dir="/testbed",
        pull_policy=PullPolicy.NEVER,
        artifact_dir=tmp_path / "artifacts",
        infrastructure_timeout=15,
    )


def diff(path, before, after):
    return f"diff --git a/{path} b/{path}\n" + "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


def absent(identifier):
    with closing(docker.from_env()) as client:
        with pytest.raises(NotFound):
            client.containers.get(identifier)


def image_exists(identifier):
    with closing(docker.from_env()) as client:
        assert client.images.get(identifier).id == identifier


async def test_fixture_execution_files_patches_reset(config):
    env = DockerExecutionEnvironment(config)
    async with env:
        identifier = env.container_id
        original = await env.read_file("src/calculation.py")
        result = await env.execute(CommandSpec(args=["python", "src/calculation.py"]))
        assert result.exit_code == 0 and result.stdout.strip() == "4950"
        assert result.status == ExecutionStatus.SUCCEEDED
        assert Path(result.artifacts["metadata"]).is_file()
        result = await env.execute(
            CommandSpec(
                args=[
                    "python",
                    "-c",
                    "import sys; print('out'); print('err',file=sys.stderr); sys.exit(7)",
                ]
            )
        )
        assert (
            result.exit_code == 7
            and result.stdout.strip() == "out"
            and result.stderr.strip() == "err"
        )
        assert result.status == ExecutionStatus.FAILED
        await env.write_file("src/calculation.py", original + "# temporary\n")
        assert "temporary" in await env.read_file("src/calculation.py")
        await env.write_file("src/calculation.py", original)
        patched = original + "# harmless candidate\n"
        applied = await env.apply_patch(diff("src/calculation.py", original, patched))
        assert applied.applied and applied.accepted
        assert applied.modified_paths == ["src/calculation.py"]
        assert Path(applied.patch_artifact).exists()
        assert await env.read_file("src/calculation.py") == patched
        invalid = await env.apply_patch(diff("src/calculation.py", "missing\n", "different\n"))
        assert not invalid.applied
        assert await env.read_file("src/calculation.py") == patched
        assert not (await env.apply_patch(diff("tests/verify.py", "x\n", "y\n"))).applied
        result = await env.execute(CommandSpec(args=["python", "tests/verify.py"]))
        assert result.exit_code == 0
        for path in ("../etc/passwd", "/etc/passwd", ".git/config"):
            with pytest.raises(UnsafeRepositoryPath):
                await env.read_file(path)
        with pytest.raises(UnsafeRepositoryPath):
            await env.write_file("tests/verify.py", "tampered")
        with pytest.raises(FileNotFoundError):
            await env.read_file("missing.py")
        await env.reset()
        assert await env.read_file("src/calculation.py") == original
        await asyncio.to_thread(absent, identifier)
        final = env.container_id
    await asyncio.to_thread(absent, final)
    await asyncio.to_thread(image_exists, env.original_image_id)
    await asyncio.to_thread(image_exists, env.prepared_image_id)
    await env.stop()


async def test_protected_files_against_python(config):
    async with DockerExecutionEnvironment(config) as env:
        original = await env.read_file("tests/verify.py")
        operations = [
            "open('tests/verify.py','w').write('bad')",
            "__import__('os').unlink('tests/verify.py')",
            "__import__('os').rename('tests/verify.py','/tmp/stolen')",
            "__import__('os').chmod('tests/verify.py',0o777)",
            "__import__('os').rename('tests','/tmp/tests')",
            "open('.git/config').read()",
            "open('/opt/perfpilot/config.json').read()",
        ]
        for operation in operations:
            result = await env.execute(CommandSpec(args=["python", "-c", operation]))
            assert result.exit_code != 0, operation
        assert await env.read_file("tests/verify.py") == original
        result = await env.execute(
            CommandSpec(
                args=[
                    "python",
                    "-c",
                    "import os; assert os.geteuid()!=0; "
                    "open('src/calculation.py','a').write('# ok\\n')",
                ]
            )
        )
        assert result.exit_code == 0


async def test_output_and_limits(config):
    config.max_output_bytes = 1024
    async with DockerExecutionEnvironment(config) as env:
        result = await env.execute(
            CommandSpec(
                args=[
                    "python",
                    "-c",
                    "import sys; sys.stdout.write('x'*1000000); sys.stderr.write('y'*1000000)",
                ]
            )
        )
        assert result.output_truncated
        assert result.stdout == "x" * 1024 and result.stderr == "y" * 1024

        def inspect():
            with closing(docker.from_env()) as client:
                return client.containers.get(env.container_id).attrs["HostConfig"]

        host = await asyncio.to_thread(inspect)
        assert host["NanoCpus"] == 2_000_000_000
        assert host["Memory"] == config.memory_bytes
        assert host["MemorySwap"] == config.memory_bytes
        assert host["PidsLimit"] == config.process_limit
        assert host["NetworkMode"] == "none"
        assert host["CapDrop"] == ["ALL"]
        assert "no-new-privileges:true" in host["SecurityOpt"]
        assert not host["Privileged"] and not host["Binds"]


WORKLOAD = (
    "import subprocess,sys,time; "
    "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)']); "
    "print('child',p.pid,flush=True); time.sleep(120)"
)


def processes(identifier):
    with closing(docker.from_env()) as client:
        result = client.containers.get(identifier).top()
        pid_index = result["Titles"].index("PID")
        pids = [int(row[pid_index]) for row in result["Processes"]]
        snapshot = {}
        for pid in pids:
            try:
                snapshot[pid] = Path(f"/proc/{pid}/stat").read_text().split()[21]
            except FileNotFoundError:
                pass  # A short-lived maintenance helper can exit between top and /proc.
        return snapshot


def processes_gone(before):
    for pid, start in before.items():
        path = Path(f"/proc/{pid}/stat")
        try:
            assert path.read_text().split()[21] != start
        except FileNotFoundError:
            pass


@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_cancellation_child_cleanup(config, cancel):
    env = DockerExecutionEnvironment(config)
    async with env:
        identifier = env.container_id
        task = asyncio.create_task(
            env.execute(CommandSpec(args=["python", "-c", WORKLOAD], timeout=3))
        )
        before = {}
        for _ in range(100):
            before = await asyncio.to_thread(processes, identifier)
            if len(before) >= 3:
                break
            await asyncio.sleep(0.02)
        assert len(before) >= 3, "Parent and child workload must actually start"
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await task
            assert result.timed_out and result.status == ExecutionStatus.TIMED_OUT
            assert "child" in result.stdout
        assert env.status == EnvironmentStatus.FAILED and env.container_id is None
        await asyncio.to_thread(absent, identifier)
        await asyncio.to_thread(processes_gone, before)
        metadata = [json.loads(p.read_text()) for p in config.artifact_dir.rglob("result.json")]
        assert metadata[-1]["status"] == ("cancelled" if cancel else "timed_out")
        await env.reset()
        assert (await env.execute(CommandSpec(args=["python", "--version"]))).exit_code == 0


async def test_context_exception_cleanup(config):
    env = DockerExecutionEnvironment(config)
    with pytest.raises(RuntimeError):
        async with env:
            identifier = env.container_id
            raise RuntimeError("caller failure")
    await asyncio.to_thread(absent, identifier)


async def test_container_dies_during_execution(config):
    async with DockerExecutionEnvironment(config) as env:
        identifier = env.container_id
        task = asyncio.create_task(
            env.execute(CommandSpec(args=["python", "-c", "import time; time.sleep(120)"]))
        )
        for _ in range(100):
            if len(await asyncio.to_thread(processes, identifier)) >= 2:
                break
            await asyncio.sleep(0.02)

        def kill():
            with closing(docker.from_env()) as client:
                client.containers.get(identifier).kill()

        await asyncio.to_thread(kill)
        with pytest.raises(InfrastructureExecutionError):
            await task
        assert env.status == EnvironmentStatus.FAILED
        await asyncio.to_thread(absent, identifier)


@pytest.mark.sympy
async def test_sympy_required_smoke(tmp_path):
    image = os.environ.get(
        "PERFPILOT_SYMPY_IMAGE", "ghcr.io/swefficiency/swefficiency-images:sympy__sympy-26063"
    )
    require_image(image)
    config = EnvironmentConfig(
        image=image,
        repository_dir="/testbed",
        python_executable="/opt/miniconda3/envs/testbed/bin/python",
        writable_paths=["sympy"],
        artifact_dir=tmp_path / "artifacts",
        pull_policy=PullPolicy.NEVER,
    )
    env = DockerExecutionEnvironment(config)
    async with env:
        version = await env.execute(CommandSpec(args=[config.python_executable, "--version"]))
        assert version.exit_code == 0
        workload = (
            "import sympy as s; x=s.symbols('x'); "
            "assert s.expand((x+1)**3)==x**3+3*x**2+3*x+1; "
            "assert s.integrate(x**2,x)==x**3/3; print(s.__version__)"
        )
        result = await env.execute(CommandSpec(args=[config.python_executable, "-c", workload]))
        assert result.exit_code == 0, result.stderr
        path = "sympy/__init__.py"
        original = await env.read_file(path)
        assert (
            await env.apply_patch(diff(path, original, original + "\n# PerfPilot M1 smoke\n"))
        ).applied
        assert "PerfPilot M1 smoke" in await env.read_file(path)
        assert (
            await env.execute(CommandSpec(args=[config.python_executable, "-c", workload]))
        ).exit_code == 0
        checks = (
            "import os; assert not os.path.exists('/tmp/patch.diff'); "
            "assert not os.path.exists('/perf.sh')"
        )
        assert (
            await env.execute(CommandSpec(args=[config.python_executable, "-c", checks]))
        ).exit_code == 0
        denied = await env.execute(
            CommandSpec(args=[config.python_executable, "-c", "open('.git/config').read()"])
        )
        assert denied.exit_code != 0
        first = env.container_id
        await env.reset()
        await asyncio.to_thread(absent, first)
        assert await env.read_file(path) == original
        assert (
            await env.execute(CommandSpec(args=[config.python_executable, "-c", workload]))
        ).exit_code == 0
        identifier = env.container_id
    await asyncio.to_thread(absent, identifier)
    await asyncio.to_thread(image_exists, env.original_image_id)
    await asyncio.to_thread(image_exists, env.prepared_image_id)


async def test_patch_atomicity_symlinks_and_exclusions(config):
    async with DockerExecutionEnvironment(config) as env:
        first = await env.read_file("src/calculation.py")
        second = await env.read_file("src/constants.py")
        patch = diff("src/calculation.py", first, first + "# candidate\n")
        patch += diff("src/constants.py", "missing context\n", "VALUE = 7\n")
        assert not (await env.apply_patch(patch)).applied
        assert await env.read_file("src/calculation.py") == first
        assert await env.read_file("src/constants.py") == second
        with pytest.raises(UnsafeRepositoryPath):
            await env.read_file("src/escape/passwd")
        with pytest.raises(UnsafeRepositoryPath):
            await env.write_file("src/escape/passwd", "unsafe")
        result = await env.execute(
            CommandSpec(
                args=[
                    "python",
                    "-c",
                    "import os; assert not os.path.exists('/tmp/patch.diff'); "
                    "assert not os.path.exists('/perf.sh')",
                ]
            )
        )
        assert result.exit_code == 0


async def test_background_child_is_discarded(config):
    async with DockerExecutionEnvironment(config) as env:
        identifier = env.container_id
        command = (
            "import subprocess,sys; subprocess.Popen([sys.executable,'-c',"
            "'import time; time.sleep(120)'],stdout=subprocess.DEVNULL,"
            "stderr=subprocess.DEVNULL,start_new_session=True)"
        )
        with pytest.raises(InfrastructureExecutionError):
            await env.execute(CommandSpec(args=["python", "-c", command]))
        assert env.status == EnvironmentStatus.FAILED
        await asyncio.to_thread(absent, identifier)
