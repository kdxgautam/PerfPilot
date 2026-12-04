# PerfPilot

PerfPilot is an autonomous performance engineering project for Python repositories.
**LLMs propose changes; deterministic execution and verification determine whether
those changes are acceptable.**

M1 supplies an asynchronous Docker repository execution engine independent of any
LLM or agent framework. See the [approved roadmap](docs/roadmap.md).
Milestone decisions and validation reports are maintained under
`docs/milestones/`; generated execution artifacts are excluded from Git.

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

## M2 verification

M2 adds an **operator-controlled** `VerificationEngine`, Pydantic benchmark/results
models, a structured pytest reporter, and deterministic correctness/performance
comparisons. `establish_baseline(spec, force=False)` and
`verify_candidate(spec, patch, candidate_id=None, refresh_baseline=False)` are async.
No LLM selects the verdict. Profiling remains separate from verification.

```sh
docker build --pull=false -t perfpilot-fixture:m2 tests/fixtures/benchmark
uv run pytest tests/integration/test_benchmarking.py -m 'not sympy' -q
uv run python examples/verification_demo.py
# Only the already cached, authorized image; no pull occurs:
uv run pytest tests/integration/test_benchmarking.py -m sympy -q -s
uv run python examples/verification_demo.py --sympy
```

The fixture image adds pytest to the M1 fixture. The official image already has
pytest. The sanitized SWE-fficiency adapter bundles only the task identity,
revision, original workload, selected test files and historical PASS_TO_PASS IDs;
it imports no evaluation harness and contains no reference patch. The original
workload's top-level ten-run script is removed when loading its callable. The
operator-selected pytest files run with plugin autoload disabled and `addopts`
cleared, so repository defaults cannot silently deselect tests. For this SymPy
snapshot that includes two additional slow tests. Every collected identity and
outcome remains in the report; historical IDs are reconciled individually.

Each correctness command, warm-up and sample uses a fresh non-root container.
Patches are reapplied independently. A local cross-process lease serializes M2
investigations for the operator account across engine instances and cache paths.
It cannot prevent unrelated host applications or other users from consuming CPU;
run measurements on an otherwise idle machine. M1 calls made directly outside
M2 do not acquire this lease.

The default measurement policy is two warm-ups, five measured samples, extending
to at most ten if the coefficient of variation exceeds 5%. Per-execution timeout
is 120 seconds; the overall performance-phase budget is 900 seconds, including
container overhead. Cleanup can extend the budget because confirmed termination
takes precedence over returning promptly. No retries or outlier removal occur.
All values are configurable before the investigation.

Callable timing imports the trusted workload before `timeit`, times a fixed
number of calls (default one), and divides by that count. Garbage collection is
disabled during callable timing by default and can be enabled explicitly. Process
timing measures subprocess launch through completion; that mode includes process
startup and leaves child GC behavior to the operator's command (reported as
`gc_enabled: null`). Process commands must use the configured Python with `-B -s`
and a script, `-c` or `-m`; environment-ignoring flags are rejected. Container startup,
patching, command execution, report retrieval and cleanup are recorded separately.
Workload time overlaps command time; do not add it again to the overhead total.

Baseline and candidate use the same pinned image, resources, workload, interpreter
flags (`-B -s`), fixed hash seed (default `0`) and single-thread numerical-library
environment settings. The runner records these settings and checks that Python
honors the hash seed by comparing a hash probe with a fresh interpreter. It rejects
isolated/environment-ignoring or optimized Python invocation. Environment settings
are verified; this does not prove every third-party native library honors its
thread-count variable.

The primary statistic is the median. Reports retain all warm-ups and measured
samples, mean, sample standard deviation, min, max and CV. The conservative
**observed speedup band** is `[min(baseline)/max(candidate),
max(baseline)/min(candidate)]`; it is not a statistical confidence interval.
Acceptance requires valid correctness, adequate samples, CV ≤5% for both series,
and the entire band at or above 1.05×. A band entirely below 1× is a performance
regression; one entirely below 1.05× gives `NO_SIGNIFICANT_IMPROVEMENT`; otherwise
the result is `INCONCLUSIVE`. The historical verdict name does not claim formal
statistical significance. Thresholds are never adjusted from observed results.

