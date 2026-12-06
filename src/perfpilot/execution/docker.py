"""Docker SDK execution, with blocking I/O owned by bounded worker threads."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import math
import re
import struct
import tarfile
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

import docker
from docker.errors import DockerException, NotFound

from perfpilot.execution import container_helper
from perfpilot.execution.artifacts import ArtifactManager
from perfpilot.execution.base import ExecutionEnvironment
from perfpilot.execution.exceptions import (
    ContainerLifecycleError,
    DockerUnavailable,
    ImagePreparationError,
    InfrastructureExecutionError,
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
    PatchResult,
    PullPolicy,
)

T = TypeVar("T")
LABEL = "io.perfpilot.environment"
KEEPALIVE = (
    "import signal,time; signal.signal(signal.SIGCHLD,signal.SIG_IGN); time.sleep(2147483647)"
)


def archive(files: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as tar:
        for name, data in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            item.mode = 0o600
            tar.addfile(item, io.BytesIO(data))
    return output.getvalue()


class Capture:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.stdout = bytearray()
        self.stderr = bytearray()
        self.truncated = False
        self.abort = threading.Event()
        self.lock = threading.Lock()

    def add(self, stream: int, data: bytes) -> None:
        with self.lock:
            target = self.stderr if stream == 2 else self.stdout
            available = max(0, self.limit - len(target))
            target.extend(data[:available])
            self.truncated |= len(data) > available

    def text(self) -> tuple[str, str]:
        with self.lock:
            return self.stdout.decode("utf-8", "replace"), self.stderr.decode("utf-8", "replace")


def receive(raw: Any, count: int, capture: Capture) -> bytes:
    result = bytearray()
    while len(result) < count and not capture.abort.is_set():
        try:
            chunk = raw.recv(count - len(result))
        except TimeoutError:
            continue
        if not chunk:
            break
        result.extend(chunk)
    return bytes(result)


class DockerExecutionEnvironment(ExecutionEnvironment):
    def __init__(
        self,
        config: EnvironmentConfig,
        *,
        verification_bundle: dict[str, str] | None = None,
        report_limit: int = 8 * 1024**2,
    ) -> None:
        # Operator capability: never pass a candidate-controlled bundle or expose this constructor.
        self._bundle = dict(verification_bundle or {})
        if any(
            not re.fullmatch(r"[a-zA-Z0-9_]+\.(py|json)", name) or len(content.encode()) > 1024**2
            for name, content in self._bundle.items()
        ):
            raise ValueError("Invalid trusted verification bundle")
        if sum(len(v.encode()) for v in self._bundle.values()) > 4 * 1024**2:
            raise ValueError("Verification bundle too large")
        if not 1024 <= report_limit <= 64 * 1024**2:
            raise ValueError("Invalid report limit")
        self._report_limit = report_limit
        self.config = config.model_copy(deep=True)
        self.environment_id = uuid.uuid4().hex
        self.container_id: str | None = None
        self.original_image_id: str | None = None
        self.prepared_image_id: str | None = None
        self._status = EnvironmentStatus.CREATED
        self._lock = asyncio.Lock()
        self._cleanup_required = False
        self.artifacts = ArtifactManager(
            config.artifact_dir,
            self.environment_id,
            [v for k, v in config.environment.items() if k not in config.public_environment_keys],
        )

    @property
    def status(self) -> EnvironmentStatus:
        return self._status

    def _sdk(self, operation: Callable[[Any], T]) -> T:
        try:
            client = docker.from_env(timeout=math.ceil(self.config.infrastructure_timeout))
        except DockerException:
            raise DockerUnavailable("Docker daemon is unavailable; check Docker access") from None
        with closing(client):
            return operation(client)

    async def _call(self, operation: Callable[[Any], T]) -> T:
        # Keep ownership across cancellation: a late create must not escape cleanup.
        task = asyncio.create_task(asyncio.to_thread(self._sdk, operation))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError as cancelled:
            try:
                await self._finish(task)
            except Exception as failure:
                # The caller's cancellation wins over a late worker error.
                raise cancelled from failure
            raise

    @staticmethod
    async def _finish(task: asyncio.Task[T]) -> T:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        return task.result()

    async def _transition(self, status: EnvironmentStatus) -> None:
        self._status = status
        await self.artifacts.event("lifecycle", status=status.value, container_id=self.container_id)

    def _preparation_key(self, image: Any) -> tuple[str, dict[str, Any], bytes]:
        self.original_image_id = image.id
        metadata = image.attrs["Config"]
        if metadata.get("Volumes") or metadata.get("OnBuild"):
            raise ImagePreparationError("Images declaring volumes or ONBUILD hooks are unsupported")
        root = self.config.repository_dir or metadata.get("WorkingDir")
        if not root or root == "/":
            raise ImagePreparationError("Configure an explicit repository directory")
        self.config.repository_dir = root
        config = self.config.model_dump(
            mode="json",
            include={
                "repository_dir",
                "python_executable",
                "writable_paths",
                "protected_paths",
                "inaccessible_paths",
                "excluded_image_paths",
                "workload_uid",
                "workload_gid",
                "max_file_bytes",
                "max_patch_bytes",
                "executable_paths",
            },
        )
        config["verification_enabled"] = bool(self._bundle)
        config["report_limit"] = self._report_limit
        helper = Path(container_helper.__file__).read_bytes()
        key = hashlib.sha256(
            image.id.encode()
            + helper
            + json.dumps(config, sort_keys=True).encode()
            + json.dumps(self._bundle, sort_keys=True).encode()
        ).hexdigest()
        return key, config, helper

    def _probe(self, client: Any) -> dict[str, Any]:
        """Report whether preparation would build an image. Never pulls or builds."""
        try:
            client.ping()
        except Exception:
            raise DockerUnavailable("Docker daemon is unavailable; check Docker access") from None
        try:
            image = client.images.get(self.config.image)
        except NotFound:
            return {
                "original_present": False,
                "original_image_id": None,
                "prepared_key": None,
                "prepared_present": False,
            }
        key, _, _ = self._preparation_key(image)
        try:
            client.images.get("perfpilot-prepared:" + key[:32])
            present = True
        except NotFound:
            present = False
        return {
            "original_present": True,
            "original_image_id": image.id,
            "prepared_key": key,
            "prepared_present": present,
        }

    async def preparation_status(self) -> dict[str, Any]:
        return await self._call(self._probe)

    def _prepare(self, client: Any) -> str:
        try:
            client.ping()
        except Exception:
            raise DockerUnavailable("Docker daemon is unavailable; check Docker access") from None
        try:
            if self.config.pull_policy == PullPolicy.ALWAYS:
                image = client.images.pull(self.config.image)
            else:
                try:
                    image = client.images.get(self.config.image)
                except NotFound:
                    if self.config.pull_policy == PullPolicy.NEVER:
                        raise ImagePreparationError(
                            "Image is absent and pull policy is never"
                        ) from None
                    image = client.images.pull(self.config.image)
            key, config, helper = self._preparation_key(image)
            tag = "perfpilot-prepared:" + key[:32]
            try:
                return str(client.images.get(tag).id)
            except NotFound:
                pass
            dockerfile = (
                f"FROM {image.id}\nUSER 0:0\n"
                "COPY helper.py config.json /opt/perfpilot/\n"
                + ("COPY bundle/ /opt/perfpilot-verification/\n" if self._bundle else "")
                + "RUN "
                + json.dumps(
                    [
                        self.config.python_executable,
                        "-I",
                        "-S",
                        "/opt/perfpilot/helper.py",
                        "prepare",
                    ]
                )
                + "\n"
            )
            context = archive(
                {
                    "Dockerfile": dockerfile.encode(),
                    "helper.py": helper,
                    "config.json": json.dumps(config).encode(),
                    **{"bundle/" + k: v.encode() for k, v in self._bundle.items()},
                }
            )
            deadline = time.monotonic() + self.config.preparation_timeout
            response = client.api.build(
                fileobj=io.BytesIO(context),
                custom_context=True,
                tag=tag,
                rm=True,
                forcerm=True,
                pull=False,
                network_mode="none",
                decode=True,
                # docker-py otherwise sends timeout=None: bound stalled build streams.
                timeout=max(1, math.ceil(self.config.preparation_timeout)),
                labels={"io.perfpilot.prepared": key},
            )
            diagnostic = ""
            for message in response:
                diagnostic = (diagnostic + str(message.get("stream", "")))[-2048:]
                if "error" in message:
                    raise ImagePreparationError(
                        "Preparation failed: " + str(message["error"])[:512] + "\n" + diagnostic
                    )
                if time.monotonic() > deadline:
                    raise ImagePreparationError("Image preparation exceeded its deadline")
            return str(client.images.get(tag).id)
        except (ImagePreparationError, DockerUnavailable):
            raise
        except Exception:
            raise ImagePreparationError(
                "Image preparation failed; check image, interpreter, Git and permissions"
            ) from None

    def _create(self, client: Any) -> None:
        container = client.containers.create(
            self.prepared_image_id,
            name="perfpilot-" + self.environment_id,
            labels={LABEL: self.environment_id},
            entrypoint=[self.config.python_executable, "-I", "-S", "-c"],
            command=[KEEPALIVE],
            user=f"0:{self.config.workload_gid}",
            working_dir=self.config.repository_dir,
            network_mode="bridge" if self.config.network_enabled else "none",
            nano_cpus=int(self.config.cpus * 10**9),
            mem_limit=self.config.memory_bytes,
            memswap_limit=self.config.memory_bytes,
            pids_limit=self.config.process_limit,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            tmpfs={"/tmp": f"rw,nosuid,nodev,size={self.config.temporary_bytes},mode=1777"},
            environment={"PYTHONDONTWRITEBYTECODE": "1", "HOME": "/tmp", "TMPDIR": "/tmp"},
            log_config=docker.types.LogConfig(type="none"),
            restart_policy={"Name": "no"},
            detach=True,
        )
        self.container_id = container.id
        container.start()
        container.reload()
        if container.status != "running":
            raise ContainerLifecycleError("Container did not reach running state")

    async def start(self) -> None:
        async with self._lock:
            await self._start()

    async def _start(self) -> None:
        if self.status == EnvironmentStatus.RUNNING:
            return
        try:
            await self._transition(EnvironmentStatus.STARTING)
            if self.container_id:
                await self._remove()
            if not self.prepared_image_id:
                self.prepared_image_id = await self._call(self._prepare)
            self._cleanup_required = True
            await self._call(self._create)
            await self._transition(EnvironmentStatus.RUNNING)
        except BaseException:
            await self._finish(asyncio.create_task(self._discard()))
            raise

    def _remove_sync(self, client: Any) -> None:
        identifier = self.container_id or "perfpilot-" + self.environment_id
        try:
            container = client.containers.get(identifier)
            if container.labels.get(LABEL) != self.environment_id:
                raise ContainerLifecycleError(
                    "Refusing cleanup of a container not owned by this environment"
                )
            container.remove(force=True, v=True)
        except NotFound:
            pass
        try:
            client.containers.get(identifier)
        except NotFound:
            self.container_id = None
            self._cleanup_required = False
            return
        raise ContainerLifecycleError("Container removal could not be confirmed")

    async def _remove(self) -> None:
        if not self.container_id and not self._cleanup_required:
            return
        try:
            await self._call(self._remove_sync)
        except Exception:
            raise ContainerLifecycleError(
                f"Cleanup unconfirmed for {self.container_id or self.environment_id}; check Docker"
            ) from None

    async def _discard(self) -> None:
        self._status = EnvironmentStatus.FAILED
        try:
            await self._remove()
        finally:
            await self.artifacts.event("lifecycle", status="failed", container_id=self.container_id)

    async def stop(self) -> None:
        async def cleanup() -> None:
            async with self._lock:
                self._status = EnvironmentStatus.STOPPING
                try:
                    try:
                        await self.artifacts.event(
                            "lifecycle", status="stopping", container_id=self.container_id
                        )
                    finally:
                        # Artifact disk errors must not prevent container cleanup.
                        await self._remove()
                except BaseException:
                    self._status = EnvironmentStatus.FAILED
                    raise
                await self._transition(EnvironmentStatus.STOPPED)

        task = asyncio.create_task(cleanup())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as cancelled:
            try:
                await self._finish(task)
            except Exception as failure:
                # Preserve cancellation; FAILED status and retained tracking record the failure.
                raise cancelled from failure
            raise

    async def reset(self) -> None:
        async with self._lock:
            try:
                await self._transition(EnvironmentStatus.STOPPING)
                await self._remove()
                await self._transition(EnvironmentStatus.STOPPED)
                await self._start()
            except BaseException:
                await self._finish(asyncio.create_task(self._discard()))
                raise

    def _require_running(self) -> str:
        if self.status != EnvironmentStatus.RUNNING or not self.container_id:
            raise InvalidEnvironmentState("Environment is not running; call start or reset")
        return self.container_id

    def _exec_sync(
        self,
        client: Any,
        identifier: str,
        args: list[str],
        cwd: str,
        environment: dict[str, str],
        capture: Capture,
        maintenance: bool,
    ) -> int:
        user = f"{0 if maintenance else self.config.workload_uid}:{self.config.workload_gid}"
        execution = client.api.exec_create(
            identifier,
            args,
            user=user,
            workdir=cwd,
            environment=environment,
            stdout=True,
            stderr=True,
        )
        if capture.abort.is_set():
            raise InfrastructureExecutionError("Execution aborted before start")
        connection = client.api.exec_start(execution["Id"], socket=True, tty=False)
        raw = getattr(connection, "_sock", connection)
        raw.settimeout(0.25)
        try:
            while not capture.abort.is_set():
                header = receive(raw, 8, capture)
                if not header:
                    break
                if len(header) != 8:
                    raise InfrastructureExecutionError("Incomplete Docker output frame")
                stream, size = struct.unpack(">BxxxI", header)
                while size and not capture.abort.is_set():
                    data = receive(raw, min(size, 65536), capture)
                    if not data:
                        raise InfrastructureExecutionError("Incomplete Docker output payload")
                    capture.add(stream, data)
                    size -= len(data)
        finally:
            connection.close()
        inspection = client.api.exec_inspect(execution["Id"])
        container = client.containers.get(identifier)
        container.reload()
        if inspection["Running"] or container.status != "running" or inspection["ExitCode"] is None:
            raise InfrastructureExecutionError("Container or command ended unexpectedly")
        return int(inspection["ExitCode"])

    async def _run(
        self,
        args: list[str],
        cwd: str,
        environment: dict[str, str],
        capture: Capture,
        timeout: float,
        maintenance: bool = False,
    ) -> int:
        identifier = self._require_running()
        worker = asyncio.create_task(
            asyncio.to_thread(
                self._sdk,
                lambda client: self._exec_sync(
                    client, identifier, args, cwd, environment, capture, maintenance
                ),
            )
        )
        try:
            return await asyncio.wait_for(asyncio.shield(worker), timeout)
        except BaseException as error:
            capture.abort.set()
            try:
                await self._finish(asyncio.create_task(self._discard()))
            except Exception as failure:
                if not isinstance(error, asyncio.CancelledError):
                    raise
                error.__cause__ = failure
            finally:
                try:
                    await self._finish(worker)
                except Exception:
                    pass
            raise

    async def _helper(self, request: dict[str, Any]) -> dict[str, Any]:
        identifier = self._require_running()
        request_id = uuid.uuid4().hex
        data = archive({request_id + ".json": json.dumps(request).encode()})
        try:
            await self._call(
                lambda client: client.api.put_archive(identifier, "/opt/perfpilot/inbox", data)
            )
            capture = Capture(
                max(
                    self.config.max_file_bytes * 6 + 8192,
                    self._report_limit * 6 + 8192 if self._bundle else 65536,
                )
            )
            code = await self._run(
                [self.config.python_executable, "-I", "-S", "/opt/perfpilot/helper.py", request_id],
                "/",
                {},
                capture,
                self.config.infrastructure_timeout,
                maintenance=True,
            )
            out, _ = capture.text()
            if code or capture.truncated:
                raise InfrastructureExecutionError("Container helper failed")
            response: dict[str, Any] = json.loads(out)
            if response.get("fatal"):
                await self._discard()
                raise InfrastructureExecutionError(str(response["error"]))
            return response
        except asyncio.CancelledError as cancelled:
            try:
                await self._finish(asyncio.create_task(self._discard()))
            except Exception as failure:
                raise cancelled from failure
            raise
        except InfrastructureExecutionError:
            await self._discard()
            raise
        except ContainerLifecycleError:
            raise
        except Exception:
            await self._discard()
            raise InfrastructureExecutionError("Container maintenance failed") from None

    async def _no_background_processes(self) -> None:
        identifier = self._require_running()
        processes = await self._call(lambda client: client.containers.get(identifier).top())
        if len(processes["Processes"]) != 1:
            await self._discard()
            raise InfrastructureExecutionError("Background workloads detected; container discarded")

    async def _persist(self, result: ExecutionResult) -> None:
        for name in ("stdout", "stderr"):
            result.artifacts[name] = await self.artifacts.write(
                result.execution_id, name + ".txt", getattr(result, name)
            )
        result.artifacts["metadata"] = str(
            self.artifacts.root / self.environment_id / result.execution_id / "result.json"
        )
        await self.artifacts.write_json(result.execution_id, result.model_dump(mode="json"))

    async def execute(self, command: CommandSpec) -> ExecutionResult:
        async with self._lock:
            return await self._execute_locked(command)

    async def execute_with_report(
        self, command: CommandSpec
    ) -> tuple[ExecutionResult, str | None, float]:
        """Operator-only bounded report retrieval; no caller-selected filesystem path."""
        if not self._bundle:
            raise InvalidEnvironmentState("Trusted verification capability is not enabled")
        async with self._lock:
            handle = uuid.uuid4().hex
            response = await self._helper({"action": "prepare_report", "handle": handle})
            if "error" in response:
                raise InfrastructureExecutionError(str(response["error"]))
            command = command.model_copy(
                update={
                    "args": [
                        str(response["path"]) if arg == "{report_path}" else arg
                        for arg in command.args
                    ]
                }
            )
            result = await self._execute_locked(command)
            started = time.monotonic()
            raw = None
            if self.container_id:
                response = await self._helper({"action": "read_report", "handle": handle})
                if "error" in response:
                    raise InfrastructureExecutionError(str(response["error"]))
                raw = str(response["content"])
            return result, raw, time.monotonic() - started

    async def _execute_locked(self, command: CommandSpec) -> ExecutionResult:
        self._require_running()
        self.artifacts.secrets.extend(
            v
            for k, v in command.environment.items()
            if v and k not in self.config.public_environment_keys
        )
        try:
            args = validate_command(command, self.config)
        except UnsafeCommand as error:
            await self.artifacts.event("policy_denied", operation="execute", reason=str(error))
            raise
        cwd_result = await self._helper({"action": "cwd", "path": command.working_directory})
        if "error" in cwd_result:
            await self.artifacts.event("policy_denied", operation="execute", reason="unsafe cwd")
            raise UnsafeCommand(str(cwd_result["error"]))
        started, monotonic = datetime.now(UTC), time.monotonic()
        capture = Capture(self.config.max_output_bytes)
        code = None
        status = ExecutionStatus.INFRASTRUCTURE_ERROR
        pending: BaseException | None = None
        try:
            code = await self._run(
                args,
                cwd_result["cwd"],
                {**self.config.environment, **command.environment},
                capture,
                command.timeout or self.config.default_timeout,
            )
            await self._no_background_processes()
            status = ExecutionStatus.SUCCEEDED if code == 0 else ExecutionStatus.FAILED
        except TimeoutError:
            status = ExecutionStatus.TIMED_OUT
        except asyncio.CancelledError as error:
            status, pending = ExecutionStatus.CANCELLED, error
            try:
                await self._finish(asyncio.create_task(self._discard()))
            except Exception as failure:
                # Cancellation stays pending; _discard leaves FAILED state and tracking.
                error.__cause__ = failure
        except Exception as error:
            pending = (
                error
                if isinstance(error, ContainerLifecycleError)
                else InfrastructureExecutionError(
                    "Docker execution failed; environment requires restart"
                )
            )
            await self._finish(asyncio.create_task(self._discard()))
        out, err = capture.text()
        result = ExecutionResult(
            execution_id=uuid.uuid4().hex,
            args=args,
            exit_code=code,
            stdout=out,
            stderr=err,
            started_at=started,
            completed_at=datetime.now(UTC),
            duration_seconds=time.monotonic() - monotonic,
            timed_out=status == ExecutionStatus.TIMED_OUT,
            output_truncated=capture.truncated,
            status=status,
        )
        try:
            await self._finish(asyncio.create_task(self._persist(result)))
        except Exception as failure:
            if not isinstance(pending, asyncio.CancelledError):
                raise
            pending.__cause__ = failure
        if pending:
            raise pending
        return result

    async def _file(self, path: str, content: str | None = None) -> dict[str, Any]:
        self._require_running()
        try:
            validate_path(path, self.config, write=content is not None)
        except UnsafeRepositoryPath as error:
            await self.artifacts.event("policy_denied", operation="file", reason=str(error))
            raise
        if content is not None and len(content.encode()) > self.config.max_file_bytes:
            raise UnsafeRepositoryPath("File exceeds configured size limit")
        request: dict[str, Any] = {"action": "read" if content is None else "write", "path": path}
        if content is not None:
            request["content"] = content
        response = await self._helper(request)
        if "error" in response:
            await self.artifacts.event(
                "policy_denied", operation="file", reason=str(response["error"])
            )
            if response.get("kind") == "FileNotFoundError":
                raise FileNotFoundError(str(response["error"]))
            raise UnsafeRepositoryPath(str(response["error"]))
        return response

    async def read_file(self, path: str) -> str:
        async with self._lock:
            return str((await self._file(path))["content"])

    async def write_file(self, path: str, content: str) -> None:
        async with self._lock:
            await self._file(path, content)

    async def apply_patch(self, patch: str) -> PatchResult:
        async with self._lock:
            self._require_running()
            try:
                container_helper.patch_paths(patch, self.config.model_dump())
            except ValueError as error:
                await self.artifacts.event("policy_denied", operation="patch", reason=str(error))
                return PatchResult(accepted=False, applied=False, error=str(error))
            reference = await self.artifacts.write(uuid.uuid4().hex, "patch.diff", patch)
            response = await self._helper({"action": "patch", "patch": patch})
            if "kind" in response:
                response = {"accepted": False, "applied": False, "error": response["error"]}
            return PatchResult(**response, patch_artifact=reference)
