"""Local, authenticated Studio around the unchanged historical evidence app."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from perfpilot.api import create_app as public_app
from perfpilot.cli.settings import Paths, credential_presence
from perfpilot.cli.utility import local_runs
from perfpilot.studio import catalog as choices
from perfpilot.studio import manifests
from perfpilot.studio.security import COOKIE, COOKIE_PATH, CSRF_HEADER, SessionGate
from perfpilot.studio.supervisor import Busy, RunSupervisor


def create_app(
    paths: Paths,
    *,
    port: int = 8000,
    gate: SessionGate | None = None,
    supervisor: RunSupervisor | None = None,
) -> FastAPI:
    """Create the loopback-only operator app. The CLI owns the socket binding."""
    gate = gate or SessionGate(port)
    supervisor = supervisor or RunSupervisor(paths.root, paths.artifacts.parent / "studio")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await supervisor.shutdown()

    app = FastAPI(title="PerfPilot Studio", docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def access(request: Request, call_next: Any) -> Response:
        if not gate.host_ok(request.headers.get("host")):
            return JSONResponse({"detail": "Invalid Host"}, status_code=403)
        studio = request.url.path.startswith("/api/v1/studio/")
        if studio and request.method not in {"GET", "HEAD"}:
            origin = request.headers.get("origin")
            if not gate.origin_ok(origin) or origin != f"http://{request.headers.get('host')}":
                return JSONResponse({"detail": "Invalid Origin"}, status_code=403)
        exchange = request.url.path == "/api/v1/studio/session" and request.method == "POST"
        if studio and not exchange:
            session = gate.session(request.cookies.get(COOKIE))
            if session is None:
                return JSONResponse({"detail": "Studio session unavailable"}, status_code=404)
            if request.method not in {"GET", "HEAD"} and not gate.csrf_ok(
                session, request.headers.get(CSRF_HEADER)
            ):
                return JSONResponse({"detail": "Invalid CSRF token"}, status_code=403)
        response: Response = await call_next(request)
        if studio:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.api_route("/api/v1/health", methods=["GET", "HEAD"])
    def health() -> dict[str, Any]:
        # The public app reports "historical_evidence". The frontend reads this field to decide
        # whether Studio exists, so the public deployment never probes an execution route.
        return {"schema_version": 1, "status": "ready", "mode": "local_operator"}

    @app.post("/api/v1/studio/session")
    def exchange(payload: choices.SessionRequest, response: Response) -> dict[str, Any]:
        session = gate.redeem(payload.token)
        if session is None:
            raise HTTPException(403, "Launch token invalid, expired or already used")
        response.set_cookie(
            COOKIE,
            session.sid,
            max_age=gate.session_ttl,
            httponly=True,
            samesite="strict",
            path=COOKIE_PATH,
        )
        return {"schema_version": 1, "csrf": session.csrf, "expires_in_seconds": gate.session_ttl}

    @app.get("/api/v1/studio/session")
    def session(request: Request) -> dict[str, Any]:
        current = gate.session(request.cookies.get(COOKIE))
        assert current is not None
        return {
            "schema_version": 1,
            "csrf": current.csrf,
            "expires_in_seconds": max(0, int(current.expires - gate._clock())),
        }

    @app.get("/api/v1/studio/catalog")
    def catalog() -> dict[str, Any]:
        return choices.catalog(paths.root, credential_presence(paths.settings))

    def job_response(job: Any) -> dict[str, Any]:
        return {"schema_version": 1, **job.public()}

    async def start(kind: str, argv: list[str], label: str, meta: dict[str, Any]) -> dict[str, Any]:
        try:
            job = await supervisor.start(kind, argv, label=label, meta=meta)
        except Busy as error:
            raise HTTPException(
                409, {"message": "Another job is running", "job_id": error.job_id}
            ) from None
        return job_response(job)

    @app.post("/api/v1/studio/preflight", status_code=202)
    async def preflight(payload: choices.PreflightRequest) -> dict[str, Any]:
        try:
            argv = choices.preflight_argv(paths.root, paths.artifacts, payload)
        except choices.Refusal as error:
            raise HTTPException(422, str(error)) from None
        return await start(
            "preflight", argv, "Free live preflight", {"task": payload.task, "mode": "preflight"}
        )

    @app.get("/api/v1/studio/authorizations/{authorization_id}")
    def authorization(authorization_id: str) -> dict[str, Any]:
        try:
            return manifests.describe(paths.artifacts, authorization_id)
        except manifests.ManifestError as error:
            raise HTTPException(error.status, str(error)) from None

    @app.post("/api/v1/studio/authorizations/{authorization_id}/approve")
    def approve(authorization_id: str, payload: choices.ApproveRequest) -> dict[str, Any]:
        try:
            return manifests.approve(
                paths.artifacts, authorization_id, payload.sha256, payload.confirm
            )
        except manifests.ManifestError as error:
            raise HTTPException(error.status, str(error)) from None

    @app.post("/api/v1/studio/runs", status_code=202)
    async def run(payload: choices.StartRequest) -> dict[str, Any]:
        if payload.scripted_fixture == bool(payload.authorization_id):
            raise HTTPException(422, "Choose either the scripted fixture or one authorization")
        if payload.scripted_fixture:
            argv = choices.fixture_argv(paths.root, paths.artifacts)
            return await start(
                "run",
                argv,
                "SCRIPTED fixture",
                {"mode": "scripted", "task": "algorithmic-fixture-v2"},
            )
        assert payload.authorization_id is not None
        try:
            manifest, auth = manifests.require_approved(paths.artifacts, payload.authorization_id)
            argv = choices.execute_argv(paths.root, paths.artifacts, auth.task, manifest)
        except manifests.ManifestError as error:
            raise HTTPException(error.status, str(error)) from None
        except choices.Refusal as error:
            raise HTTPException(422, str(error)) from None
        return await start(
            "run",
            argv,
            "Live autonomous run",
            {"mode": "live", "task": auth.task, "authorization_id": payload.authorization_id},
        )

    @app.post("/api/v1/studio/doctor", status_code=202)
    async def doctor() -> dict[str, Any]:
        return await start(
            "doctor",
            choices.doctor_argv(paths.root, paths.artifacts),
            "Prerequisite check",
            {"mode": "check"},
        )

    @app.get("/api/v1/studio/jobs")
    def jobs() -> dict[str, Any]:
        return {"schema_version": 1, "items": [job_response(j) for j in supervisor.jobs()]}

    def find_job(job_id: str) -> Any:
        job = supervisor.get(job_id)
        if job is None:
            raise HTTPException(404, "Unknown job")
        return job

    @app.get("/api/v1/studio/jobs/{job_id}")
    def job(job_id: str) -> dict[str, Any]:
        return job_response(find_job(job_id))

    @app.get("/api/v1/studio/jobs/{job_id}/events")
    async def events(job_id: str, request: Request) -> StreamingResponse:
        target = find_job(job_id)
        raw = request.headers.get("last-event-id", "0")
        if not raw.isdecimal() or len(raw) > 8:
            raise HTTPException(422, "Invalid Last-Event-ID")
        after = int(raw)

        async def stream() -> AsyncIterator[str]:
            async for item in supervisor.events(target, after=after):
                if item is None:
                    yield ": keepalive\n\n"
                else:
                    seq, line = item
                    yield f"id: {seq}\ndata: {json.dumps(line)}\n\n"

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/v1/studio/jobs/{job_id}/cancel")
    async def cancel(job_id: str) -> dict[str, Any]:
        try:
            target = await supervisor.cancel(job_id)
        except KeyError:
            raise HTTPException(404, "Unknown job") from None
        except RuntimeError:
            raise HTTPException(409, "Job is already finished or cancelling") from None
        return job_response(target)

    @app.get("/api/v1/studio/local-runs")
    def runs() -> dict[str, Any]:
        rows = local_runs(paths.artifacts)
        return {
            "schema_version": 1,
            "items": [{k: v for k, v in row.items() if k != "report"} for row in rows],
        }

    # Keep the release API unchanged and mounted last. Its own routes remain read-only.
    app.mount("/", public_app(paths.bundle))
    return app
