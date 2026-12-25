"""Local repository onboarding (M22).

The operator clones or copies repositories into ``<root>/repositories/<name>``. Studio
discovers direct children only, inspects them without running repository code, and keeps
operator-reviewed preparation files in ``<root>/repository_configs/<id>/``. The imported
repository is never modified.

Inspection reads files and runs ``git`` with system and global configuration disabled. ``git``
is refused for repositories whose local configuration could make it execute commands
(filters, fsmonitor, hooks, includes and similar), because ``git status`` and ``git archive``
honour them.

A configuration enters the guided workflow once its ``perfpilot.toml`` validates with a real
image ID and its workload no longer contains the template marker.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import subprocess
import tarfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPOSITORIES = "repositories"
CONFIGS = "repository_configs"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
LOCAL_ID = re.compile(r"^local-[a-z0-9-]{1,40}-[0-9a-f]{6}$")
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", ".tox", ".nox",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "build", "dist", ".eggs", "site-packages",
}  # fmt: skip
MAX_ENTRIES = 50_000
MAX_DEPTH = 6
MAX_PREVIEW = 4096
MAX_FILE = 64 * 1024
MAX_CONTEXT_BYTES = 256 * 1024**2
TEMPLATE_MARKER = "PERFPILOT-TEMPLATE"
PLACEHOLDER_ID = "sha256:" + "0" * 64
GIT_TIMEOUT = 20
MANIFESTS = (
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt",
    "requirements-test.txt", "dev-requirements.txt", "test-requirements.txt", "Pipfile",
    "Pipfile.lock", "poetry.lock", "uv.lock", "pdm.lock", "tox.ini", "noxfile.py",
    "environment.yml", "environment.yaml", "constraints.txt",
)  # fmt: skip
TEST_EXTRAS = ("test", "tests", "testing", "dev")
BENCH_FILE = re.compile(r"(^|/)(bench_[^/]*|[^/]*_bench(mark)?s?)\.py$")
BENCH_DIRS = {"bench", "benches", "benchmark", "benchmarks", "asv_bench", "perf"}
UNSAFE_SECTIONS = {"filter", "include", "includeif", "diff", "merge", "credential", "gpg"}
UNSAFE_CORE = {"fsmonitor", "hookspath", "sshcommand", "askpass", "editor", "pager", "gitproxy",
               "worktree", "attributesfile"}  # fmt: skip


class OnboardingError(ValueError):
    """An operator-visible refusal (HTTP 422 unless stated otherwise)."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


# Paths and identifiers


def sha(text: str | None) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()


def repositories_dir(root: Path) -> Path:
    return root / REPOSITORIES


def configs_dir(root: Path) -> Path:
    return root / CONFIGS


