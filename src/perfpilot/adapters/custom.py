"""Operator-provided Python repositories described by a TOML file (M15).

The operator builds and reviews the Docker image, writes the trusted workload file and chooses
pytest selections and path rules. This module only validates those inputs and maps them onto
the existing ``BenchmarkSpec`` and ``RetrievalConfig`` models, so every existing validator,
policy and engine applies unchanged. It never builds or pulls an image and never reads the
operator's host checkout: source reaches PerfPilot only through the pinned image.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from perfpilot.schemas.benchmarking import BenchmarkSpec, PerformanceConfig, VerificationPolicy
from perfpilot.schemas.differential import DifferentialPolicy, NormalizationConfig
from perfpilot.schemas.execution import EnvironmentConfig, Model, PullPolicy
from perfpilot.schemas.retrieval import RetrievalConfig

KIND = "custom_repository"
MAX_CONFIG_BYTES = 64 * 1024
MAX_WORKLOAD_BYTES = 1024**2
TASK_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
MINIMUM_SPEEDUP = 1.05


class CustomConfigError(ValueError):
    """The configuration, or a file it names, is invalid."""


def _default(model: type[Model], field: str) -> list[str]:
    value = model.model_fields[field].get_default(call_default_factory=True)
    return list(value)


def _extend(defaults: list[str], extra: list[str]) -> list[str]:
    """Operator rules extend the built-in defaults; they can never remove one."""
    return list(dict.fromkeys([*defaults, *extra]))


class TaskSection(Model):
    id: str
    repository: str = Field(min_length=1, max_length=200)
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    description: str = Field(default="", max_length=500)

    @field_validator("id")
    @classmethod
    def task_id(cls, value: str) -> str:
        if not TASK_ID.fullmatch(value):
            raise ValueError("Task id must match ^[a-z0-9][a-z0-9._-]{2,63}$")
        return value


class ImageSection(Model):
    reference: str = Field(min_length=1, max_length=256)
    id: str
    repository_dir: str
    python: str = "/usr/local/bin/python"

    @field_validator("id")
    @classmethod
    def pinned(cls, value: str) -> str:
        if not IMAGE_ID.fullmatch(value):
            raise ValueError("image.id must be the full immutable sha256:<64 hex> image ID")
        return value


class WorkloadSection(Model):
    file: str = Field(min_length=1)
    callable: str = "workload"
    setup: str | None = None


class CorrectnessSection(Model):
    selections: list[list[str]] = Field(min_length=1)
    allowed_baseline_failures: list[str] = Field(default_factory=list)
    allowed_baseline_xpasses: list[str] = Field(default_factory=list)
    timeout: float = Field(default=300, gt=0, le=3600, allow_inf_nan=False)


class PathsSection(Model):
    writable: list[str] = Field(min_length=1)
    protected: list[str] = Field(default_factory=list)
    inaccessible: list[str] = Field(default_factory=list)


class RetrievalSection(Model):
    mode: Literal["sie", "local"] = "sie"
    roots: list[str] | None = None
    excludes: list[str] = Field(default_factory=list)


class VerificationSection(Model):
    minimum_speedup: float = Field(default=MINIMUM_SPEEDUP, ge=MINIMUM_SPEEDUP, le=100)
    differential_policy: DifferentialPolicy = "off"
    interleaved_ab: bool = False


class DifferentialSection(Model):
    callable_module: str = Field(min_length=1, max_length=256)
    callable_name: str = Field(min_length=1, max_length=256)
    corpus_paths: list[str] = Field(default_factory=list)
    adversarial: Literal["none", "string", "table"] = "none"
    seed: int = 0
    max_cases: int = Field(default=500, ge=1, le=5000)
    timeout_seconds: int = Field(default=120, ge=5, le=600)
    normalization: NormalizationConfig = Field(default_factory=NormalizationConfig)

    @field_validator("corpus_paths")
    @classmethod
    def safe_corpus_paths(cls, values: list[str]) -> list[str]:
        for value in values:
            rel = PurePosixPath(value)
            if (
                not value
                or rel.is_absolute()
                or ".." in rel.parts
                or "\\" in value
                or "\x00" in value
            ):
                raise ValueError(
                    "differential.corpus_paths entries must be safe relative POSIX paths"
                )
        return values


class ResourcesSection(Model):
    cpus: float = Field(default=2, gt=0, le=8, allow_inf_nan=False)
    memory_gib: float = Field(default=2, gt=0, le=8, allow_inf_nan=False)
    process_limit: int = Field(default=256, ge=16, le=4096)


class CustomConfig(Model):
    schema_version: Literal[1]
    task: TaskSection
    image: ImageSection
    workload: WorkloadSection
    correctness: CorrectnessSection
    paths: PathsSection
    retrieval: RetrievalSection = Field(default_factory=RetrievalSection)
    performance: PerformanceConfig = Field(default_factory=PerformanceConfig)
    verification: VerificationSection = Field(default_factory=VerificationSection)
    differential: DifferentialSection | None = None
    resources: ResourcesSection = Field(default_factory=ResourcesSection)

    @model_validator(mode="after")
    def callable_timing(self) -> CustomConfig:
        if self.performance.method != "callable":
            raise ValueError("Custom repositories use callable timing only")
        return self


@dataclass(frozen=True)
class CustomTarget:
    """A validated operator repository: the engine spec plus its binding digests."""

    id: str
    config_path: Path
    config: CustomConfig
    spec: BenchmarkSpec
    retrieval: RetrievalConfig
    config_sha256: str
    workload_sha256: str
    spec_sha256: str
    retrieval_mode: Literal["sie", "local"] = "sie"

    @property
    def image_reference(self) -> str:
        return self.config.image.reference

    @property
    def image_id(self) -> str:
        return self.config.image.id


def _read_regular(path: Path, limit: int, what: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise CustomConfigError(f"{what} {path} must be an existing regular file (no symlinks)")
    if path.stat().st_size > limit:
        raise CustomConfigError(f"{what} {path} exceeds {limit} bytes")
    return path.read_bytes()


def _workload_file(base: Path, name: str) -> Path:
    """The trusted workload file, which must live inside the configuration directory."""
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts or "\x00" in name or "\\" in name:
        raise CustomConfigError("workload.file must be a relative path inside the config directory")
    candidate = base.joinpath(*relative.parts)
    current = base
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise CustomConfigError("workload.file must not traverse symlinks")
    if not candidate.resolve().is_relative_to(base):
        raise CustomConfigError("workload.file must stay inside the config directory")
    return candidate


def _check_workload(source: str, callable_name: str, setup: str | None) -> None:
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise CustomConfigError(f"Workload file is not valid Python: {error.msg}") from None
    defined = {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef)  # synchronous callables only
    }
    for name in filter(None, (callable_name, setup)):
        if name not in defined:
            raise CustomConfigError(
                f"Workload file must define a top-level synchronous function {name}()"
            )


def _within(path: str, prefixes: list[str]) -> bool:
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in prefixes)


def spec_digest(spec: BenchmarkSpec, retrieval: RetrievalConfig) -> str:
    """Canonical digest of everything that decides what is measured, editable and searched.

    Host artifact locations are excluded; the live manifests bind the artifact root
    separately. Set-valued fields are sorted so the digest does not depend on hash seeds.
    """
    data: dict[str, Any] = spec.model_dump(
        mode="json", exclude={"cache_dir": True, "environment": {"artifact_dir"}}
    )
    data["environment"]["public_environment_keys"] = sorted(
        data["environment"]["public_environment_keys"]
    )
    policy = data["policy"]
    policy["allowed_baseline_failures"] = sorted(policy["allowed_baseline_failures"])
    search = retrieval.model_dump(mode="json", exclude={"storage_dir"})
    text = json.dumps({"spec": data, "retrieval": search}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def load_custom(
    path: Path, *, artifact_root: Path, storage_dir: Path | None = None
) -> CustomTarget:
    """Validate an operator configuration and build the engine specification.

    ``artifact_root`` is the CLI artifact directory; the task writes only under
    ``<artifact_root>/custom/<id>``. ``storage_dir`` is the shared retrieval store.
    """
    path = Path(path)
    raw = _read_regular(path, MAX_CONFIG_BYTES, "Configuration")
    try:
        document = tomllib.loads(raw.decode("utf-8"))
        config = CustomConfig.model_validate(document)
    except UnicodeDecodeError:
        raise CustomConfigError("Configuration must be UTF-8 TOML") from None
    except tomllib.TOMLDecodeError as error:
        raise CustomConfigError(f"Invalid TOML: {error}") from None
    except ValidationError as error:
        raise CustomConfigError(_summarize(error)) from None

    base = path.resolve().parent
    workload_path = _workload_file(base, config.workload.file)
    workload_bytes = _read_regular(workload_path, MAX_WORKLOAD_BYTES, "Workload file")
    try:
        workload_source = workload_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise CustomConfigError("Workload file must be UTF-8") from None
    if not workload_source.strip():
        raise CustomConfigError("Workload file is empty")
    _check_workload(workload_source, config.workload.callable, config.workload.setup)

    writable = config.paths.writable
    roots = config.retrieval.roots if config.retrieval.roots is not None else list(writable)
    if not roots:
        raise CustomConfigError("retrieval.roots must name at least one source root")
    outside = [root for root in roots if not _within(root, writable)]
    if outside:
        raise CustomConfigError(
            "retrieval.roots must lie inside paths.writable: " + ", ".join(outside)
        )

    config_sha256 = hashlib.sha256(raw).hexdigest()
    workload_sha256 = hashlib.sha256(workload_bytes).hexdigest()
    artifact_dir = Path(artifact_root) / "custom" / config.task.id
    try:
        environment = EnvironmentConfig(
            # The pinned immutable ID, never the mutable tag, is what every container runs.
            image=config.image.id,
            repository_dir=config.image.repository_dir,
            python_executable=config.image.python,
            cpus=config.resources.cpus,
            memory_bytes=int(config.resources.memory_gib * 1024**3),
            process_limit=config.resources.process_limit,
            writable_paths=list(writable),
            protected_paths=_extend(
                _default(EnvironmentConfig, "protected_paths"), config.paths.protected
            ),
            inaccessible_paths=_extend(
                _default(EnvironmentConfig, "inaccessible_paths"), config.paths.inaccessible
            ),
            # SWE-fficiency image artifacts do not exist in operator images.
            excluded_image_paths=[],
            pull_policy=PullPolicy.NEVER,
            artifact_dir=artifact_dir,
        )
        spec = BenchmarkSpec(
            benchmark_id=config.task.id,
            repository=config.task.repository,
            revision=config.task.revision,
            environment=environment,
            workload_source=workload_source,
            workload_callable=config.workload.callable,
            workload_setup_callable=config.workload.setup,
            test_commands=config.correctness.selections,
            historical_pass_to_pass=[],
            performance=config.performance,
            policy=VerificationPolicy(
                minimum_speedup=config.verification.minimum_speedup,
                allowed_baseline_failures=set(config.correctness.allowed_baseline_failures),
                allowed_baseline_xpasses=set(config.correctness.allowed_baseline_xpasses),
            ),
            correctness_timeout=config.correctness.timeout,
            cache_dir=artifact_dir / "baselines",
            provenance={
                "source": "perfpilot_custom_config",
                "config_sha256": config_sha256,
                "workload_sha256": workload_sha256,
                "image_reference": config.image.reference,
            },
        )
        retrieval = RetrievalConfig(
            source_roots=roots,
            source_excludes=_extend(
                _default(RetrievalConfig, "source_excludes"), config.retrieval.excludes
            ),
        )
        if storage_dir is not None:
            retrieval = retrieval.model_copy(update={"storage_dir": Path(storage_dir)})
    except ValidationError as error:
        raise CustomConfigError(_summarize(error)) from None
    return CustomTarget(
        id=config.task.id,
        config_path=path,
        config=config,
        spec=spec,
        retrieval=retrieval,
        config_sha256=config_sha256,
        workload_sha256=workload_sha256,
        spec_sha256=spec_digest(spec, retrieval),
        retrieval_mode=config.retrieval.mode,
    )


def _summarize(error: ValidationError) -> str:
    parts = []
    for item in error.errors()[:5]:
        location = ".".join(str(x) for x in item["loc"]) or "config"
        parts.append(f"{location}: {item['msg']}")
    return "Invalid configuration: " + "; ".join(parts)