Correctness preserves canonical pytest node IDs and setup/call/teardown outcomes.
A previously passing test may not fail, error, skip, xfail, xpass or disappear.
Collection errors, duplicates, unexpected coverage changes, malformed evidence,
missing phases and incomplete sessions cannot yield acceptance. Both strict and
non-strict XPASS block acceptance. Existing skips and XFAIL remain explicit
coverage limitations. Pre-existing assertion failures invalidate a baseline by
default; an operator may name exact permitted failing IDs, whose failure
fingerprints must remain unchanged (or become passing). This never excuses test
errors, collection failures or missing evidence. Invalid baselines return
`BASELINE_INVALID` and stop candidate evaluation.

The small local JSON cache uses atomic replacement and bounded, link-safe reads.
Its identity includes the pinned image/prepared image, trusted bundle, revision,
workload, tests, policy, resources, interpreter/environment configuration and local
host/daemon identity. Entries expire after 24 hours by default; malformed or
inconsistent evidence is recomputed. Force refresh is explicit. Unclassified
private environment values disable caching; their values are not fingerprinted.
Only declared public measurement settings bypass artifact redaction. Cache and
report storage remain host-owned and are never mounted into workload containers.

The trusted bundle installer and bounded report retrieval are operator-only
capabilities. They must not be registered as unrestricted future agent tools.
Report files use generated paths, fixed ownership and size limits; stdout
truncation is harmless only when the separate report is complete. Container code
can still influence in-process Python reporting, timing or imports. Protected
files and host-side decisions **do not establish verification integrity against
arbitrary malicious source behavior**. M2 is for controlled local development.
Detailed actual results and acceptance status are maintained in
[the M2 implementation report](docs/milestones/M2.md).

## M3 diagnostic profiling

`profile_workload(spec, config=None)` profiles the unmodified trusted synchronous
callable in one fresh container. It reuses `BenchmarkSpec` and the sanitized SymPy
adapter. No candidate patch, correctness run, benchmark repetitions, baseline-cache
access, or verification verdict is involved. The operator-only bundle, report
retrieval and measurement lease are the same controls used by M2.

```python
from pathlib import Path
from perfpilot.adapters.swefficiency import sympy_26063
from perfpilot.profiling import ProfileConfig, profile_workload

# Inside an async function:
spec = sympy_26063(artifact_dir=Path("artifacts/sympy-m3"))
result = await profile_workload(spec, ProfileConfig())
print(result.status, result.summary_text, result.artifacts)
```

```sh
# Uses the cached M2 fixture; installs nothing:
docker build --pull=false -t perfpilot-fixture:m3 tests/fixtures/profiling
uv run pytest tests/integration/test_profiling.py -q -s
uv run python examples/profiling_demo.py
uv run python examples/profiling_demo.py --sympy
```

Defaults are one direct callable invocation, a 120-second command timeout, an
8 MiB JSON limit, at most 10,000 functions and 50,000 edges, 20 entries per ranking,
five callers and five callees per summarized hotspot, and a 32 KiB human summary.
All limits are configurable through `ProfileConfig`. M2 timeit iterations are not
multiplied into the profiling invocation count. Source include/exclude globs affect
only the repository-local ranking, not the global graph or edit permissions.

The standalone runner uses only the container standard library and works under
Python 3.10 as well as the Python 3.12 fixture. It imports the workload before
enabling `cProfile`, preserves M2's environment/interpreter checks and GC setting,
and disables profiling/restores GC even on a workload exception. `pstats` is
converted to versioned JSON inside that interpreter; no binary profile or marshal
payload is loaded on the host.

Function identities preserve the complete `(runtime filename, line, function
name)` tuple. Primitive/total counts and self/cumulative times retain cProfile's
semantics, including recursive edges. Function and caller tuples use different
count orders; the conversion is tested against actual recursive and mutually
recursive cProfile runs. Self time excludes subcalls. Cumulative time includes
subcalls and must not be summed across functions or graph edges. Undefined
per-call ratios are `null`. Self-time fractions use the full recorded profile
self-time total, including omitted functions when a report is truncated.

The four rankings are self time, cumulative time, total calls, and repository-local
cumulative time, with filename/line/name tie-breaking. Source paths are resolved
inside the container with no-follow component traversal and regular-file checks.
Protected repository content, stdlib, installed dependencies, trusted scripts,
built-ins and unknown/dynamic locations remain distinct. Potential editability
requires M1's write policy, not merely a repository-looking filename. No profile
path is used to read host source files.