def local_id(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "repo"
    return f"local-{base}-{hashlib.sha256(name.encode()).hexdigest()[:6]}"


def _inside(base: Path, candidate: Path) -> bool:
    try:
        return candidate.resolve(strict=True).is_relative_to(base.resolve(strict=True))
    except (OSError, RuntimeError):
        return False


def candidates(root: Path) -> dict[str, Path]:
    """Direct children of repositories/ that are real directories with safe names."""
    base = repositories_dir(root)
    if not base.is_dir() or base.is_symlink():
        return {}
    found = {}
    for child in sorted(base.iterdir()):
        if child.name.startswith(".") or not NAME.fullmatch(child.name):
            continue
        if child.is_symlink() or not child.is_dir():
            continue
        if not _inside(base, child) or child.resolve().parent != base.resolve():
            continue
        found[local_id(child.name)] = child
    return found


def source_for(root: Path, repo_id: str) -> Path:
    if not LOCAL_ID.fullmatch(repo_id):
        raise OnboardingError("Unknown local repository", 404)
    path = candidates(root).get(repo_id)
    if path is None:
        raise OnboardingError("Unknown local repository", 404)
    return path


def config_dir(root: Path, repo_id: str) -> Path:
    if not LOCAL_ID.fullmatch(repo_id):
        raise OnboardingError("Unknown local repository", 404)
    return configs_dir(root) / repo_id


# Git, without executing repository-controlled configuration


def git_config_problems(repo: Path) -> list[str]:
    git = repo / ".git"
    if git.is_symlink() or (git.exists() and not git.is_dir()):
        return [".git must be a real directory (worktrees and submodule pointers are refused)"]
    if not git.is_dir():
        return ["not a Git repository"]
    if (git / "config.worktree").exists():
        return ["per-worktree Git configuration is refused"]
    try:
        text = (git / "config").read_text(errors="replace")[:MAX_FILE]
    except OSError:
        return []
    problems, section = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        header = re.match(r"^\[\s*([A-Za-z0-9.-]+)", line)
        if header:
            section = header.group(1).split(".")[0].lower()
            if section in UNSAFE_SECTIONS:
                problems.append(f"Git config section [{section}] can run commands")
            continue
        key = line.split("=", 1)[0].strip().lower()
        if section == "core" and key in UNSAFE_CORE:
            problems.append(f"Git config core.{key} can run commands or change file handling")
        if section == "extensions" and key == "worktreeconfig":
            problems.append("Git extensions.worktreeConfig is refused")
    return problems


def _git(repo: Path, *args: str, binary: bool = False, limit: int = 1024**2) -> Any:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(repo),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "LC_ALL": "C",
    }
    command = [
        "git", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}",
        "-c", f"safe.directory={repo}", "-c", "protocol.allow=never", "-C", str(repo), *args,
    ]  # fmt: skip
    done = subprocess.run(
        command, env=env, capture_output=True, timeout=GIT_TIMEOUT, stdin=subprocess.DEVNULL
    )
    if done.returncode != 0:
        raise OnboardingError(f"git {args[0]} failed: {done.stderr.decode(errors='replace')[:300]}")
    if len(done.stdout) > limit:
        raise OnboardingError(f"git {args[0]} output exceeds {limit} bytes")
    return done.stdout if binary else done.stdout.decode(errors="replace")


def git_state(repo: Path) -> dict[str, Any]:
    problems = git_config_problems(repo)
    if problems:
        return {"available": False, "problems": problems, "revision": None, "clean": False}
    try:
        revision = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").strip()
        status = _git(repo, "status", "--porcelain=v1", "--untracked-files=normal")
        branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    except (OnboardingError, subprocess.TimeoutExpired, OSError) as error:
        return {"available": False, "problems": [str(error)[:300]], "revision": None,
                "clean": False}  # fmt: skip
    changed = [line for line in status.splitlines() if line.strip()]
    return {
        "available": True,
        "problems": [],
        "revision": revision if re.fullmatch(r"[0-9a-f]{40}", revision) else None,
        "branch": branch,
        "clean": not changed,
        "changes": len(changed),
        "change_sample": changed[:10],
        "remote": _remote(repo),
    }


def _remote(repo: Path) -> str | None:
    try:
        text = (repo / ".git" / "config").read_text(errors="replace")[:MAX_FILE]
    except OSError:
        return None
    match = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', text)
    if not match:
        return None
    url = match.group(1)
    short = re.search(r"[:/]([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$", url)
    return short.group(1) if short else None


# Inspection (reads files only)


def _walk(repo: Path) -> tuple[list[str], bool]:
    files: list[str] = []
    truncated = False
    for current, dirs, names in os.walk(repo, followlinks=False):
        rel = Path(current).relative_to(repo)
        if len(rel.parts) >= MAX_DEPTH:
            dirs[:] = []
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info"))
        for name in sorted(names):
            files.append((rel / name).as_posix())
            if len(files) >= MAX_ENTRIES:
                return files, True
    return files, truncated


def _read_small(repo: Path, rel: str, limit: int = MAX_FILE) -> str | None:
    path = repo / rel
    if path.is_symlink() or not path.is_file() or not _inside(repo, path):
        return None
    if path.stat().st_size > limit:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _toml(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}


_SAFE_PEP508 = re.compile(r"^[A-Za-z0-9._\-\[\],=<>!~^+ ]{1,120}$")


