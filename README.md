# PerfPilot

PerfPilot is an autonomous performance engineering project for Python repositories.
**LLMs propose changes; deterministic execution and verification determine whether
those changes are acceptable.**

M1 supplies an asynchronous Docker repository execution engine independent of any
LLM or agent framework. See the [approved roadmap](docs/roadmap.md).
Detailed milestone reports are kept locally under `docs/milestones/` and are not
included in the Git repository.

## Install

Prerequisites: Linux Docker Engine with working CPU/memory/process controls and
permission to access its daemon, uv, and Python 3.12. uv can install Python 3.12
if necessary. Container Python is configured separately (the helper requires
Python 3.8 or newer). Compatible images must already contain Python and `/usr/bin/git`.

```sh
uv sync --locked
uv run pytest tests/unit -q
uv run ruff check .
uv run mypy src
uv build
```

No credentials, paid API, internet access, or Docker are required by unit tests
once dependencies are installed. `.env.example` documents optional test image
overrides; the library does not implicitly load `.env` or host environment values.

## Fixture integration and example

```sh
docker build -t perfpilot-fixture:m1 tests/fixtures
uv run pytest tests/integration -m 'integration and not sympy' -q -rs
uv run python examples/execution_demo.py
```

The fixture build can download a small Python base and Git packages. Tests only
use locally available images and explicitly skip with a reason if Docker or the
image is missing. Skips are not passes. Use `--basetemp=artifacts/test-runs/fixture`
after `mkdir -p artifacts/test-runs` when you want pytest artifacts retained at a
predictable location (pytest replaces
that selected base directory on subsequent runs).

## Required real SymPy smoke test

Only this benchmark image is currently authorized. Download it once, then test:

```sh
docker pull ghcr.io/swefficiency/swefficiency-images:sympy__sympy-26063
uv run pytest tests/integration -m sympy -q -rs
```

The smoke test uses `/testbed` and the Conda interpreter
`/opt/miniconda3/envs/testbed/bin/python`; startup and execution validate these
against the actual image. It imports SymPy, performs symbolic arithmetic and
integration, applies a harmless source comment, recreates the environment, and
checks restoration. It never reads or applies the human reference patch and does
not run the SWE-fficiency evaluation suite. **A skipped smoke test does not satisfy
M1 acceptance.** Both original and prepared images remain cached.

## Library usage

```python
import asyncio
from perfpilot.execution import CommandSpec, DockerExecutionEnvironment, EnvironmentConfig


async def main():
    config = EnvironmentConfig(
        image="perfpilot-fixture:m1",
        repository_dir="/testbed",
        python_executable="/usr/local/bin/python",
        writable_paths=["src"],
        pull_policy="never",
    )
    async with DockerExecutionEnvironment(config) as environment:
        result = await environment.execute(CommandSpec(args=["python", "src/calculation.py"]))
        print(result.exit_code, result.stdout)
        original = await environment.read_file("src/calculation.py")
        await environment.write_file("src/calculation.py", original + "# candidate\n")
        await environment.reset()
        assert await environment.read_file("src/calculation.py") == original


asyncio.run(main())
```

`start`, `execute`, `read_file`, `write_file`, `apply_patch`, `reset`, and `stop`
are asynchronous. Commands and maintenance operations serialize within one
environment. Paths and command working directories are repository-relative;
`CommandSpec.working_directory` defaults to `.`. Only the configured Python
executable is permitted by default; add trusted absolute paths through
`executable_paths` when needed. Shell and infrastructure executables remain denied.

Nonzero exits produce structured results. Timeouts discard the entire container
and return a timed-out result. Cancellation discards the container and re-raises
`CancelledError` after cleanup and worker completion. Call `reset()` or `start()`
before reuse. Infrastructure failures raise separate exceptions. `stop()` waits
for the current serialized operation; cancel its execution task to interrupt it.

Patches support existing regular text files with simple Git unified-diff paths.
Additions, deletions, renames, mode changes, binary patches, and symlink targets
are rejected. `reset()` discards all runtime modifications and restores the
prepared image, not the state before the last patch.

Artifacts are stored under `artifacts/<environment-id>/<execution-id>/`, with
stdout/stderr, metadata, accepted-format patch submissions, and lifecycle/denial
events. Capture is bounded per stream; excess output is discarded. Configured
environment values are redacted from persisted artifacts; raw returned results
are intended for trusted callers. Do not put secrets into repositories or images.

## Safety boundaries

Workloads run non-root with no capabilities, no new privileges, no host mounts,
no Docker socket, default-disabled networking, and CPU/memory/process limits.
Repository directories are not writable to workloads; only allowed existing
source files can be modified. Tests/fixtures and sensitive paths are protected.
Temporary scratch storage is bounded; no general writable-layer disk quota is
implemented.

Preparation removes known evaluation resources and hides Git history. Internal
maintenance helpers are root-owned, inaccessible to workloads, and use isolated
Python imports. Original images and Docker control access are trusted operator
resources and must not be exposed to future agents.

Protected files do **not** guarantee verification integrity against malicious
source behavior: source code can alter imports, monkeypatch functions, or affect
runtime test behavior. Docker is a controlled local development environment, not
a proven hostile multi-tenant sandbox. Only trusted prepared images are supported;
there is no insecure root-workload fallback.
