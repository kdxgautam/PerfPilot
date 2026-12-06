# M12B — Read-only deployment

The proposed Cloud Run image serves the React dashboard and the audited historical evidence bundle from one container. FastAPI exposes the existing read-only evidence endpoints and falls back to the React entry point for browser routes. The image contains only the API package, production frontend assets and `demo/evidence/`; it does not copy the optimization workflow, benchmark artifacts, Docker socket, provider credentials or writable ledgers.

## Build and inspect locally

From the repository root:

```sh
docker build -f Dockerfile.release -t perfpilot-evidence:local .
docker run --rm -p 8080:8080 perfpilot-evidence:local
```

In another terminal, verify the service and dashboard:

```sh
curl --fail http://127.0.0.1:8080/api/v1/health
curl --fail http://127.0.0.1:8080/api/v1/overview
curl --fail http://127.0.0.1:8080/ | head
```

The runtime uses a non-root UID and listens on Cloud Run's `PORT` (8080 by default). Evidence is baked into the image and validated against its manifest when requested. Runtime data is read-only; replay cannot invoke a model, start Docker, run benchmarks or apply a patch.

## Deployed service

Following operator approval, image `asia-south1-docker.pkg.dev/cineforge-515716/cineforge/perfpilot-evidence:m12b-20261205` (digest `sha256:e632477146801e7d14bbb4e97dae69f6f177fc68b366c90b21c6637095adc19b`) was deployed to project `cineforge-515716`, region `asia-south1`, service `perfpilot-evidence`. The public URL is <https://perfpilot-evidence-620483789265.asia-south1.run.app>. The service uses 1 vCPU, 512 MiB memory, zero minimum and one maximum instance, and a 30-second request timeout. Its invoker policy grants `allUsers` access to the read-only historical viewer.

Post-deployment checks returned HTTP 200 for `/api/v1/health`, `/api/v1/overview`, `/investigations` and `/`. The image has no provider credentials, writable ledger, benchmark artifacts, Docker daemon or optimization engine. The dashboard exposes historical evidence only.

## Redeployment — December 6, 2026

The operator redeployed image `asia-south1-docker.pkg.dev/cineforge-515716/cineforge/perfpilot-evidence:m12b-20261206-04f211f`, built from commit `04f211f` (digest `sha256:16688354799dccb4f9a86873d826ffd97f6f08871a5289e37b06dc9ca6960187`). Revision `perfpilot-evidence-00002-c46` serves 100% of traffic with the same resources, scaling, timeout and `allUsers` invoker policy. The previous revision `perfpilot-evidence-00001-f4z` remains available for rollback.

The image includes the pre-submission audit fixes. Before the push, a local run of the image confirmed that it contains no bytecode or host paths, runs as UID 10001 with uvicorn as PID 1, and stops within one second. Live checks returned:

- HTTP 200 for `/api/v1/health` (including `HEAD`), `/api/v1/overview`, `/api/v1/usage`, `/`, `/investigations` and `/retrieval`.
- HTTP 404 JSON for an unknown API path, a missing asset and a malformed path.
- Content-Security-Policy, `nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer` on responses.
- `no-cache` on the application shell and immutable caching on hashed assets.
- The overview still reports 2 of 3 tasks verified and a 1.60512× geometric mean.

## M14.1 deployment — December 7, 2026

With operator approval, image `asia-south1-docker.pkg.dev/cineforge-515716/cineforge/perfpilot-evidence:m14.1-20261207-d97c1b1` (digest `sha256:5888d9e1ab654f99a86778674422896dd053c5c1a5fd580e0ada8275645836fb`) was built from a clean `git archive` of commit `d97c1b1` and deployed by digest. Revision `perfpilot-evidence-00003-gin` was first deployed with no traffic and validated at its tagged URL, then given 100% of traffic. Resources, scaling (maximum one instance), the 30-second timeout and the `allUsers` invoker policy are unchanged. Revisions `perfpilot-evidence-00002-c46` (M12 dashboard) and `00001-f4z` remain available for rollback:

```sh
gcloud run services update-traffic perfpilot-evidence --project cineforge-515716 \
  --region asia-south1 --to-revisions perfpilot-evidence-00002-c46=100
```

Production checks against <https://perfpilot-evidence-620483789265.asia-south1.run.app>:

- **API (59 checks, 0 failures).** Each whole-file endpoint (overview, safety, usage, retrieval evaluation, demonstrations) re-serializes to its `manifest.json` SHA-256, and all nine bundle files match locally. All four runs return the same outcome, timeline, retrieval traces, candidate patches, patch digests, initial and final verification, and source excerpts as the committed bundle; both profile rankings return rows and call edges. The M14 figures are 1.924×, 6.22 s → 3.23 s, 457 tests, 24 tool calls, 8 model requests, $0.147 and 0 new embeddings, marked as not counted toward the evaluation. Unknown runs and API paths return 404.
- **Browser (35 checks, 0 failures, Chromium).** Overview results and live-run card; the three benchmark investigations and the live repeat, each with Summary, Timeline, Patch and Proof; #24884 shown as inconclusive with no independent confirmation; 50-row profile with two rankings, call relationships and source; Evaluation; Safety denials, probes, the live run's accounting and the separately labeled historical snapshot; `/usage` and `/retrieval` redirects; no horizontal overflow at 390 px on seven pages; no console errors.
- **Headers.** Content-Security-Policy, `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`; `no-cache` on the shell and immutable caching on hashed assets; `HEAD /api/v1/health` returns 200 and a missing asset returns 404.