def _dependency_group_reqs(pyproject: dict[str, Any]) -> list[str]:
    """Extract safe PEP 735 ``[dependency-groups]`` test requirements (excluding pytest)."""
    groups = pyproject.get("dependency-groups", {})
    if not isinstance(groups, dict):
        return []
    chosen = next((name for name in TEST_EXTRAS if name in groups), None)
    if chosen is None:
        return []
    collected: list[str] = []
    seen: set[str] = set()
    visited: set[str] = set()

    def _visit(group_name: str) -> None:
        if group_name in visited:
            return
        visited.add(group_name)
        entries = groups.get(group_name)
        if not isinstance(entries, list):
            return
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("include-group"), str):
                _visit(entry["include-group"])
            elif isinstance(entry, str):
                spec = entry.strip()
                if not spec or spec.lower() == "pytest":
                    continue
                if not _SAFE_PEP508.fullmatch(spec):
                    continue
                if spec not in seen:
                    seen.add(spec)
                    collected.append(spec)
                    if len(collected) >= 25:
                        return

    _visit(chosen)
    return collected


def inspect(repo: Path) -> dict[str, Any]:
    files, truncated = _walk(repo)
    fileset = set(files)
    top = {f.split("/")[0] for f in files}
    packages = sorted(
        {f.rsplit("/", 1)[0] for f in files if f.endswith("/__init__.py") and f.count("/") == 1}
        | {"/".join(f.split("/")[:2]) for f in files
           if f.startswith("src/") and f.endswith("/__init__.py") and f.count("/") == 2}
    )  # fmt: skip
    modules = sorted(f for f in files if "/" not in f and f.endswith(".py") and f != "setup.py")
    manifests = [m for m in MANIFESTS if m in fileset]
    manifests += sorted(f for f in files if "/" not in f and re.fullmatch(r"requirements.*\.txt", f)
                        and f not in manifests)  # fmt: skip
    test_dirs = sorted(
        d for d in ("tests", "test", "testing") if any(f.startswith(d + "/") for f in files)
    )
    test_files = [f for f in files if re.search(r"(^|/)(test_[^/]*|[^/]*_test)\.py$", f)]
    bench_files = sorted(
        f for f in files if f.endswith(".py") and (
            f.split("/")[0].lower() in BENCH_DIRS or BENCH_FILE.search(f)
        )
    )[:50]  # fmt: skip
    dockerfiles = sorted(
        f for f in files if re.search(r"(^|/)(Dockerfile[^/]*|[^/]*\.dockerfile)$", f)
    )[:20]
    pyproject = _toml(_read_small(repo, "pyproject.toml"))
    project = pyproject.get("project", {}) if isinstance(pyproject.get("project"), dict) else {}
    tool = pyproject.get("tool", {}) if isinstance(pyproject.get("tool"), dict) else {}
    setup_cfg = _read_small(repo, "setup.cfg") or ""
    requires = project.get("requires-python")
    if not requires:
        match = re.search(r"(?m)^\s*python_requires\s*=\s*(.+)$", setup_cfg)
        requires = match.group(1).strip() if match else None
    extras = project.get("optional-dependencies", {})
    pytest_config = [
        name for name, present in (
            ("pytest.ini", "pytest.ini" in fileset),
            ("pyproject.toml [tool.pytest.ini_options]", "pytest" in tool),
            ("setup.cfg [tool:pytest]", "[tool:pytest]" in setup_cfg),
            ("tox.ini [pytest]", "[pytest]" in (_read_small(repo, "tox.ini") or "")),
            ("conftest.py", "conftest.py" in fileset),
        ) if present
    ]  # fmt: skip
    return {
        "files_scanned": len(files),
        "truncated": truncated,
        "python_files": sum(1 for f in files if f.endswith(".py")),
        "packages": packages,
        "top_level_modules": modules[:20],
        "layout": "src" if any(p.startswith("src/") for p in packages) else "flat",
        "manifests": manifests,
        "project_name": project.get("name") if isinstance(project.get("name"), str) else None,
        "requires_python": requires if isinstance(requires, str) else None,
        "dependencies": [d for d in project.get("dependencies", []) if isinstance(d, str)][:50],
        "test_extras": [e for e in TEST_EXTRAS if isinstance(extras, dict) and e in extras],
        "test_group_deps": _dependency_group_reqs(pyproject),
        "test_dirs": test_dirs,
        "test_files": len(test_files),
        "pytest_config": pytest_config,
        "benchmarks": bench_files,
        "dockerfiles": dockerfiles,
        "compatible": bool(packages or modules or {"pyproject.toml", "setup.py"} & top),
    }


