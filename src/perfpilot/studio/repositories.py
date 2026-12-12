"""The guided workflow's repository registry (M21).

Every repository the browser can name is listed here, keyed by a fixed catalogue id. The
browser never sends a path, URL, command or image: the server maps the id to a registered task
or to one operator configuration under ``examples/custom``. Preparation files are read from
those fixed locations only, as regular files with a size cap, and are shown, never executed.

Readiness is reported from local, read-only probes (``docker image inspect``; never a pull or
build). Checks that need the engine run as supervised CLI children through the same argument
builders as every other Studio job.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from perfpilot.adapters.fixture import FIXTURE_IMAGE, FIXTURE_TASK
from perfpilot.evaluation.authorization import LIVE_TASKS

MAX_FILE_BYTES = 256 * 1024
MAX_DRAFT_BYTES = 64 * 1024


class UnknownRepository(LookupError):
    """A catalogue id that is not registered. Maps to HTTP 404."""


@dataclass(frozen=True)
class Entry:
    id: str
    kind: str  # "registered", "custom" or "fixture"
    title: str
    task: str | None = None  # registered task id
    config: str | None = None  # repository-relative perfpilot.toml for custom entries


# Order is the display order. Custom configurations are an explicit allowlist, not a scan.
REGISTRY: tuple[Entry, ...] = (
    Entry("sympy-26063", "registered", "SymPy: symbolic matrix solving", task="sympy__sympy-26063"),
    Entry(
        "tabulate", "custom", "python-tabulate", config="examples/custom/tabulate/perfpilot.toml"
    ),
    Entry("sqlparse", "custom", "sqlparse", config="examples/custom/sqlparse/perfpilot.toml"),
    Entry(
        "sympy-26710", "registered", "SymPy: recorded evaluation task", task="sympy__sympy-26710"
    ),
    Entry(
        "sympy-24884", "registered", "SymPy: recorded evaluation task", task="sympy__sympy-24884"
    ),
    Entry("scripted-fixture", "fixture", "Scripted fixture (development)", task=FIXTURE_TASK),
)
BY_ID = {entry.id: entry for entry in REGISTRY}


def local_entries(root: Path) -> tuple[Entry, ...]:
    """Local repositories (M22) whose saved configuration is complete: validated config, real
    image ID and edited workload. They need no code change to appear here."""
    from perfpilot.studio import local

    out = []
    for repo_id in local.registered(root):
        record = local.identity(root, repo_id) or {}
        out.append(Entry(repo_id, "custom", f"Local: {record.get('name', repo_id)}",
                         config=f"{local.CONFIGS}/{repo_id}/perfpilot.toml"))  # fmt: skip
    return tuple(out)


def entries(root: Path | None = None) -> tuple[Entry, ...]:
    return REGISTRY if root is None else (*REGISTRY, *local_entries(root))


def entry(repo_id: str, root: Path | None = None) -> Entry:
    found = BY_ID.get(repo_id)
    if found is None and root is not None and repo_id.startswith("local-"):
        found = next((e for e in local_entries(root) if e.id == repo_id), None)
    if found is None:
        raise UnknownRepository(repo_id)
    return found


def custom_configs(root: Path) -> dict[str, Path]:
    """Catalogue id to configuration path, for allowlisted configurations that exist."""
    out = {}
    for item in entries(root):
        if item.config is not None:
            path = root / item.config
            if path.is_file() and not path.is_symlink():
                out[item.id] = path
    return out


def load_target(root: Path, artifacts: Path, repo_id: str) -> Any:
    """The validated custom target, scoped to the same artifact root the CLI child uses."""
    from perfpilot.adapters.custom import load_custom

    item = entry(repo_id, root)
    if item.config is None:
        raise UnknownRepository(repo_id)
    return load_custom(root / item.config, artifact_root=artifacts)


def registered_spec(root: Path, artifacts: Path, item: Entry) -> Any:
    from perfpilot.cli.tasks import build_spec

    assert item.task is not None
    return build_spec(item.task, artifacts)


def authorization_root(root: Path, artifacts: Path, repo_id: str) -> Path:
    """Where the CLI writes this repository's live authorizations."""
    item = entry(repo_id, root)
    if item.kind == "custom":
        return Path(load_target(root, artifacts, repo_id).spec.environment.artifact_dir)
    return artifacts


def authorization_schema(repo_id: str, root: Path | None = None) -> Any:
    from perfpilot.evaluation.authorization import CustomLiveAuthorization, LiveAuthorization

    return CustomLiveAuthorization if entry(repo_id, root).kind == "custom" else LiveAuthorization


# Capabilities


