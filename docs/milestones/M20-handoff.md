# M20 PerfPilot Studio — handoff

This is the December 2026 work-stoppage snapshot. The later implementation and current validation status are in [M20.md](M20.md).

Branch `m20-studio` (from `f1a40c0`). Nothing is pushed, merged or deployed. No paid inference was run.
Last updated at the point work stopped because of limited credits.

## State at a glance

| Part | State |
| --- | --- |
| Recorded replay workspace (Priority 1 and 2) | **Done, tested, committed** as `0c84eb8` |
| `perfpilot replay` plays demonstrations by `--run-id` | **Done, tested, committed** (`0c84eb8`) |
| Studio backend (Priority 3 to 5) | **Started, untested, not wired.** Four modules written (see below) |
| Studio frontend (New investigation, live job view) | Not started |
| Security tests, fixture-on-Docker test, Studio screenshots | Not started |
| Public deployment, warm instance | **Not done.** Needs your go-ahead after review |

## Replay (finished)

- Route `/investigations/:runId/replay`, entry points: hero and featured card on Overview ("Watch investigation") and the run page header.
- Files: `frontend/src/workspace/{replay.ts,useReplay.ts,Replay.tsx,Panels.tsx,replay.test.tsx}`, small edits in `App.tsx`, `api.ts`, `pages/Overview.tsx`, `pages/Investigation.tsx`, `style.css`, `tsconfig.json` (`resolveJsonModule`), and `src/perfpilot/cli/replay.py`.
- Behavior: all 47 recorded M19 events in recorded order, demo pace about 59 s (waits capped at 2 s, 0.6 s hold per visible event), also Slow demo, Recorded 1x and 4x. Play, pause, restart, step, skip to end, stage navigation, keyboard (space, arrows, R). A persistent RECORDED REPLAY banner and tab title. Recorded time and playback time are shown separately.
- No future leakage: every panel derives from `events.slice(0, revealed)`. Tabs stay locked until their event. Verdict and cost appear only at `run_completed`. Patch 2 is not labeled accepted until verification.
- Not done on purpose: no tool-to-source mapping (bundle strips `resolved`), no invented events or progress.
- Tests: 18 Vitest tests pass (8 new). `frontend/e2e/replay.check.mjs` ran 29 real-browser checks with 0 failures at 1920x1080, 1280, 768 and 390 px (needs the built frontend served on port 8000 and Playwright from `../video/node_modules`). `tests/unit/test_m20_replay_cli.py` has 3 passing tests. ruff, tsc and eslint were clean for the committed work.
- Screenshots of the replay were captured to `/tmp/m18/m20` and `/tmp/m18/m20b` (temporary). Re-run `node e2e/shoot.mjs http://127.0.0.1:8000 <dir>` to regenerate; they are not in the repository yet.

## Studio backend (unfinished, uncommitted work was saved as a WIP commit)

Files in `src/perfpilot/studio/`, written to the approved design but **never run or tested**:

- `security.py`: launch token (URL fragment), session cookie, CSRF, Host and Origin checks.
- `catalog.py`: allowlists (live task, scripted fixture, providers, model contracts from `examples/models`, policies), request models, argv builders (`[sys.executable, -m, perfpilot.cli, ...]`, no shell).
- `manifests.py`: manifest projection with maximum new spend, digest-bound approval (typed confirmation, recheck under lock, only `authorization_status` changes, audit log).
- `supervisor.py`: one active child job, file lock, JSONL ingestion with schema filter and redaction, bounded buffers, SSE-ready `events()`, cancel (one SIGINT), shutdown.
- `__init__.py` is empty. `ruff check` reports 16 style errors in these files (mostly line length and formatting; run `ruff format` then fix the rest). `mypy` was not run.

Known issues to check first in `supervisor.py`:
1. `_pump` assigns `code` inside `try` and then ignores it; `_finish` re-reads `proc.returncode`. Simplify.
2. `_ingest` detects a result line with a byte-string match on the first 200 bytes; better to parse first, then size-check by type.
3. Cancellation before any output waits up to 3 s for a first line, then signals anyway.

## Remaining work, in order

1. `studio/app.py`: parent FastAPI that mounts the unchanged public `create_app` at `/`, with Host/Origin/CSRF middleware, routes under `/api/v1/studio/`: `session` (GET, POST), `catalog`, `preflight`, `authorizations/{id}` (GET) and `.../approve` (POST), `runs` (POST), `jobs`, `jobs/{id}`, `jobs/{id}/events` (SSE with `Last-Event-ID`), `jobs/{id}/cancel`, `doctor`, `local-runs`. Lifespan shutdown calls `supervisor.shutdown()`.
2. `perfpilot studio` subcommand in `src/perfpilot/cli/app.py` (bind `127.0.0.1` only, print the token URL, no host flag).
3. Unit tests with a fake child script: security (Host, Origin, CSRF, token reuse), approval (stale digest, duplicate, consumed, only one field changes), duplicate starts, SSE order and reconnect, disconnect not cancelling, cancel races, shutdown, sensitive-output filtering, public app has no non-GET routes and the release context excludes `studio`.
4. Frontend: left rail or nav entry "New investigation" (shown only when `GET /api/v1/studio/session` succeeds), form, manifest review with maximum spend, typed confirmation, live job view reusing `Pipeline`, `Stream` and `stageStates` from the replay workspace (live events have the same `event` shape).
5. Real Docker test with the scripted fixture `algorithmic-fixture-v2` (label SCRIPTED), run alone: start, stream, cancel mid-run, check no owned containers remain. No paid inference.
6. Browser tests and screenshots of the Studio screens and the completed workspace.
7. Docs: add an M20 section to `README.md`, `docs/roadmap.md` and one `AGENTS.md` rule line; add a security audit note.
8. After your review: deploy the replay to Cloud Run as a new revision (previous revision `00007-qed` stays for rollback) and optionally keep one instance warm.

## Launch commands

```sh
# Replay on the public evidence dashboard (local copy of what Cloud Run serves)
cd frontend && pnpm install --frozen-lockfile && pnpm build && cd ..
PERFPILOT_STATIC_ROOT=$PWD/frontend/dist uv run python examples/dashboard_demo.py serve --bundle demo/evidence-m19
# open http://127.0.0.1:8000  (Watch investigation), or /investigations/a37e969c8b0b45e09cc0274977a7bc9f/replay

# Checks
cd frontend && npx tsc --noEmit && npx eslint src && npx vitest run
node e2e/replay.check.mjs http://127.0.0.1:8000 /tmp/shots
uv run pytest tests/unit/test_m20_replay_cli.py -q
```

## Deployment notes (not yet done)

- Cloud Run service `perfpilot-evidence`, project `cineforge-515716` (always pass `--project`), region `asia-south1`, current revision `00007-qed`, rollback `00005-vif`.
- Build from a clean `git archive` of the reviewed commit with `Dockerfile.release` (it already excludes everything outside `api/**` and `demo/evidence-m19/`, so Studio cannot ship).
- If you keep an instance warm for the mentoring window: `gcloud run services update perfpilot-evidence --project cineforge-515716 --region asia-south1 --min-instances 1`. **Restore afterwards:** `--min-instances 0`.

## Things to know

- `HANDOFF.md`, `.kiro/`, and local edits to `.gitignore`, `pyproject.toml` and `tests/unit/test_model_smoke.py` are unrelated to M20 and were never staged.
- No Studio code is reachable in public mode: nothing imports `perfpilot.studio` yet, and `perfpilot.api.app` is unchanged.
- Rules still apply: never print `.env.local`, never change historical evidence or optimization policies, never apply candidate patches to the host.