def python_version(requires: str | None) -> str:
    """The newest of 3.12, 3.11, 3.10 that the requirement admits (default 3.12)."""
    if not requires:
        return "3.12"
    try:
        from packaging.specifiers import InvalidSpecifier, SpecifierSet

        spec = SpecifierSet(requires)
        for version in ("3.12", "3.11", "3.10"):
            if spec.contains(version):
                return version
    except (ImportError, InvalidSpecifier):
        pass
    return "3.12"


# Configuration storage


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _read_config_file(path: Path) -> str | None:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE:
        return None
    return path.read_text(encoding="utf-8")


def identity(root: Path, repo_id: str) -> dict[str, Any] | None:
    text = _read_config_file(config_dir(root, repo_id) / "identity.json")
    return json.loads(text) if text else None


def saved_files(root: Path, repo_id: str) -> dict[str, str | None]:
    folder = config_dir(root, repo_id)
    return {
        "dockerfile": _read_config_file(folder / "Dockerfile"),
        "workload": _read_config_file(folder / "workload.py"),
        "config": _read_config_file(folder / "perfpilot.toml"),
    }


def image_reference(repo_id: str, revision: str) -> str:
    return f"perfpilot-local/{repo_id}:{revision[:12]}"


# Proposed files (deterministic templates)


def _install_lines(report: dict[str, Any]) -> list[str]:
    manifests = set(report["manifests"])
    lines = ["RUN pip install --no-cache-dir pytest"]
    if not report["test_extras"] and report.get("test_group_deps"):
        deps = " ".join(shlex.quote(d) for d in report["test_group_deps"])
        lines.append(f"RUN pip install --no-cache-dir {deps}")
    reqs = [m for m in report["manifests"] if re.fullmatch(r"(dev-|test-)?requirements.*\.txt", m)]
    for req in reqs:
        lines.append(f"RUN pip install --no-cache-dir -r {req}")
    if {"pyproject.toml", "setup.py", "setup.cfg"} & manifests:
        extra = f"[{report['test_extras'][0]}]" if report["test_extras"] else ""
        lines.append(f'RUN pip install --no-cache-dir -e ".{extra}"')
    return lines


NON_SOURCE = {"tests", "test", "testing", "docs", "doc", "examples", "example", "scripts",
              "tools", *BENCH_DIRS}  # fmt: skip


def _non_source(package: str) -> bool:
    parts = package.split("/")
    return parts[-1].lower() in NON_SOURCE or parts[0].lower() in NON_SOURCE