def capabilities(item: Entry) -> dict[str, Any]:
    if item.kind == "custom":
        return {"profile": True, "live": True, "repo_check": True, "index_check": True,
                "scripted": False}  # fmt: skip
    if item.kind == "fixture":
        return {"profile": False, "live": False, "repo_check": False, "index_check": False,
                "scripted": True}  # fmt: skip
    live = item.task in LIVE_TASKS
    return {"profile": live, "live": live, "repo_check": False, "index_check": False,
            "scripted": False}  # fmt: skip


def _limits(item: Entry) -> list[str]:
    if item.kind == "registered" and item.task not in LIVE_TASKS:
        return [
            "Recorded evaluation only. Live optimization is limited to sympy__sympy-26063 by "
            "the M14 authorization path, so this task offers no profiling or live run here.",
            "Its recorded result is on the Investigations and Evaluation pages.",
        ]
    if item.kind == "fixture":
        return ["Development and demonstration only: real Docker verification with scripted "
                "model responses and no paid inference."]  # fmt: skip
    if item.kind == "registered":
        return ["Source-index coverage is checked by the free preflight and shown on the "
                "manifest; there is no separate index command for registered tasks."]  # fmt: skip
    return []


# Summaries and preparation files


def _summary(root: Path, artifacts: Path, item: Entry) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": item.id,
        "kind": item.kind,
        "title": item.title,
        "config": item.config,
        "capabilities": capabilities(item),
        "limitations": _limits(item),
    }
    try:
        if item.kind == "custom":
            target = load_target(root, artifacts, item.id)
            spec = target.spec
            base.update(
                task=target.id,
                repository=spec.repository,
                revision=spec.revision,
                description=target.config.task.description,
                image_reference=target.image_reference,
                pinned_image_id=target.image_id,
                config_sha256=target.config_sha256,
            )
        else:
            spec = registered_spec(root, artifacts, item)
            base.update(
                task=item.task,
                repository=spec.repository,
                revision=spec.revision,
                description=(
                    "Local algorithmic fixture (unique_members over 50,000 items)"
                    if item.kind == "fixture"
                    else "SWE-fficiency task from the sanitized adapter data"
                ),
                image_reference=spec.environment.image,
                pinned_image_id=None,
            )
        base["workload_callable"] = spec.workload_callable
        base["test_selections"] = len(spec.test_commands)
        base["tests"] = sum(len(s) for s in spec.test_commands)
        base["config_error"] = None
    except Exception as error:  # an invalid config is shown as a blocker, never offered
        base["config_error"] = f"{type(error).__name__}: {str(error)[:300]}"
        base["capabilities"] = {k: False for k in base["capabilities"]}
    return base


def summaries(root: Path, artifacts: Path) -> list[dict[str, Any]]:
    return [_summary(root, artifacts, item) for item in entries(root)]


