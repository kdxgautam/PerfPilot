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

## M14.1 dashboard revision

Revision `perfpilot-evidence-00005-vif` replaced `00003-gin` on December 7, 2026 with image `…/cineforge/perfpilot-evidence:m14.1-20261207-11c0947` (digest `sha256:73c11f6a60f5443b8c29502c3d14c0794bf35469a2de6375dcd381b9c1a80bd2`). It served the `demo/evidence/` bundle until the M19 deployment below and remains available under the traffic tag `m141`.

## M19 dashboard deployment — versioned evidence bundle

With operator approval, the dashboard now serves `demo/evidence-m19/`, a versioned copy of the historical bundle with the M19 Stage 1 run added as a second labeled demonstration. `demo/evidence/` is unchanged. In the new bundle, every original file is byte-identical except `demonstrations.json`, which gains the M19 item; the M14 item in it is unchanged, and the seven three-case records and the 2/3 denominator are unchanged.

- **Image:** `asia-south1-docker.pkg.dev/cineforge-515716/cineforge/perfpilot-evidence:m19-20261209-658ced8`, digest `sha256:132e12304bfaf8d79dcf648871402f6a5c5566c5328880a1bfc5ea6d94b22adc`, built from a clean `git archive` of commit `658ced8` and deployed by digest. `Dockerfile.release` copies `demo/evidence-m19/` to `/app/evidence/`.
- **Revision:** `perfpilot-evidence-00007-qed` (tag `m19`) was deployed with no traffic, validated at <https://m19---perfpilot-evidence-w25htoeuta-el.a.run.app>, then given 100% of traffic. Resources, scaling, timeout and the `allUsers` invoker policy are unchanged.
- **Rollback:** `00005-vif` (tag `m141`) is kept; `00003-gin`, `00002-c46` and `00001-f4z` also remain.

```sh
gcloud run services update-traffic perfpilot-evidence --project cineforge-515716 \
  --region asia-south1 --to-revisions perfpilot-evidence-00005-vif=100
```

Checks, run against both the tagged URL and production:

- **API (60 checks, 0 failures).** Every manifest-listed file matches its SHA-256; all runs and both demonstrations return the committed outcome, timeline, traces, patches, verification and source excerpts. The M19 demonstration reports 2.106×, 6.159 s → 2.924 s, 457 tests, 19 tool calls, 12 model requests and $0.06941, and is marked as not counted toward the evaluation. One cold-start request timed out at 30 s and passed on retry with a 90 s client timeout.
- **Browser (38 checks, 0 failures, Chromium).** The overview labels 1.97× as the best verified speedup of the three-case evaluation and features the M19 run with its audit, the hypothesis-to-patch alignment limitation and the separately labeled related results (2.569× not semantically equivalent, ~148× unverified). The M19 Summary, Timeline, Patch and Proof tabs, the M14 run, Evaluation and Safety (per-run limits and accounting) all render; there is no horizontal overflow at 390 px and no console errors.

Serve the same bundle locally with `uv run python examples/dashboard_demo.py serve --bundle demo/evidence-m19`.

## M20 deployment — December 11, 2026

With operator approval, the recorded-replay dashboard is live. Image `asia-south1-docker.pkg.dev/cineforge-515716/cineforge/perfpilot-evidence:m20-20261211-152ecf6` (digest `sha256:5470928ca2583ac17d1364bc477defa143cabc6d311c306075c87b47d126bf6b`, built from commit `152ecf6`) was deployed as revision `perfpilot-evidence-00009-fir` (tag `m20`) and validated at its tagged URL before it took traffic.

- **Serving:** revision `perfpilot-evidence-00007-gqt` serves 100%. It uses the same image digest as `00009-fir` and adds `minScale=1` so one instance stays warm during the mentoring window.
- **Rollback:** `00009-fir` (same image, scale to zero) and `00007-qed` (the M19 dashboard, without replay) remain.
- **Public mode:** the Studio routes return 404 (`/api/v1/studio/session`). The image contains only the read-only API, the frontend and `demo/evidence-m19/`. The frontend probes that route once and logs the expected 404 in the browser console.
- **Checks on the tagged URL and on production:** 29 replay browser checks, 0 failures, including a full demo-pace run of about a minute at 1920×1080; the M19 dashboard browser checks passed 37 of 38, and the only failure was the console message from the Studio probe described above.

```sh
# Roll back to the M19 dashboard
gcloud run services update-traffic perfpilot-evidence --project cineforge-515716 \
  --region asia-south1 --to-revisions perfpilot-evidence-00007-qed=100

# After the mentoring round, restore the normal scale-to-zero configuration
gcloud run services update perfpilot-evidence --project cineforge-515716 \
  --region asia-south1 --min-instances 0
# then send traffic to the newest revision that update creates:
gcloud run services update-traffic perfpilot-evidence --project cineforge-515716 \
  --region asia-south1 --to-latest
```
