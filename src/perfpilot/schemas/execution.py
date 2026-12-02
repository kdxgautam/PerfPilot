"""Validated public configuration and execution results."""

from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class EnvironmentStatus(StrEnum):
    CREATED = "created"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


class ExecutionStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    INFRASTRUCTURE_ERROR = "infrastructure_error"


class PullPolicy(StrEnum):
    NEVER = "never"
    IF_MISSING = "if_missing"
    ALWAYS = "always"


def environment_values(value: dict[str, str]) -> dict[str, str]:
    for key, item in value.items():
        if not key or "=" in key or "\x00" in key or "\x00" in item:
            raise ValueError("Invalid environment variable")
    return value


class EnvironmentConfig(Model):
    image: str = Field(min_length=1)
    repository_dir: str | None = None
    python_executable: str = "/usr/local/bin/python"
    cpus: float = Field(default=2, gt=0, allow_inf_nan=False)
    memory_bytes: int = Field(default=2 * 1024**3, gt=0)
    process_limit: int = Field(default=256, ge=16)
    default_timeout: float = Field(default=300, gt=0, allow_inf_nan=False)
    infrastructure_timeout: float = Field(default=60, gt=0, allow_inf_nan=False)
    preparation_timeout: float = Field(default=900, gt=0, allow_inf_nan=False)
    max_output_bytes: int = Field(default=1024**2, gt=0)
    max_file_bytes: int = Field(default=1024**2, gt=0)
    max_patch_bytes: int = Field(default=256 * 1024, gt=0)
    temporary_bytes: int = Field(default=128 * 1024**2, gt=0)
    network_enabled: bool = False
    environment: dict[str, str] = Field(default_factory=dict)
    public_environment_keys: set[str] = Field(default_factory=set)
    pull_policy: PullPolicy = PullPolicy.IF_MISSING
    artifact_dir: Path = Path("artifacts")
    writable_paths: list[str] = Field(default_factory=lambda: ["src"])
    protected_paths: list[str] = Field(
        default_factory=lambda: [
            ".git",
            "tests",
            "fixtures",
            "verification",
            "test_*.py",
            "conftest.py",
            ".env*",
            "*.pem",
            "*.key",
            "*.patch",
            "*.diff",
        ]
    )
    inaccessible_paths: list[str] = Field(
        default_factory=lambda: [".git", ".env*", "*.pem", "*.key", "*.patch", "*.diff"]
    )
    # Image-relative evaluation resources are removed without reading their contents.
    excluded_image_paths: list[str] = Field(default_factory=lambda: ["/tmp/patch.diff", "/perf.sh"])
    executable_paths: list[str] = Field(default_factory=list)
    workload_uid: int = Field(default=65532, ge=1)
    workload_gid: int = Field(default=65532, ge=1)

    @field_validator("image")
    @classmethod
    def image_name(cls, value: str) -> str:
        if value.startswith("-") or any(c.isspace() or c == "\x00" for c in value):
            raise ValueError("Invalid Docker image reference")
        return value

    @field_validator("repository_dir", "python_executable")
    @classmethod
    def absolute_path(cls, value: str | None) -> str | None:
        if value is not None:
            p = PurePosixPath(value)
            if not p.is_absolute() or ".." in p.parts or "\x00" in value or value == "/":
                raise ValueError("Expected an absolute non-root container path")
        return value

    @field_validator("writable_paths", "protected_paths", "inaccessible_paths")
    @classmethod
    def relative_rules(cls, value: list[str]) -> list[str]:
        for rule in value:
            if (
                not rule
                or rule.startswith("/")
                or ".." in PurePosixPath(rule).parts
                or "\x00" in rule
            ):
                raise ValueError("Path rules must be repository relative")
        return value

    @field_validator("excluded_image_paths", "executable_paths")
    @classmethod
    def absolute_rules(cls, value: list[str]) -> list[str]:
        for item in value:
            if (
                not item.startswith("/")
                or item == "/"
                or ".." in PurePosixPath(item).parts
                or "\x00" in item
            ):
                raise ValueError("Expected absolute container paths")
        return value

    _environment = field_validator("environment")(environment_values)


class CommandSpec(Model):
    args: list[str] = Field(min_length=1)
    working_directory: str = "."
    timeout: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    environment: dict[str, str] = Field(default_factory=dict)

    @field_validator("args")
    @classmethod
    def arguments(cls, value: list[str]) -> list[str]:
        if not value[0] or any("\x00" in arg for arg in value):
            raise ValueError("Command requires an executable and NUL-free arguments")
        return value

    _environment = field_validator("environment")(environment_values)


class ExecutionResult(Model):
    execution_id: str
    args: list[str]
    exit_code: int | None
    stdout: str
    stderr: str
    started_at: datetime
    completed_at: datetime
    duration_seconds: float = Field(ge=0)
    timed_out: bool = False
    output_truncated: bool = False
    status: ExecutionStatus
    artifacts: dict[str, str] = Field(default_factory=dict)


class PatchResult(Model):
    accepted: bool
    applied: bool
    modified_paths: list[str] = Field(default_factory=list)
    validation_output: str = ""
    error: str | None = None
    patch_artifact: str | None = None
    repository_state: str | None = None
