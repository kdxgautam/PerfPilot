import asyncio
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from perfpilot.execution.artifacts import ArtifactManager
from perfpilot.execution.container_helper import (
    check_policy,
    open_relative,
    patch_paths,
    read_bytes,
    write_bytes,
)
from perfpilot.execution.docker import Capture, DockerExecutionEnvironment
from perfpilot.execution.exceptions import (
    ContainerLifecycleError,
    InvalidEnvironmentState,
    UnsafeCommand,
    UnsafeRepositoryPath,
)
from perfpilot.execution.policies import validate_command, validate_path
from perfpilot.schemas.execution import (
    CommandSpec,
    EnvironmentConfig,
    EnvironmentStatus,
    ExecutionResult,
    ExecutionStatus,
)

PATCH = (
    "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-old\n+new\n"
)


@pytest.fixture
def config(tmp_path):
    return EnvironmentConfig(image="fixture:local", artifact_dir=tmp_path / "artifacts")


@pytest.mark.parametrize(
    "change",
    [
        {"cpus": 0},
        {"cpus": float("nan")},
        {"memory_bytes": -1},
        {"process_limit": 0},
        {"default_timeout": 0},
        {"max_output_bytes": 0},
        {"repository_dir": "/"},
        {"repository_dir": "relative"},
        {"writable_paths": ["../outside"]},
        {"workload_uid": 0},
        {"environment": {"BAD=KEY": "x"}},
        {"typo": True},
    ],
)
def test_invalid_configuration(change):
    with pytest.raises(ValidationError):
        EnvironmentConfig(image="fixture", **change)


@pytest.mark.parametrize("args", [[], [""], ["python", "bad\x00arg"], "python --version"])
def test_invalid_arguments(args):
    with pytest.raises(ValidationError):
        CommandSpec(args=args)


def test_result_serialization():
    now = datetime.now(UTC)
    result = ExecutionResult(
        execution_id="test",
        args=["python"],
        exit_code=2,
        stdout="ok",
        stderr="error",
        started_at=now,
        completed_at=now,
        duration_seconds=0.1,
        status=ExecutionStatus.FAILED,
    )
    assert ExecutionResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(
    "args", [["sh", "-c", "true"], ["docker", "ps"], ["/bin/mount"], ["/tmp/python"], ["unknown"]]
)
def test_command_denied(config, args):
    with pytest.raises(UnsafeCommand):
        validate_command(CommandSpec(args=args), config)


def test_command_permitted(config):
    assert (
        validate_command(CommandSpec(args=["python", "--version"]), config)[0]
        == config.python_executable
    )
    with pytest.raises(UnsafeCommand):
        validate_command(CommandSpec(args=["python"], working_directory="../"), config)


@pytest.mark.parametrize(
    "path", ["/etc/passwd", "../escape", "src/../../escape", "", ".git/config", "src/../../x"]
)
def test_paths_denied(config, path):
    with pytest.raises(UnsafeRepositoryPath):
        validate_path(path, config, write=True)


@pytest.mark.parametrize(
    "path", ["tests/a.py", "src/tests/a.py", "src/test_a.py", "src/.env", "fixtures/a"]
)
def test_protected_paths(config, path):
    with pytest.raises(UnsafeRepositoryPath):
        validate_path(path, config, write=True)


def test_nonwritable_and_readable(config):
    assert validate_path("tests/a.py", config) == "tests/a.py"
    with pytest.raises(UnsafeRepositoryPath):
        validate_path("README.md", config, write=True)