def propose(repo_id: str, name: str, report: dict[str, Any], git: dict[str, Any]) -> dict[str, Any]:
    """Deterministic proposals. Nothing here is executed or written."""
    revision = git["revision"]
    version = python_version(report["requires_python"])
    dockerfile = "\n".join([
        f"# PerfPilot proposal for {name} at {revision}. Review every line before building.",
        "# Build context (prepared by Studio): this Dockerfile plus source/, the output of",
        f"# `git archive {revision[:12]}` of the clean, pinned revision; no host files or history.",
        "# RUN steps can reach the network (pip downloads packages) unless you remove them.",
        f"FROM python:{version}-slim",
        "RUN apt-get update && apt-get install -y --no-install-recommends git \\",
        "    && rm -rf /var/lib/apt/lists/*",
        "WORKDIR /workspace/repo",
        "COPY source/ /workspace/repo/",
        *_install_lines(report),
        "RUN git init -q \\",
        "    && git -c user.name=PerfPilot -c user.email=perfpilot@example.invalid add -A \\",
        "    && git -c user.name=PerfPilot -c user.email=perfpilot@example.invalid \\",
        f'        commit -qm "{name} {revision} baseline"',
        "",
    ])  # fmt: skip
    package = (report["packages"] or [""])[0]
    module = (
        package.split("/")[-1]
        if package
        else (report["top_level_modules"] or ["module.py"])[0][:-3]
    )
    benchmarks = report["benchmarks"]
    hint = (
        "# Existing benchmark files you may adapt (read them in the analysis panel):\n"
        + "".join(f"#   {b}\n" for b in benchmarks[:5])
        if benchmarks else "# No benchmark files were found; write a representative call.\n"
    )  # fmt: skip
    workload = (
        f'"""Trusted workload for {name} ({TEMPLATE_MARKER}: replace before use).\n\n'
        "PerfPilot imports this file from the repository root and times workload() only.\n"
        "setup() runs once per sample and is not timed. Aim for 0.5-3 s per call, deterministic\n"
        'input and no network or file writes.\n"""\n\n'
        f"{hint}\n"
        f"import {module}  # noqa: F401\n\n\n"
        "def setup():\n    pass\n\n\n"
        "def workload():\n"
        f'    raise NotImplementedError("{TEMPLATE_MARKER}: call {module} realistically")\n'
    )
    test_dirs = report["test_dirs"] or []
    # Only library code is editable; tests, benchmarks, docs and examples never are.
    writable = [p for p in report["packages"] if not _non_source(p)] or [module]
    protected = sorted({
        *test_dirs,
        *(p for p in report["packages"] if _non_source(p)),
        *(b.split("/")[0] if "/" in b else b for b in benchmarks),
    } - set(writable))  # fmt: skip
    selections = test_dirs or ["."]
    title = git.get("remote") or name
    config = "\n".join([
        f"# PerfPilot configuration for {name}, generated by Studio from repositories/{name}.",
        "# Studio sets image.id after it builds the reviewed Dockerfile.",
        "schema_version = 1",
        "",
        "[task]",
        f'id = "{repo_id}"',
        f"repository = {json.dumps(title)}",
        f'revision = "{revision}"',
        f"description = {json.dumps(f'Local repository {name}; edit this description')}",
        "",
        "[image]",
        f'reference = "{image_reference(repo_id, revision)}"',
        f'id = "{PLACEHOLDER_ID}"',
        'repository_dir = "/workspace/repo"',
        'python = "/usr/local/bin/python"',
        "",
        "[workload]",
        'file = "workload.py"',
        'callable = "workload"',
        'setup = "setup"',
        "",
        "[correctness]",
        "# Narrow this to a fast, reliable selection; the baseline must pass it.",
        f"selections = [{json.dumps(selections)}]",
        "",
        "[paths]",
        f"writable = {json.dumps(writable)}",
        f"protected = {json.dumps(protected)}",
        "",
    ])  # fmt: skip
    return {"dockerfile": dockerfile, "workload": workload, "config": config,
            "python_version": version, "source": "deterministic_template"}  # fmt: skip


# Validation and saving


DANGEROUS = re.compile(r"(?i)--mount|--security|--network\s*=?\s*host|--privileged|--device")


def dockerfile_problems(text: str) -> list[str]:
    problems = []
    if len(text.encode()) > MAX_FILE:
        problems.append(f"Dockerfile exceeds {MAX_FILE} bytes")
    instructions = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not any(re.match(r"(?i)FROM\s+\S+", line) for line in instructions):
        problems.append("Dockerfile needs a FROM instruction")
    if DANGEROUS.search(text):
        problems.append(
            "Dockerfile uses --mount, --security, --network=host, --privileged or --device"
        )
    if re.search(r"(?im)^\s*(VOLUME|ONBUILD)\b", text):
        problems.append("VOLUME and ONBUILD are not allowed in PerfPilot images")
    if not re.search(r"(?im)^\s*COPY\s+source/?\s", text):
        problems.append("Dockerfile must COPY source/ (the pinned snapshot) into the image")
    return problems


