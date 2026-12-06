# Recorded demonstration evidence

The [new fixture execution clip](perfpilot-live-fixture.mp4) and [sanitized event summary](live-fixture-20261206.json) document a separate December 6 offline run. Its Docker profiling and verification were real; its model responses were scripted. The candidate was inconclusive and a repeated patch was denied. The clip renders actual event timestamps after the run; it is not a live screen recording or an autonomous SymPy result.

`evidence/` is an audited, portable export of three historical SymPy investigations. Its seven JSON records are listed with SHA-256 hashes in [`manifest.json`](evidence/manifest.json). They contain actual generated patches, selected public SymPy source spans, runtime profiles, agent findings, verification results, a frozen retrieval evaluation, safety outcomes and an accounting snapshot. [`SYMPY-LICENSE.txt`](evidence/SYMPY-LICENSE.txt) accompanies the source material.

The records are historical. They exclude credentials, host paths, provider continuation signatures, benchmark reference solutions, embedding databases, full evaluation databases and Docker images. `/testbed/` and `/opt/` paths in profile identities refer to **benchmark containers**, not the reviewer's host. Model-generated findings remain labeled separately from host verdicts.

Run the explorer from the repository root with `uv run python examples/dashboard_demo.py serve --bundle demo/evidence`; start the frontend with `cd frontend && pnpm install --frozen-lockfile && pnpm dev`. See the [full offline instructions](../docs/reproduction.md). The exporter is operator-only and requires the original ignored artifacts; a reviewer needs only this release bundle.
