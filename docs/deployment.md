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