def validate_files(
    root: Path, repo_id: str, files: dict[str, str], revision: str
) -> dict[str, Any]:
    """Validate operator files with the M15 loader. A placeholder image ID is substituted for
    validation only; the saved file keeps whatever the operator wrote."""
    from perfpilot.adapters.custom import CustomConfigError, load_custom

    problems: list[str] = []
    notes: list[str] = []
    for key in ("dockerfile", "workload", "config"):
        if len(files.get(key, "").encode()) > MAX_FILE:
            problems.append(f"{key} exceeds {MAX_FILE} bytes")
    problems += dockerfile_problems(files["dockerfile"])
    try:
        document = tomllib.loads(files["config"])
    except tomllib.TOMLDecodeError as error:
        return {"valid": False, "problems": [*problems, f"perfpilot.toml: {error}"], "notes": notes}
    task = document.get("task", {}) if isinstance(document.get("task"), dict) else {}
    image = document.get("image", {}) if isinstance(document.get("image"), dict) else {}
    workload = document.get("workload", {}) if isinstance(document.get("workload"), dict) else {}
    if task.get("id") != repo_id:
        problems.append(f"task.id must stay {repo_id!r} (server-generated)")
    if task.get("revision") != revision:
        problems.append(f"task.revision must be the pinned revision {revision}")
    if image.get("reference") != image_reference(repo_id, revision):
        problems.append(f"image.reference must be {image_reference(repo_id, revision)!r}")
    if workload.get("file", "workload.py") != "workload.py":
        problems.append('workload.file must be "workload.py"')
    image_id = image.get("id")
    if TEMPLATE_MARKER in files["workload"]:
        notes.append("The workload still contains the template marker; edit it before registering.")
    try:
        ast.parse(files["workload"])
    except SyntaxError as error:
        problems.append(f"workload.py is not valid Python: {error.msg} (line {error.lineno})")
    import tempfile

    target = None
    with tempfile.TemporaryDirectory(prefix="perfpilot-local-") as folder:
        base = Path(folder)
        text = files["config"]
        if image_id in (None, PLACEHOLDER_ID):
            notes.append("image.id is set after Studio builds the image.")
        (base / "perfpilot.toml").write_text(text)
        (base / "workload.py").write_text(files["workload"])
        try:
            target = load_custom(base / "perfpilot.toml", artifact_root=base / "artifacts")
        except CustomConfigError as error:
            problems.append(str(error)[:600])
    return {
        "valid": not problems,
        "problems": problems,
        "notes": notes,
        "tests": sum(len(s) for s in target.spec.test_commands) if target else None,
        "writable": list(target.spec.environment.writable_paths) if target else None,
    }


def save(root: Path, repo_id: str, files: dict[str, str]) -> dict[str, Any]:
    repo = source_for(root, repo_id)
    git = git_state(repo)
    if not git["available"] or not git["revision"]:
        raise OnboardingError("Git state unavailable: " + "; ".join(git["problems"]))
    if not git["clean"]:
        raise OnboardingError(
            f"Commit or stash {git['changes']} working-tree change(s) first; preparation needs a "
            "clean, pinned snapshot."
        )
    result = validate_files(root, repo_id, files, git["revision"])
    if not result["valid"]:
        raise OnboardingError("Configuration not saved: " + "; ".join(result["problems"]))
    folder = config_dir(root, repo_id)
    previous = identity(root, repo_id) or {}
    docker_sha = hashlib.sha256(files["dockerfile"].encode()).hexdigest()
    keep = (
        previous.get("image_id")
        and previous.get("revision") == git["revision"]
        and (previous.get("files_sha256") or {}).get("dockerfile") == docker_sha
    )
    image_id = previous["image_id"] if keep else None
    if image_id:  # the reviewed image still matches: keep it pinned
        files = {**files, "config": _pin(files["config"], image_id)}
    elif PLACEHOLDER_ID not in files["config"]:
        files = {**files, "config": _pin(files["config"], PLACEHOLDER_ID)}
    _atomic_write(folder / "Dockerfile", files["dockerfile"].encode())
    _atomic_write(folder / "workload.py", files["workload"].encode())
    _atomic_write(folder / "perfpilot.toml", files["config"].encode())
    record = {
        "schema_version": 1,
        "id": repo_id,
        "source": f"{REPOSITORIES}/{repo.name}",
        "name": repo.name,
        "revision": git["revision"],
        "remote": git.get("remote"),
        "image_reference": image_reference(repo_id, git["revision"]),
        "image_id": image_id,
        "created_at": previous.get("created_at") or datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
        "files_sha256": {k: hashlib.sha256(v.encode()).hexdigest() for k, v in files.items()},
    }
    _atomic_write(folder / "identity.json", (json.dumps(record, indent=2) + "\n").encode())
    return {**result, "identity": record}


IMAGE_ID_LINE = re.compile(r'(?ms)^(\[image\][^\[]*?^id\s*=\s*)"[^"]*"')


def _pin(text: str, image_id: str) -> str:
    updated, count = IMAGE_ID_LINE.subn(lambda m: f'{m.group(1)}"{image_id}"', text, count=1)
    if count != 1:
        raise OnboardingError('perfpilot.toml needs an [image] section with an id = "..." line')
    return updated