Report retention prioritizes interleaved ranking leaders, then bounded one-hop
context; direct repository callers of external/native hotspots receive priority.
Remaining capacity goes to high-self-time functions and high-cumulative-time
edges. Function/edge limits and deterministic byte-limit reduction never leave
dangling edges. Reports expose original/retained counts, omissions, byte size,
self-time coverage, and whether rankings describe the original profile or only
retained evidence. Caller/callee context can be shortened independently of the
stored graph and reports its omitted relationship counts.

`ProfileResult` contains the typed report, bounded structured hotspot summaries,
text summary, image/workload identities, execution evidence and artifact paths.
Statuses distinguish success, truncated diagnostic evidence (`partial`), workload
failure, timeout, invalid reports and infrastructure errors. Completion of report
serialization does not imply completion of the workload. A failed workload may
retain useful partial statistics. Cancellation persists available evidence and
re-raises after cleanup; unconfirmed cleanup raises instead of returning success.
JSON and text artifacts use the existing host-owned artifact manager.

The execution lease spans preparation through cleanup, preventing concurrent M2
and M3 executions for this operator account. Preparation, imports, profiling,
analysis, command execution, retrieval and cleanup have separate timing fields.
Analysis time includes a sizing pass; final encoding/writing is included in command
time. Profile/import/analysis durations overlap command time and must not be added
to the host total again. Output limits bound exported evidence, not cProfile's
internal capture memory; M1's memory/process limits and timeout still apply.

cProfile's default high-resolution **elapsed** timings can include blocking and
waiting. Instrumentation adds overhead unevenly to Python and native calls, exposes
no native instruction-level detail, and covers the calling thread rather than a
complete multi-thread/process workload. No exact causal slowdown is inferred from
an M2 runtime measured separately. Imported source can interfere with in-process
profiling. These are diagnostic observations, not correctness or optimization
proofs, and aggregated call edges are not a chronological trace.

Measured evidence and acceptance status are in the
[M3 implementation report](docs/milestones/M3.md). M3 has been reviewed and M4 authorized.


## M4 source retrieval

M4 adds operator-controlled AST source indexing, exact source/symbol lookup, BM25,
SIE dense retrieval, reciprocal rank fusion and SIE reranking. SQLite stores source
metadata and reusable normalized NumPy vectors. Profile-guided queries expand exact
hotspot anchors with bounded runtime neighbors and up to eight discovered definitions.
The serialized context defaults to 48,000 bytes, with explicit omissions and provenance.
See the [M4 implementation and validation report](docs/milestones/M4.md).

```sh
# Cached public fixture, deterministic lexical fallback; no paid calls:
uv run python examples/retrieval_demo.py --evaluate --output artifacts/m4-offline.json
# Explicitly enabled live SIE; only approved public fixture source and derived queries:
uv run python examples/retrieval_demo.py --live --evaluate
# Cached official SymPy corpus; no image download:
uv run python examples/retrieval_demo.py --sympy --live --batch-size 64 --concurrency 4
```

Provide `SUPERLINKED_API_KEY` and optionally `SUPERLINKED_API_URL` through the host
environment or an explicitly selected `--credentials` file (example default:
`.env.local`). Only the approved `https://api.superlinked.com` endpoint is accepted.
Credentials never enter containers or index metadata. The embedding/reranking models,
request bounds and prices are configurable through `InferenceConfig`; corpus, retrieval,
context and storage bounds are in `RetrievalConfig`. Ordinary tests are offline.

Live work requires public-source approval and adequate credits before dispatch. All
M4 paid operations must use the same storage directory so smoke tests, indexing,
queries, reranking and retries share the $5 ledger. Unknown charges retain reservations;
provider-reported settled charges are recorded separately. `--index INDEX_ID` resumes
persisted batches, and `--profile RESULT_JSON` builds runtime-guided context from M3.
Interrupted indexing remains explicitly resumable and never serves incomplete dense
results. `--token-limit` configures the conservative token allowance (default 50 million);
it never raises the hard $5 ceiling. The example exits 2 for resumable indexing and 3
for degraded requested live retrieval. SIE reranker failure is `hybrid_degraded`; dense unavailability is
`lexical_fallback`. Neither represents successful full SIE retrieval.

