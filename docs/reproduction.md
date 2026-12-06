# Reproduce the recorded demo and checks

The historical explorer works from `demo/evidence/`, a portable snapshot committed with the release. It requires **no Docker daemon, API key, original benchmark artifact, embedding database or provider access**. Dependency installation may use the network once; after installation, browsing and replay make local HTTP requests only.

## Reviewer quick start

From the repository root, use Python 3.12, uv, Node.js 24 and pnpm 10:

```sh
uv sync --locked
uv run python examples/dashboard_demo.py serve --bundle demo/evidence
```

In another terminal:

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

Open `http://127.0.0.1:5173/` in current Firefox or Chromium. The API binds to `127.0.0.1:8000` and returns `{"schema_version":1,"status":"ready","mode":"historical_evidence"}` at `/api/v1/health`. The frontend's Vite proxy forwards `/api` to localhost. Stop both processes with Ctrl-C. The release bundle is a snapshot: its accounting values do not change while browsing.

The Investigations section links to the three benchmark investigations and the separate live #26063 repeat. Each has Summary, Timeline, Patch and Proof tabs: the summary's expandable sections hold the findings and hypotheses, the runtime profile (both rankings, direct calls and source excerpts) and the attributed SIE searches; the timeline lists the recorded events by step; Patch shows the generated diff; Proof shows the separate initial and final verification. Evaluation holds the twelve-query SIE ablation, per-query results and index reuse. Safety holds the controls, probes, the live run's own accounting and the historical ledger snapshot. The old `/retrieval` and `/usage` addresses redirect there. The 24884 run has only an initial inconclusive measurement; its duplicate candidate was denied.

## Terminal replay and the developer CLI

`uv sync --locked` installs the `perfpilot` command (`uv run perfpilot ...` also works). Replay plays the same validated bundle in the terminal and starts no Docker container, retrieval provider or inference:

```sh
uv run perfpilot replay --task sympy__sympy-26063 --speed 20 --max-gap 2
uv run perfpilot replay --run-id 390e00e607794e4daa0d4c572b6486c1 --instant --json
```

With a Linux Docker Engine and the local `perfpilot-fixture:m5` image, `uv run perfpilot doctor` checks prerequisites, and `uv run perfpilot optimize --task algorithmic-fixture-v2` runs the controlled fixture. That run uses real Docker profiling and verification with scripted model responses. See [M13](milestones/M13.md) for every command, its exit codes and its limits.

## Verify the bundle without source artifacts

The API checks each requested entry against `demo/evidence/manifest.json` and rejects missing, changed, oversized, escaped or symlinked entries. This command verifies every recorded file before starting the UI:

```sh
python - <<'PY'
import hashlib, json
from pathlib import Path
root = Path('demo/evidence')
manifest = json.loads((root / 'manifest.json').read_text())
assert manifest['kind'] == 'recorded_evaluation_evidence'
assert len(manifest['runs']) == 3
for name, expected in manifest['files'].items():
    path = (root / name).resolve(strict=True)
    assert path.is_relative_to(root.resolve()) and path.is_file()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected, name
print(f"Verified {len(manifest['files'])} evidence files and three investigations")
PY
```

The upstream SymPy copyright, conditions and disclaimer accompany the excerpts as [`SYMPY-LICENSE.txt`](../demo/evidence/SYMPY-LICENSE.txt); see [third-party notices](../THIRD_PARTY_NOTICES.md).

## Product checks

After `uv sync --locked`, backend unit checks require no credentials or Docker. Docker integration tests require a working Linux Docker Engine and the already prepared local fixture and official SymPy images; a skipped test is not a pass. Do not pull images or run new paid evaluations merely to explore the release.

```sh
uv run pytest tests/unit -q
uv run pytest tests/integration -q
uv run ruff check .
uv run mypy src
uv build
cd frontend && pnpm test && pnpm typecheck && pnpm lint && pnpm build
```

The original live workflow and original benchmark artifacts are excluded from the portable demo. Operators with separately approved local images, source scope and financial manifests can use the existing execution and evaluation entry points described in the [milestone evidence](milestones/M8-M9.md). New source transmission, inference, image downloads or host patch application require separate authorization. The demo itself never performs those operations.