def set_image_id(root: Path, repo_id: str, image_id: str) -> None:
    """Pin the built image in perfpilot.toml (only the [image] id line) and identity.json."""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise OnboardingError("Docker returned an unexpected image ID")
    folder = config_dir(root, repo_id)
    text = _read_config_file(folder / "perfpilot.toml") or ""
    updated = _pin(text, image_id)
    _atomic_write(folder / "perfpilot.toml", updated.encode())
    record = identity(root, repo_id) or {}
    record.update(image_id=image_id, image_built_at=datetime.now(UTC).isoformat())
    _atomic_write(folder / "identity.json", (json.dumps(record, indent=2) + "\n").encode())


def write_provenance(root: Path, repo_id: str, record: dict[str, Any]) -> None:
    """Written only by the Studio build child after a successful build (M23)."""
    text = json.dumps({"schema_version": 1, **record}, indent=2) + "\n"
    _atomic_write(config_dir(root, repo_id) / "provenance.json", text.encode())


def read_provenance(root: Path, repo_id: str) -> dict[str, Any] | None:
    text = _read_config_file(config_dir(root, repo_id) / "provenance.json")
    return json.loads(text) if text else None


# Status and registration


def status(root: Path, repo_id: str, repo: Path | None = None) -> dict[str, Any]:
    from perfpilot.adapters.custom import CustomConfigError, load_custom

    record = identity(root, repo_id)
    files = saved_files(root, repo_id) if record else {}
    out: dict[str, Any] = {
        "configured": bool(record and all(files.values())),
        "identity": record,
        "image_built": bool(record and record.get("image_id")),
        "workload_edited": bool(files.get("workload"))
        and TEMPLATE_MARKER not in (files.get("workload") or ""),
        "config_valid": False,
        "config_error": None,
        "registered": False,
        "revision_drift": None,
    }
    if out["configured"]:
        try:
            load_custom(
                config_dir(root, repo_id) / "perfpilot.toml",
                artifact_root=root / "artifacts" / "cli",
            )
            out["config_valid"] = True
        except CustomConfigError as error:
            out["config_error"] = str(error)[:300]
    pinned = _toml(files.get("config")).get("image", {}) if out["configured"] else {}
    out["image_pinned"] = bool(record and pinned.get("id") == record.get("image_id"))
    needed = ("config_valid", "workload_edited", "image_built", "image_pinned")
    out["registered"] = all(bool(out[key]) for key in needed)
    if repo is not None and record:
        git = git_state(repo)
        if git.get("revision") and git["revision"] != record.get("revision"):
            out["revision_drift"] = (
                f"repositories/{repo.name} is now at {git['revision'][:12]}; the configuration and "
                f"image are pinned to {record['revision'][:12]}. Re-analyze to move forward."
            )
    return out


def registered(root: Path) -> dict[str, Path]:
    """Configuration paths of local repositories that may enter the guided workflow."""
    base = configs_dir(root)
    if not base.is_dir() or base.is_symlink():
        return {}
    found = {}
    for folder in sorted(base.iterdir()):
        if folder.is_symlink() or not folder.is_dir() or not LOCAL_ID.fullmatch(folder.name):
            continue
        try:
            if status(root, folder.name)["registered"]:
                found[folder.name] = folder / "perfpilot.toml"
        except (OSError, ValueError):
            continue
    return found


def discover(root: Path) -> dict[str, Any]:
    items = []
    for repo_id, repo in candidates(root).items():
        git = git_state(repo)
        report = inspect(repo)
        items.append({
            "id": repo_id,
            "name": repo.name,
            "path": f"{REPOSITORIES}/{repo.name}",
            "git": git,
            "inspection": report,
            "status": status(root, repo_id, repo),
        })  # fmt: skip
    return {"schema_version": 1, "directory": f"{REPOSITORIES}/", "items": items}


def analyze(root: Path, repo_id: str) -> dict[str, Any]:
    from perfpilot.studio.workload_discovery import discover_workload

    repo = source_for(root, repo_id)
    git = git_state(repo)
    if not git["available"] or not git["revision"]:
        raise OnboardingError("Git state unavailable: " + "; ".join(git["problems"]))
    report = inspect(repo)
    if not report["compatible"]:
        raise OnboardingError("No Python package, module, pyproject.toml or setup.py was found")
    proposal = propose(repo_id, repo.name, report, git)
    discovery = discover_workload(
        repo,
        repo_id=repo_id,
        revision=git["revision"],
        config_dir=config_dir(root, repo_id),
    )
    previews = {}
    for rel in [*report["benchmarks"][:5], *report["dockerfiles"][:3]]:
        text = _read_small(repo, rel, MAX_PREVIEW * 4)
        previews[rel] = text[:MAX_PREVIEW] if text is not None else None
    return {
        "schema_version": 1,
        "id": repo_id,
        "git": git,
        "inspection": report,
        "proposal": proposal,
        "previews": previews,
        "workload_discovery": discovery.model_dump(mode="json"),
        "ai_assistance": "not implemented; edit the proposals or paste your own files",
    }