Source export retains M1 protections and uses a narrowly scoped 64 MiB report allowance;
ordinary report limits remain unchanged. Protected tests, reference solutions, history,
secrets and evaluation labels are excluded from source transmission and future agent
context. Export, source approvals, inference credentials, billing, report retrieval,
policy changes and evaluation remain operator capabilities. M4 itself contains no
investigation agent or optimization generator.

## M5–M7 offline optimization workflow

The operator workflow in `perfpilot.agents.run_optimization` uses the existing
baseline, profiler, retrieval index and M2 verifier. Its two model roles investigate
runtime evidence and propose a patch. Only M2 can accept a candidate; the first
accepted patch is verified again against a refreshed baseline. The returned diff is
for human review and is never applied to the host repository.

```sh
docker build --pull=false -f tests/fixtures/optimization/Dockerfile -t perfpilot-fixture:m5 tests/fixtures
uv run python examples/optimization_demo.py
```

This example is a scripted fake-provider check of a genuine algorithmic fixture.
It is not live autonomous evidence. The exact authorization manifest is in
`docs/milestones/M5-M7.md`; `--live` prints a summary and does not dispatch
inference without `--authorize-live`. The default live path uses Vertex AI
Gemini 4 Neon in the global location; `--provider openai` explicitly selects
GPT-6.2 Sol through the Responses API using `OPENAI_API_KEY`. Both use the same
LLM financial ledger and shared SIE store. SymPy uses
its complete persisted index and does not re-embed. The run's configured SIE token
allowance is 75 million cumulatively; the $5 ceiling and unknown reservations stay
in the existing store. LLM limits are $10 per run and $20 cumulatively. The
stabilized fixture uses `unique_members(range(50000))` in a separately fingerprinted
benchmark. OpenAI tool limits default to 24 investigation and 12 optimization calls;
the 20-model-request and three-candidate limits remain. A new provider-specific
manifest must be authorized before another live run.

## M8–M9 evaluation evidence

Run `uv run python examples/evaluation_demo.py` to validate the retained 26063, 26710 and dependency-corrected 24884 evidence and generate `artifacts/m8-m9/evaluation.json`, `evaluation.md` and `safety.json`. The ten safety cases are simulated adversarial probes. The two independently verified results, inconclusive 24884 candidate, corrected environment and live accounting are documented in `docs/milestones/M8-M9.md`.

M9 closure derives termination reasons from host workflow state. Model termination prose is retained only as non-authoritative trace evidence. Historical records are preserved; the unified report labels initial measurements separately from independent confirmation and retains the dependency-corrected environment label for 24884. M10 is deferred.

## M11 investigation workspace

The local dashboard explores the three retained SymPy runs without running a model or Docker benchmark. It needs the Git-ignored `artifacts/` evidence from M4–M9, including `artifacts/m8-m9/evaluation.json`, the three workflow results, profiles, M4 retrieval evaluation, safety record and read-only ledgers.

```sh
uv sync
uv run python examples/dashboard_demo.py export
uv run python examples/dashboard_demo.py serve
# In another terminal:
cd frontend && pnpm install --frozen-lockfile && pnpm dev
```

Open `http://127.0.0.1:5173` in a current Chromium or Firefox browser. The API binds to `127.0.0.1:8000`; Vite proxies `/api` locally. The export writes a sanitized, hashed bundle to `artifacts/m11-demo` and refuses to replace an existing bundle. Remove only that generated bundle before intentionally regenerating it. The API reads the bundle and never accepts filesystem paths from clients. The bundle is a snapshot: usage values reflect export time.

Overview, investigation timeline and playback, runtime profile, matched SIE searches, hypotheses and approved source excerpts, generated diffs, verification, retrieval ablation, safety and usage are available. Playback is visibly historical. The 24884 result remains an initial, inconclusive measurement under a dependency-corrected NumPy 1.26.4 environment. Live workflow launch, arbitrary repository onboarding and patch application are deferred.

```sh
uv run pytest tests/unit -q
uv run pytest tests/integration -q
uv run ruff check .
uv run mypy src
uv build
cd frontend && pnpm test && pnpm typecheck && pnpm lint && pnpm build
```
