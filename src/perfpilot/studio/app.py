"""Local, authenticated Studio around the unchanged historical evidence app."""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from perfpilot.api import create_app as public_app
from perfpilot.cli.settings import Paths, credential_presence
from perfpilot.cli.utility import local_runs
from perfpilot.studio import catalog as choices
from perfpilot.studio import manifests, parent, repositories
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
        # Close parents whose orchestrator died; unused child authorizations are invalidated.
        with contextlib.suppress(Exception):
            parent.recover(paths.artifacts)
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
        return choices.catalog(paths.root, credential_presence(paths.settings), paths.artifacts)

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

    # ---------- M21 guided workflow: repositories ----------

    def known(repo_id: str) -> repositories.Entry:
        try:
            return repositories.entry(repo_id, paths.root)
        except repositories.UnknownRepository:
            raise HTTPException(404, "Unknown repository") from None

    @app.get("/api/v1/studio/repositories")
    def repository_list() -> dict[str, Any]:
        return {
            "schema_version": 1,
            "items": repositories.summaries(paths.root, paths.artifacts),
        }

    @app.get("/api/v1/studio/repositories/{repo_id}/files")
    def repository_files(repo_id: str) -> dict[str, Any]:
        known(repo_id)
        try:
            files = repositories.preparation_files(paths.root, paths.artifacts, repo_id)
        except (OSError, ValueError) as error:
            raise HTTPException(422, f"Preparation files unavailable: {str(error)[:200]}") from None
        return {"schema_version": 1, "id": repo_id, "files": files}

    @app.get("/api/v1/studio/repositories/{repo_id}/readiness")
    def repository_readiness(repo_id: str) -> dict[str, Any]:
        known(repo_id)
        return repositories.readiness(paths.root, paths.artifacts, repo_id)

    def custom_only(repo_id: str, what: str) -> None:
        if known(repo_id).kind != "custom":
            raise HTTPException(422, f"{what} applies to custom repository configurations only")

    @app.post("/api/v1/studio/repositories/{repo_id}/check", status_code=202)
    async def repository_check(repo_id: str) -> dict[str, Any]:
        custom_only(repo_id, "perfpilot repo check")
        argv = choices.repo_check_argv(paths.root, paths.artifacts, repo_id)
        return await start(
            "repo_check",
            argv,
            f"Repository check: {repo_id}",
            {"mode": "check", "repository": repo_id},
        )

    @app.post("/api/v1/studio/repositories/{repo_id}/index-check", status_code=202)
    async def repository_index(repo_id: str) -> dict[str, Any]:
        custom_only(repo_id, "perfpilot repo index")
        argv = choices.index_check_argv(paths.root, paths.artifacts, repo_id)
        return await start(
            "index_check",
            argv,
            f"Index readiness (free): {repo_id}",
            {"mode": "check", "repository": repo_id},
        )

    @app.post("/api/v1/studio/repositories/{repo_id}/profile", status_code=202)
    async def repository_profile(repo_id: str) -> dict[str, Any]:
        item = known(repo_id)
        try:
            if item.kind == "custom":
                argv = choices.custom_profile_argv(paths.root, paths.artifacts, repo_id)
            elif item.kind == "registered" and item.task:
                argv = choices.task_profile_argv(paths.root, paths.artifacts, item.task)
            else:
                raise choices.Refusal("Profiling is not offered for this repository")
        except choices.Refusal as error:
            raise HTTPException(422, str(error)) from None
        return await start(
            "profile",
            argv,
            f"Baseline profile: {repo_id}",
            {"mode": "profile", "repository": repo_id, "task": item.task},
        )

    @app.post("/api/v1/studio/repositories/draft")
    def repository_draft(payload: choices.DraftRequest) -> dict[str, Any]:
        return {
            "schema_version": 1,
            **repositories.validate_draft(paths.root, payload.config, payload.workload),
        }

    # ---------- M23 one-click optimization ----------

    from perfpilot.studio.routes_local import register_local_and_oneclick_routes

    register_local_and_oneclick_routes(
        app, paths=paths, supervisor=supervisor, start=start, known=known
    )

    def local_target(repo_id: str) -> Any:
        known(repo_id)  # registered local repositories only
        return repositories.load_target(paths.root, paths.artifacts, repo_id)

    def index_scope(repo_id: str) -> tuple[Path, Any]:
        from perfpilot.evaluation.authorization import IndexAuthorization

        if known(repo_id).kind != "custom":
            raise HTTPException(422, "Index authorization applies to custom repositories")
        return repositories.authorization_root(
            paths.root, paths.artifacts, repo_id
        ), IndexAuthorization

    @app.get("/api/v1/studio/repositories/{repo_id}/index-authorizations/{authorization_id}")
    def index_authorization(repo_id: str, authorization_id: str) -> dict[str, Any]:
        root, schema = index_scope(repo_id)
        try:
            path, raw, auth = manifests._read(root, authorization_id, schema)
        except manifests.ManifestError as error:
            raise HTTPException(error.status, str(error)) from None
        target = local_target(repo_id)
        current = (target.config_sha256, target.spec_sha256)
        changed = (auth.config_sha256, auth.spec_sha256) != current
        stale = ["configuration changed since preflight"] if changed else []
        return {
            "schema_version": 1,
            "authorization_id": auth.authorization_id,
            "repository_id": repo_id,
            "status": auth.authorization_status,
            "consumed": auth.consumption_path(root).exists(),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "confirmation_phrase": f"approve {auth.authorization_id[:8]}",
            "task": auth.task,
            "revision": auth.revision,
            "source_scope": {
                "roots": list(target.retrieval.source_roots),
                "files": auth.snapshot_files,
                "bytes": auth.source_bytes,
            },  # fmt: skip
            "chunks": auth.chunks,
            "missing_embeddings": auth.missing_embeddings,
            "cached_embeddings": auth.chunks - auth.missing_embeddings,
            "embedding_model": auth.embedding_model,
            "max_new_usd": auth.max_new_usd,
            "max_new_tokens": auth.max_new_tokens,
            "max_new_requests": auth.max_new_requests,
            "stale": stale,
        }

    @app.post(
        "/api/v1/studio/repositories/{repo_id}/index-authorizations/{authorization_id}/approve"
    )
    def index_approve(
        repo_id: str, authorization_id: str, payload: choices.ApproveRequest
    ) -> dict[str, Any]:
        not_parent_owned(authorization_id)
        root, schema = index_scope(repo_id)
        try:
            return manifests.approve(
                root, authorization_id, payload.sha256, payload.confirm, schema,
                paths.artifacts.parent / "studio",
            )  # fmt: skip
        except manifests.ManifestError as error:
            raise HTTPException(error.status, str(error)) from None

    @app.post("/api/v1/studio/repositories/{repo_id}/index-run", status_code=202)
    async def index_run(repo_id: str, payload: choices.StartRequest) -> dict[str, Any]:
        root, schema = index_scope(repo_id)
        if payload.authorization_id is None:
            raise HTTPException(422, "An approved index authorization is required")
        try:
            path, auth = manifests.require_approved(root, payload.authorization_id, schema)
        except manifests.ManifestError as error:
            raise HTTPException(error.status, str(error)) from None
        argv = choices._common(
            ["repo", "index", "--config", str(choices._config(paths.root, repo_id)),
             "--approval", str(path)],
            paths.root, paths.artifacts,
        )  # fmt: skip
        return await start(
            "index_run", argv, f"Paid SIE indexing: {repo_id}",
            {"mode": "index", "repository": repo_id, "authorization_id": auth.authorization_id},
        )  # fmt: skip

    # ---------- preflight, review and approval ----------

    def scope(repo_id: str | None) -> tuple[str, Any, Any]:
        """Authorization directory and schema for one catalogue id (default SymPy 26063)."""
        rid = repo_id or "sympy-26063"
        item = known(rid)
        if not repositories.capabilities(item)["live"]:
            raise HTTPException(422, "This repository has no live authorization flow")
        root = repositories.authorization_root(paths.root, paths.artifacts, rid)
        return rid, root, repositories.authorization_schema(rid, paths.root)

    def stale(rid: str, auth: Any) -> list[str]:
        """Identity differences between a custom manifest and the current configuration."""
        if known(rid).kind != "custom":
            return []
        target = repositories.load_target(paths.root, paths.artifacts, rid)
        checks = {
            "task": (auth.task, target.id),
            "config sha256": (auth.config_sha256, target.config_sha256),
            "spec sha256": (auth.spec_sha256, target.spec_sha256),
            "workload sha256": (auth.workload_sha256, target.workload_sha256),
            "image id": (auth.original_image_id, target.image_id),
            "image reference": (auth.image_reference, target.image_reference),
        }
        return [f"{name} changed since preflight" for name, (a, b) in checks.items() if a != b]

    @app.post("/api/v1/studio/preflight", status_code=202)
    async def preflight(payload: choices.PreflightRequest) -> dict[str, Any]:
        try:
            argv = choices.preflight_argv(paths.root, paths.artifacts, payload)
        except choices.Refusal as error:
            raise HTTPException(422, str(error)) from None
        repository = payload.config_id or ("sympy-26063" if payload.task else None)
        return await start(
            "preflight",
            argv,
            "Free live preflight",
            {"task": payload.task, "repository": repository, "mode": "preflight"},
        )

    @app.get("/api/v1/studio/authorizations/{authorization_id}")
    def authorization(authorization_id: str, repository: str | None = None) -> dict[str, Any]:
        rid, root, schema = scope(repository)
        try:
            view = manifests.describe(root, authorization_id, schema)
            _, _, auth = manifests._read(root, authorization_id, schema)
        except manifests.ManifestError as error:
            raise HTTPException(error.status, str(error)) from None
        return {**view, "repository_id": rid, "stale": stale(rid, auth)}

    def not_parent_owned(authorization_id: str) -> None:
        owner = parent.Ledger(paths.artifacts).owner(authorization_id)
        if owner is not None:
            raise HTTPException(409, f"This authorization belongs to one-click parent {owner[:8]}; "
                                "it can only be approved by that parent's checks")  # fmt: skip

    @app.post("/api/v1/studio/authorizations/{authorization_id}/approve")
    def approve(authorization_id: str, payload: choices.ApproveRequest) -> dict[str, Any]:
        not_parent_owned(authorization_id)
        rid, root, schema = scope(payload.repository)
        try:
            _, _, auth = manifests._read(root, authorization_id, schema)
            problems = stale(rid, auth)
            if problems:
                raise HTTPException(409, "Stale authorization: " + "; ".join(problems))
            return manifests.approve(
                root,
                authorization_id,
                payload.sha256,
                payload.confirm,
                schema,
                paths.artifacts.parent / "studio",
            )
        except manifests.ManifestError as error:
            raise HTTPException(error.status, str(error)) from None

    @app.post("/api/v1/studio/runs", status_code=202)
    async def run(payload: choices.StartRequest) -> dict[str, Any]:
        chosen = sum(
            [payload.scripted_fixture, payload.authorization_id is not None,
             payload.config_id is not None]
        )  # fmt: skip
        if chosen != 1:
            raise HTTPException(
                422, "Choose exactly one: scripted fixture, authorization, or custom profile"
            )
        if payload.scripted_fixture:
            argv = choices.fixture_argv(paths.root, paths.artifacts)
            return await start(
                "run",
                argv,
                "SCRIPTED fixture",
                {
                    "mode": "scripted",
                    "task": "algorithmic-fixture-v2",
                    "repository": "scripted-fixture",
                },
            )
        if payload.config_id is not None:  # M20.1 compatibility: custom baseline profile
            try:
                argv = choices.custom_profile_argv(paths.root, paths.artifacts, payload.config_id)
            except choices.Refusal as error:
                raise HTTPException(422, str(error)) from None
            return await start(
                "profile",
                argv,
                f"Baseline profile: {payload.config_id}",
                {"mode": "profile", "repository": payload.config_id},
            )
        assert payload.authorization_id is not None
        rid, root, schema = scope(payload.repository)
        item = known(rid)
        try:
            manifest, auth = manifests.require_approved(root, payload.authorization_id, schema)
            problems = stale(rid, auth)
            if problems:
                raise HTTPException(409, "Stale authorization: " + "; ".join(problems))
            if item.kind == "custom":
                argv = choices.execute_argv(paths.root, paths.artifacts, rid, manifest, True)
            else:
                if auth.task != item.task:
                    raise HTTPException(409, "Authorization is for a different task")
                argv = choices.execute_argv(paths.root, paths.artifacts, auth.task, manifest, False)
        except manifests.ManifestError as error:
            raise HTTPException(error.status, str(error)) from None
        except choices.Refusal as error:
            raise HTTPException(422, str(error)) from None
        return await start(
            "run",
            argv,
            f"Live autonomous run: {auth.task}",
            {
                "mode": "live",
                "task": auth.task,
                "repository": rid,
                "authorization_id": payload.authorization_id,
            },  # fmt: skip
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