# Build plan and context


def build_context(root: Path, repo_id: str) -> tuple[bytes, dict[str, Any]]:
    """The exact bytes sent to Docker: Dockerfile plus source/ from `git archive`."""
    record = identity(root, repo_id)
    if not record:
        raise OnboardingError("Save a configuration first")
    repo = source_for(root, repo_id)
    git = git_state(repo)
    if not git["available"]:
        raise OnboardingError("Git state unavailable: " + "; ".join(git["problems"]))
    if git["revision"] != record["revision"] or not git["clean"]:
        raise OnboardingError(
            "The repository changed since the configuration was saved; re-analyze"
        )
    dockerfile = saved_files(root, repo_id)["dockerfile"] or ""
    problems = dockerfile_problems(dockerfile)
    if problems:
        raise OnboardingError("; ".join(problems))
    source = _git(repo, "archive", "--format=tar", "--prefix=source/", record["revision"],
                  binary=True, limit=MAX_CONTEXT_BYTES)  # fmt: skip
    buffer = io.BytesIO()
    files = 0
    with tarfile.open(fileobj=io.BytesIO(source), mode="r:") as archive, \
            tarfile.open(fileobj=buffer, mode="w") as out:  # fmt: skip
        for member in archive.getmembers():
            if member.name.startswith("/") or ".." in Path(member.name).parts:
                raise OnboardingError(f"Unsafe archive member {member.name!r}")
            if member.isdev() or member.issym() and member.linkname.startswith("/"):
                continue
            data = archive.extractfile(member) if member.isfile() else None
            out.addfile(member, data)
            files += member.isfile()
        info = tarfile.TarInfo("Dockerfile")
        info.size = len(dockerfile.encode())
        info.mtime = 0
        out.addfile(info, io.BytesIO(dockerfile.encode()))
    context = buffer.getvalue()
    bases = re.findall(r"(?im)^\s*FROM\s+(?:--\S+\s+)?(\S+)", dockerfile)
    return context, {"files": files, "bytes": len(context), "bases": bases}


BUILD_TIMEOUT = 1800
BUILD_MEMORY = 4 * 1024**3


def build_plan(root: Path, repo_id: str, inspect_image: Any) -> dict[str, Any]:
    record = identity(root, repo_id) or {}
    context, facts = build_context(root, repo_id)
    dockerfile = saved_files(root, repo_id)["dockerfile"] or ""
    plan = {
        "schema_version": 1,
        "id": repo_id,
        "source": record.get("source"),
        "revision": record.get("revision"),
        "tag": record.get("image_reference"),
        "dockerfile_sha256": hashlib.sha256(dockerfile.encode()).hexdigest(),
        "context_sha256": hashlib.sha256(context).hexdigest(),
        "context_files": facts["files"],
        "context_bytes": facts["bytes"],
        "base_images": [
            {"reference": b, "present_locally": bool((inspect_image(b) or {}).get("id"))}
            for b in facts["bases"]
        ],  # fmt: skip
        "network": "Docker's default build network. RUN steps can reach the internet (for "
        "example pip). Absent base images are pulled.",
        "limits": {
            "timeout_seconds": BUILD_TIMEOUT,
            "memory_bytes": BUILD_MEMORY,
            "log_tail_bytes": 4096,
        },  # fmt: skip
        "isolation": "Classic Docker build API: no host mounts, build arguments, secrets or "
        "credential forwarding, and no privileged mode. This limits but does not "
        "remove the risk of malicious build steps.",
    }
    plan["plan_sha256"] = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    return {**plan, "dockerfile": dockerfile}


def confirmation(repo_id: str, action: str) -> str:
    return f"{action} {repo_id.rsplit('-', 1)[-1]}"