def test_descriptor_boundaries(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (tmp_path / "secret").write_text("secret")
    (root / "link").symlink_to(tmp_path)
    with pytest.raises(OSError):
        open_relative(str(root), "link/secret")
    (root / "alias").symlink_to(tmp_path / "secret")
    with pytest.raises(OSError):
        read_bytes(str(root), "alias", 100)
    os.link(tmp_path / "secret", root / "hardlink")
    with pytest.raises(ValueError, match="hard links"):
        read_bytes(str(root), "hardlink", 100)
    os.mkfifo(root / "fifo")
    with pytest.raises(ValueError):
        read_bytes(str(root), "fifo", 100)


def test_file_bounds(tmp_path):
    (tmp_path / "file").write_text("12345")
    with pytest.raises(ValueError, match="size limit"):
        read_bytes(str(tmp_path), "file", 4)
    with pytest.raises(ValueError):
        write_bytes(str(tmp_path), "file", b"123456", 4)
    write_bytes(str(tmp_path), "file", b"x", 4)
    assert (tmp_path / "file").read_bytes() == b"x"
    with pytest.raises(FileNotFoundError):
        write_bytes(str(tmp_path), "missing", b"x", 4)


def test_patch_paths(config):
    assert patch_paths(PATCH, config.model_dump()) == ["src/a.py"]


@pytest.mark.parametrize(
    "patch",
    [
        PATCH.replace("src/a.py", "../outside"),
        PATCH.replace("src/a.py", "tests/a.py"),
        PATCH.replace("+++ b/src/a.py", "+++ /dev/null"),
        PATCH + "GIT binary patch\n",
        PATCH + "new mode 100755\n",
        PATCH.replace("b/src/a.py", "b/src/b.py"),
        "not a patch\n",
        PATCH + PATCH,
    ],
)
def test_invalid_patch(config, patch):
    with pytest.raises(ValueError):
        patch_paths(patch, config.model_dump())


def test_inaccessible_overrides(config):
    config.writable_paths = ["."]
    with pytest.raises(ValueError):
        check_policy(".git/config", config.model_dump(), write=True)


async def test_artifacts(tmp_path):
    manager = ArtifactManager(tmp_path / "artifacts", "a" * 32, ["secret-token"])
    path = await manager.write("b" * 32, "stdout.txt", "value=secret-token")
    assert Path(path).read_text() == "value=[REDACTED]"
    with pytest.raises(ValueError):
        await manager.write("../escape", "stdout.txt", "x")
    with pytest.raises(ValueError):
        await manager.write("b" * 32, "../escape", "x")
    root = tmp_path / "linked"
    root.symlink_to(tmp_path / "artifacts")
    with pytest.raises(OSError):
        await ArtifactManager(root, "a" * 32, []).write("b" * 32, "stdout.txt", "x")


def test_capture():
    capture = Capture(4)
    capture.add(1, b"abcdef")
    capture.add(2, b"123")
    capture.add(2, b"456")
    assert capture.text() == ("abcd", "1234")
    assert capture.truncated


@pytest.fixture
def fake_environment(config, monkeypatch):
    environment = DockerExecutionEnvironment(config)
    monkeypatch.setattr(environment, "_sdk", lambda operation: operation(None))
    monkeypatch.setattr(environment, "_prepare", lambda client: "prepared-image")

    def create(client):
        environment.container_id = "owned-container"

    def remove(client):
        environment.container_id = None

    monkeypatch.setattr(environment, "_create", create)
    monkeypatch.setattr(environment, "_remove_sync", remove)
    return environment


async def test_lifecycle_and_image_retention(fake_environment):
    env = fake_environment
    assert env.status == EnvironmentStatus.CREATED
    await env.start()
    await env.start()
    assert env.status == EnvironmentStatus.RUNNING
    await env.reset()
    assert env.prepared_image_id == "prepared-image"
    await env.stop()
    await env.stop()
    assert env.status == EnvironmentStatus.STOPPED
    assert env.prepared_image_id == "prepared-image"
    with pytest.raises(InvalidEnvironmentState):
        await env.read_file("src/a.py")
    await env.start()
    await env.stop()


async def test_cleanup_on_exception(fake_environment):
    with pytest.raises(RuntimeError):
        async with fake_environment:
            raise RuntimeError("caller failed")
    assert fake_environment.status == EnvironmentStatus.STOPPED
    assert fake_environment.container_id is None


async def test_start_failure_cleanup(fake_environment, monkeypatch):
    def fail(client):
        fake_environment.container_id = "partial"
        raise RuntimeError("start failed")

    monkeypatch.setattr(fake_environment, "_create", fail)
    with pytest.raises(RuntimeError):
        await fake_environment.start()
    assert fake_environment.status == EnvironmentStatus.FAILED
    assert fake_environment.container_id is None


@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_cancellation_joins_worker(fake_environment, monkeypatch, cancel):
    env = fake_environment
    await env.start()
    entered, finished = threading.Event(), threading.Event()
    capture = Capture(10)

    def run(*args):
        entered.set()
        capture.abort.wait(5)
        finished.set()
        raise RuntimeError("terminated")

    monkeypatch.setattr(env, "_exec_sync", run)
    task = asyncio.create_task(env._run(["python"], "/", {}, capture, 5 if cancel else 0.1))
    while not entered.is_set():
        await asyncio.sleep(0.01)
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
        await task
    assert finished.is_set()
    assert env.container_id is None
    assert env.status == EnvironmentStatus.FAILED


async def test_cleanup_failure_is_explicit(fake_environment, monkeypatch):
    await fake_environment.start()

    def fail(client):
        raise RuntimeError("daemon unavailable")

    monkeypatch.setattr(fake_environment, "_remove_sync", fail)
    with pytest.raises(ContainerLifecycleError, match="unconfirmed"):
        await fake_environment.stop()
    assert fake_environment.container_id == "owned-container"
    assert fake_environment.status == EnvironmentStatus.FAILED


async def test_denial_events(fake_environment):
    await fake_environment.start()
    with pytest.raises(UnsafeCommand):
        await fake_environment.execute(CommandSpec(args=["docker", "ps"]))
    assert not (await fake_environment.apply_patch("bad")).applied
    files = list(fake_environment.config.artifact_dir.rglob("events.jsonl"))
    events = [json.loads(line) for line in files[0].read_text().splitlines()]
    assert sum(e["event"] == "policy_denied" for e in events) == 2
    await fake_environment.stop()


async def test_artifact_hardlink_does_not_truncate(tmp_path):
    manager = ArtifactManager(tmp_path / "artifacts", "a" * 32, [])
    path = Path(await manager.write("b" * 32, "stdout.txt", "original"))
    victim = tmp_path / "victim"
    victim.write_text("untouched")
    path.unlink()
    os.link(victim, path)
    with pytest.raises(ValueError):
        await manager.write("b" * 32, "stdout.txt", "overwrite")
    assert victim.read_text() == "untouched"


def test_cached_images_never_removed(config):
    from unittest.mock import MagicMock

    client = MagicMock()
    base = MagicMock(id="sha256:base", attrs={"Config": {"WorkingDir": "/testbed"}})
    prepared = MagicMock(id="sha256:prepared")
    client.images.get.side_effect = [base, prepared]
    env = DockerExecutionEnvironment(config)
    assert env._prepare(client) == "sha256:prepared"
    assert env.original_image_id == "sha256:base"
    client.images.pull.assert_not_called()
    client.images.remove.assert_not_called()
    client.api.build.assert_not_called()


def test_missing_image_never_pulled(config):
    from unittest.mock import MagicMock

    from docker.errors import ImageNotFound

    from perfpilot.execution.exceptions import ImagePreparationError
    from perfpilot.schemas.execution import PullPolicy

    config.pull_policy = PullPolicy.NEVER
    env = DockerExecutionEnvironment(config)
    client = MagicMock()
    client.images.get.side_effect = ImageNotFound("missing")
    with pytest.raises(ImagePreparationError, match="absent"):
        env._prepare(client)
    client.images.pull.assert_not_called()


async def test_docker_unavailable_without_false_cleanup(config, monkeypatch):
    from docker.errors import DockerException

    from perfpilot.execution.exceptions import DockerUnavailable

    def unavailable(**kwargs):
        raise DockerException("private connection details")

    monkeypatch.setattr("perfpilot.execution.docker.docker.from_env", unavailable)
    env = DockerExecutionEnvironment(config)
    with pytest.raises(DockerUnavailable, match="daemon is unavailable"):
        await env.start()
    assert env.status == EnvironmentStatus.FAILED
    await env.stop()


@pytest.mark.parametrize("error", [False, True])
def test_patch_rolls_back_write_errors(tmp_path, config, monkeypatch, error):
    import subprocess

    from perfpilot.execution import container_helper

    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("old\n")
    config.repository_dir = str(tmp_path)

    def git(root, patch, check):
        if check:
            return subprocess.CompletedProcess([], 0, "", "")
        (tmp_path / "src/a.py").write_text("partial modification\n")
        if error:
            raise subprocess.TimeoutExpired("git", 30)
        return subprocess.CompletedProcess([], 1, "", "failure")

    monkeypatch.setattr(container_helper, "git_apply", git)
    result = container_helper.apply_patch(PATCH, config.model_dump())
    assert not result["applied"]
    assert (tmp_path / "src/a.py").read_text() == "old\n"


async def test_cleanup_survives_artifact_disk_failure(fake_environment, monkeypatch):
    await fake_environment.start()

    async def broken(*args, **kwargs):
        raise OSError("artifact disk full")

    monkeypatch.setattr(fake_environment.artifacts, "event", broken)
    with pytest.raises(OSError, match="disk full"):
        await fake_environment.stop()
    assert fake_environment.container_id is None


async def test_cancellation_during_start_cleans_late_container(fake_environment, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def slow_create(client):
        entered.set()
        assert release.wait(3)
        fake_environment.container_id = "late-container"

    monkeypatch.setattr(fake_environment, "_create", slow_create)
    task = asyncio.create_task(fake_environment.start())
    while not entered.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0.01)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake_environment.container_id is None
    assert fake_environment.status == EnvironmentStatus.FAILED


def test_container_helper_python38_syntax():
    import ast

    from perfpilot.execution import container_helper

    ast.parse(Path(container_helper.__file__).read_text(), feature_version=(3, 8))
