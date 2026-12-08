# Custom Python repositories (M15)

PerfPilot can run its offline verification and profiling engines, and later an approved live
investigation, on a Python repository you choose. You describe the repository in a TOML file
and build its Docker image yourself. PerfPilot validates both, pins the image by its immutable
ID and then uses the same engines, policies and approval files as the registered tasks.

PerfPilot never builds a Dockerfile, never pulls an image and never reads your host checkout.
Source code reaches PerfPilot only through the image you pinned.

## 1. Build and pin the image

The image must contain:

- the repository at `image.repository_dir`, as a Git repository with one baseline commit (no
  upstream history is needed or wanted);
- `git` at `/usr/bin/git`, used to apply candidate patches inside the container;
- `pytest`, plus the repository's test dependencies, for the configured Python executable;
- no `VOLUME` or `ONBUILD` instructions.

The python-tabulate example downloads a pinned commit tarball, checks its SHA-256 and commits
it as a single baseline:

```bash
docker build -t perfpilot-custom/tabulate:0.10.0 examples/custom/tabulate
docker image inspect perfpilot-custom/tabulate:0.10.0 --format '{{.Id}}'
```

Copy the printed `sha256:…` ID into `image.id`. Containers run that ID; the tag is recorded only
as provenance. If you rebuild the image, `repo check` reports the new ID and refuses until you
review it and update the config.

## 2. Write the config and workload

See [`examples/custom/tabulate/perfpilot.toml`](../examples/custom/tabulate/perfpilot.toml) and
[`examples/custom/fixture/perfpilot.toml`](../examples/custom/fixture/perfpilot.toml).

| Section | Keys | Notes |
|---|---|---|
| `task` | `id`, `repository`, `revision`, `description` | `id` matches `^[a-z0-9][a-z0-9._-]{2,63}$` and may not equal a registered task. `revision` is the 40-character commit the image contains. |
| `image` | `reference`, `id`, `repository_dir`, `python` | `id` is the full `sha256:<64 hex>` image ID. |
| `workload` | `file`, `callable`, `setup` | A regular file inside the config directory that defines top-level synchronous functions. It is imported from the repository root, and only `callable` is timed. |
| `correctness` | `selections`, `allowed_baseline_failures`, `timeout` | Lists of pytest arguments. The baseline must pass them. |
| `paths` | `writable`, `protected`, `inaccessible` | Candidate patches may change only existing files under `writable`. Your `protected` and `inaccessible` entries add to the built-in defaults (`.git`, `tests`, `test_*.py`, `conftest.py`, `*.patch` and others) and cannot remove any. |
| `retrieval` | `roots`, `excludes` | `roots` defaults to `paths.writable` and must lie inside it. `excludes` add to the defaults. |
| `performance` | `warmups`, `min_samples`, `max_samples`, `max_cv`, `timeout`, `budget`, `iterations` | Callable timing only. Aim for 0.5–3 s per sample with a CV of 5% or less. |
| `verification` | `minimum_speedup` | At least 1.05. |
| `resources` | `cpus`, `memory_gib`, `process_limit` | Container limits. |

Protect every test directory the defaults do not cover; for example, tabulate keeps its tests
in `test/`, so its config adds `protected = ["test", "benchmark"]`.

## 3. Check, profile and verify

```bash
uv run perfpilot repo check --config examples/custom/tabulate/perfpilot.toml
uv run perfpilot profile --config examples/custom/tabulate/perfpilot.toml
uv run perfpilot verify --config examples/custom/tabulate/perfpilot.toml --patch my.diff
```

`repo check` is read-only. It validates the config, inspects the local image without running it
and reports whether the prepared verification, profiling and snapshot images exist.

The first `profile` or `verify` refuses with exit code 5 and prints a preparation request: it
would build a prepared image from your pinned image. Review it, save it with `"status":
"approved"` and pass it with `--approval`. Custom repositories always need this approval; the
local fixture exemption does not apply. Any change to the image ID or preparation key
invalidates the approval.

Artifacts go under `artifacts/cli/custom/<id>/`. Every `--task` command keeps working
unchanged; pass exactly one of `--task` or `--config`.

## 4. Index the source for SIE (paid, separate approval)

```bash
uv run perfpilot repo index --config F                      # free preflight
uv run perfpilot repo index --config F --image-approval S   # if the snapshot image is new
uv run perfpilot repo index --config F --approval M         # after approving manifest M
```

The preflight exports the source snapshot from the pinned image, builds the AST index, reads
the SIE model catalog (no inference) and counts cached embeddings. If anything is missing, it
writes a pending `perfpilot_index_authorization` manifest under
`artifacts/cli/custom/<id>/authorizations/` and exits 5. The manifest binds the config and spec
digests, the image, snapshot and index identities, the aggregate hash of every representation
and of the missing set, the SIE model key and revision, and a conservative reservation (two
attempts per batch) checked against the shared $5 SIE ledger.

With `--approval`, every check is repeated. The manifest is consumed by exclusive file creation
before any request, the SIE client's cumulative ceilings are tightened to exactly the approved
reservation, and only the approved missing representations can be transmitted. The run must end
with a ready index and no misses; an outcome record is written beside the manifest.

## 5. Live investigation (cache only, separate approval)

```bash
uv run perfpilot optimize --config F --live [--provider openai]   # free preflight
uv run perfpilot optimize --config F --live --approval M          # one paid run
```

The preflight requires the verify, profile and snapshot images to be present and every
embedding to be cached; it never builds images or requests embeddings. Its
`perfpilot_custom_live_authorization` manifest adds the config and spec digests (tests, paths,
retrieval roots and exclusions, performance settings), image reference and retrieval roots to
the M14 fields. Any change refuses the run before payment. The M14 loader and the custom loader
reject each other's manifests. `optimize --config` without `--live` is a usage error.

The manifest also binds the retrieval store holding the SIE ledger and sets `fresh_baseline`:
the run re-measures the baseline at its start instead of reusing a cached one, because a stale
baseline can inflate or deflate initial verdicts. Its cumulative SIE limits are set to current
exposure plus this run's retrieval reservation, so the client enforces the per-run maximum. The
shared ceilings are $20, 500 M tokens and 10,000 requests; unresolved reservations always count.

## 6. Standalone report

```bash
uv run perfpilot repo report --config F --run RUN_ID
```

Writes `report.md`, `evidence.json` and, when a candidate was verified, `candidate.patch` under
`artifacts/cli/custom/<id>/reports/<run_id>/`. It validates the run's artifact digests first,
labels model findings and host verdicts, and never includes host paths or secrets. It refuses a run whose
authorization bound a different config or spec digest, or whose verification used a different
acceptance threshold. A speedup is reported only after independent confirmation. It does not
touch the evidence bundle or the dashboard. The patch is never applied to your checkout.