def _read_file(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(path.name)
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{path.name} exceeds {MAX_FILE_BYTES} bytes")
    return path.read_text(encoding="utf-8")


def _file(
    role: str, title: str, language: str, content: str | None, source: str, note: str = ""
) -> dict[str, Any]:
    return {
        "role": role,
        "title": title,
        "language": language,
        "source": source,
        "note": note,
        "available": content is not None,
        "content": content,
        "sha256": hashlib.sha256(content.encode()).hexdigest() if content is not None else None,
    }


def _tests_text(selections: list[list[str]]) -> str:
    lines = []
    for number, selection in enumerate(selections, 1):
        lines.append(f"# selection {number}: {len(selection)} pytest node(s)")
        lines.extend(selection)
    return "\n".join(lines) + "\n"


def preparation_files(root: Path, artifacts: Path, repo_id: str) -> list[dict[str, Any]]:
    """The four preparation views for one repository, from fixed server-side locations."""
    item = entry(repo_id, root)
    if item.kind == "custom":
        assert item.config is not None
        folder = (root / item.config).parent
        relative = folder.relative_to(root).as_posix()
        target = load_target(root, artifacts, repo_id)
        dockerfile = folder / "Dockerfile"
        docker_text = _read_file(dockerfile) if dockerfile.is_file() else None
        workload_name = target.config.workload.file
        return [
            _file(
                "environment",
                "Dockerfile",
                "dockerfile",
                docker_text,
                f"{relative}/Dockerfile",
                "Image built by the operator (CLI) or, for local repositories, by Studio's "
                "reviewed Prepare Docker image action. Nothing is built without that approval."
                if docker_text
                else "No Dockerfile is stored with this configuration.",
            ),  # fmt: skip
            _file(
                "workload",
                "Trusted workload",
                "python",
                _read_file(folder / workload_name),
                f"{relative}/{workload_name}",
            ),  # fmt: skip
            _file(
                "config",
                "perfpilot.toml",
                "toml",
                _read_file(root / item.config),
                item.config,
                f"config sha256 {target.config_sha256}",
            ),  # fmt: skip
            _file(
                "tests",
                "Correctness test selection",
                "text",
                _tests_text(target.spec.test_commands),
                f"{item.config} [correctness]",
                "Derived from [correctness].selections; used unchanged for baseline, "
                "candidates and confirmation.",
            ),  # fmt: skip
        ]
    spec = registered_spec(root, artifacts, item)
    env = spec.environment
    environment = {
        "image": env.image,
        "repository_dir": env.repository_dir,
        "python_executable": env.python_executable,
        "pull_policy": str(
            env.pull_policy.value if hasattr(env.pull_policy, "value") else env.pull_policy
        ),
        "writable_paths": list(env.writable_paths),
        "protected_paths": list(env.protected_paths),
        "cpus": env.cpus,
        "memory_bytes": env.memory_bytes,
    }
    benchmark = {
        "benchmark_id": spec.benchmark_id,
        "repository": spec.repository,
        "revision": spec.revision,
        "workload_callable": spec.workload_callable,
        "workload_setup_callable": spec.workload_setup_callable,
        "performance": spec.performance.model_dump(mode="json"),
        "minimum_speedup": spec.policy.minimum_speedup,
        "provenance": {k: v for k, v in spec.provenance.items() if k != "fields"},
    }
    if item.kind == "fixture":
        docker = _read_file(root / "tests/fixtures/Dockerfile")
        env_file = _file("environment", "Dockerfile", "dockerfile", docker,
                         "tests/fixtures/Dockerfile",
                         f"Builds {FIXTURE_IMAGE}, which is already prepared.")  # fmt: skip
        source = "src/perfpilot/adapters/fixture.py"
    else:
        env_file = _file("environment", "Environment specification", "json",
                         json.dumps(environment, indent=2) + "\n",
                         "src/perfpilot/adapters/swefficiency.py",
                         "No Dockerfile: this is the prebuilt SWE-fficiency image. PerfPilot "
                         "does not build or pull it.")  # fmt: skip
        source = (
            "src/perfpilot/adapters/data/"
            + (item.task or "").replace("sympy__", "").replace("-", "_")
            + ".json"
        )
    return [
        env_file,
        _file(
            "workload",
            "Trusted workload",
            "python",
            spec.workload_source,
            source,
            "Callable definition only; the dataset's timing harness is not loaded."
            if item.kind == "registered"
            else "",
        ),  # fmt: skip
        _file(
            "config",
            "Benchmark configuration",
            "json",
            json.dumps(benchmark, indent=2) + "\n",
            source,
            "Registered task: built in code from the sanitized adapter, not a TOML file.",
        ),  # fmt: skip
        _file(
            "tests", "Correctness test selection", "text", _tests_text(spec.test_commands), source
        ),  # fmt: skip
    ]


# Readiness (read-only local probes)


def inspect_image(reference: str) -> dict[str, Any] | None:
    """Local image metadata only; never pulls. ``None`` when absent or Docker is unavailable."""
    try:
        import docker
        from docker.errors import DockerException, ImageNotFound
    except ImportError:
        return None
    try:
        with closing(docker.from_env(timeout=10)) as client:
            image = client.images.get(reference)
            config = image.attrs.get("Config") or {}
            return {
                "id": image.id,
                "tags": list(image.tags),
                "created": image.attrs.get("Created"),
                "volumes": sorted((config.get("Volumes") or {}).keys()),
                "onbuild": list(config.get("OnBuild") or []),
            }
    except ImageNotFound:
        return None
    except DockerException:
        return {"error": "docker_unavailable"}
    except (OSError, RuntimeError):
        return {"error": "docker_unavailable"}


def readiness(root: Path, artifacts: Path, repo_id: str, inspect: Any = None) -> dict[str, Any]:
    inspect = inspect or inspect_image  # resolved at call time so tests can substitute it
    item = entry(repo_id, root)
    summary = _summary(root, artifacts, item)
    reference = summary.get("image_reference")
    found = inspect(reference) if reference else None
    docker_down = isinstance(found, dict) and found.get("error") == "docker_unavailable"
    local_id = None if docker_down or found is None else found["id"]
    pinned = summary.get("pinned_image_id")
    problems: list[str] = []
    commands: list[str] = []
    if summary.get("config_error"):
        problems.append(summary["config_error"])
    if docker_down:
        problems.append("Docker is not reachable from Studio; start Docker and check again.")
    elif local_id is None:
        problems.append(f"Image {reference} is not present locally.")
        if item.kind == "custom" and (item.config or "").startswith("repository_configs/"):
            commands.append("# Use Prepare Docker image under Local repositories in Studio")
        elif item.kind == "custom":
            folder = (root / (item.config or "")).parent.relative_to(root).as_posix()
            commands += [
                f"docker build -t {reference} {folder}",
                f"docker image inspect {reference} --format '{{{{.Id}}}}'",
                f"# copy the printed ID into image.id in {item.config}, then check again",
            ]
        elif item.kind == "fixture":
            commands.append(f"docker build -t {reference} tests/fixtures")
        else:
            commands.append(f"docker pull {reference}  # operator step; PerfPilot never pulls")
    elif pinned is not None and local_id != pinned:
        problems.append(
            f"Local image {local_id[:19]}… is not the pinned {pinned[:19]}…. Review the rebuilt "
            f"image, then update image.id in {item.config}."
        )
    if found and not docker_down and (found.get("volumes") or found.get("onbuild")):
        problems.append(
            "Image declares VOLUME or ONBUILD entries, which custom images may not use."
        )
    if item.kind == "custom" and not problems:
        commands.append(f"perfpilot repo check --config {item.config}")
    return {
        "schema_version": 1,
        "id": item.id,
        "repository": summary.get("repository"),
        "revision": summary.get("revision"),
        "image_reference": reference,
        "pinned_image_id": pinned,
        "local_image_id": local_id,
        "image_created": None if docker_down or found is None else found.get("created"),
        "image_ready": not problems,
        "problems": problems,
        "commands": commands,
        "pinning": "config image.id"
        if pinned
        else ("bound at preflight as original_image_id" if item.kind == "registered" else "tag"),
    }


# Manual onboarding: validation only


def validate_draft(root: Path, config_text: str, workload_text: str) -> dict[str, Any]:
    """Validate operator-supplied files in a private temporary directory.

    Nothing is written into the repository, registered, built or executed. A valid draft still
    has to be saved under ``examples/custom/<id>/`` and added to REGISTRY by the operator.
    """
    from perfpilot.adapters.custom import CustomConfigError, load_custom
    from perfpilot.cli.tasks import TASKS

    if len(config_text.encode()) > MAX_DRAFT_BYTES or len(workload_text.encode()) > MAX_DRAFT_BYTES:
        return {"valid": False, "problems": [f"Each file must be at most {MAX_DRAFT_BYTES} bytes"]}
    with tempfile.TemporaryDirectory(prefix="perfpilot-draft-") as folder:
        base = Path(folder)
        (base / "perfpilot.toml").write_text(config_text, encoding="utf-8")
        try:
            import tomllib

            name = tomllib.loads(config_text).get("workload", {}).get("file", "workload.py")
        except Exception:
            name = "workload.py"
        if not isinstance(name, str) or "/" in name or "\\" in name or name.startswith("."):
            return {"valid": False, "problems": ["workload.file must be a plain file name"]}
        (base / name).write_text(workload_text, encoding="utf-8")
        try:
            target = load_custom(base / "perfpilot.toml", artifact_root=base / "artifacts")
        except CustomConfigError as error:
            return {"valid": False, "problems": [str(error)[:600]]}
    problems = []
    if target.id in TASKS or target.id in {e.task for e in REGISTRY}:
        problems.append(f"Task id {target.id!r} collides with a registered task")
    found = inspect_image(target.image_reference)
    if isinstance(found, dict) and "error" in found:
        found = None
    image = "absent"
    if isinstance(found, dict) and found.get("id"):
        image = "matches" if found["id"] == target.image_id else "different"
    folder_hint = f"examples/custom/{target.id}"
    return {
        "valid": not problems,
        "problems": problems,
        "task": target.id,
        "repository": target.spec.repository,
        "revision": target.spec.revision,
        "image_reference": target.image_reference,
        "pinned_image_id": target.image_id,
        "local_image": image,
        "tests": sum(len(s) for s in target.spec.test_commands),
        "config_sha256": target.config_sha256,
        "next_steps": [
            f"Save the files as {folder_hint}/perfpilot.toml and {folder_hint}/{name}",
            f"Build and review the image yourself: docker build -t {target.image_reference} "
            f"{folder_hint}",
            f"Add Entry({target.id!r}, 'custom', ..., config='{folder_hint}/perfpilot.toml') to "
            "REGISTRY in src/perfpilot/studio/repositories.py and restart Studio",
            f"perfpilot repo check --config {folder_hint}/perfpilot.toml",
            f"perfpilot repo index --config {folder_hint}/perfpilot.toml  # free preflight",
        ],
    }
