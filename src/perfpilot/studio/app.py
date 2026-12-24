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
from perfpilot.studio import local, manifests, oneclick, parent, reports, repositories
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

    def guarded(fn: Any, *args: Any) -> Any:
        try:
            return fn(*args)
        except parent.ParentError as error:
            raise HTTPException(
                error.status,
                {"message": str(error), "kind": error.kind, "recovery": error.recovery},
            ) from None
        except local.OnboardingError as error:
            raise HTTPException(error.status, str(error)) from None
        except repositories.UnknownRepository:
            raise HTTPException(404, "Unknown repository") from None

    def one_click_id(repo_id: str) -> str:
        if repo_id in oneclick.BUILTIN or repo_id in local.candidates(paths.root):
            return repo_id
        raise HTTPException(404, "Unknown repository")

    @app.get("/api/v1/studio/oneclick/repositories")
    def one_click_repositories() -> dict[str, Any]:
        with contextlib.suppress(Exception):
            parent.recover(paths.artifacts)
        return {"schema_version": 1, "items": oneclick.choices(paths.root),
                "defaults": parent.DEFAULTS, "hard_caps": parent.HARD_CAPS}  # fmt: skip

    @app.get("/api/v1/studio/oneclick/{repo_id}")
    def one_click_status(repo_id: str) -> dict[str, Any]:
        return guarded(oneclick.status, paths.root, paths.artifacts, one_click_id(repo_id))  # type: ignore[no-any-return]

    @app.post("/api/v1/studio/oneclick/{repo_id}/plan")
    def one_click_plan(repo_id: str, payload: choices.OneClickPlan) -> dict[str, Any]:
        if supervisor.active is not None:
            raise HTTPException(409, "Wait for the running job before preparing a new plan")
        rid = one_click_id(repo_id)
        return guarded(oneclick.create, paths.root, paths.artifacts, rid, payload)  # type: ignore[no-any-return]

    @app.get("/api/v1/studio/oneclick/parents/{parent_id}")
    def one_click_parent(parent_id: str) -> dict[str, Any]:
        return guarded(oneclick.view, paths.artifacts, parent_id)  # type: ignore[no-any-return]

    @app.post("/api/v1/studio/oneclick/parents/{parent_id}/start", status_code=202)
    async def one_click_start(parent_id: str, payload: choices.PlanApproval) -> dict[str, Any]:
        if supervisor.active is not None:
            raise HTTPException(409, "Another job is running")
        plan = guarded(parent.read_plan, paths.artifacts, parent_id)
        guarded(parent.approve, paths.artifacts, parent_id, payload.plan_sha256, payload.confirm)
        argv = [
            *choices.cli_prefix()[:1], "-m", "perfpilot.studio.orchestrate", "--root",
            str(paths.root), "--artifacts", str(paths.artifacts), "--parent", parent_id,
        ]  # fmt: skip
        try:
            return await start(
                "oneclick", argv, f"Optimization: {plan['repository_id']}",
                {"mode": "oneclick", "repository": plan["repository_id"], "parent": parent_id},
            )  # fmt: skip
        except HTTPException:
            parent.finish(paths.artifacts, parent_id, "failed")  # never leave it approved
            raise

    # ---------- M22.1 completed investigations ----------

    def reported(fn: Any, *args: Any) -> Any:
        try:
            return fn(*args)
        except reports.ReportError as error:
            raise HTTPException(error.status, str(error)) from None

    @app.get("/api/v1/studio/investigations")
    def investigations() -> dict[str, Any]:
        return {"schema_version": 1, "items": reports.runs(paths.root, paths.artifacts)}

    @app.get("/api/v1/studio/repositories/{repo_id}/runs/{run_id}/report")
    def investigation_report(repo_id: str, run_id: str) -> dict[str, Any]:
        return reported(reports.build, paths.root, paths.artifacts, repo_id, run_id)  # type: ignore[no-any-return]

    @app.get("/api/v1/studio/repositories/{repo_id}/runs/{run_id}/patches/{digest}.patch")
    def investigation_patch(repo_id: str, run_id: str, digest: str) -> Response:
        data, verified = reported(
            reports.patch_bytes, paths.root, paths.artifacts, repo_id, run_id, digest
        )
        label = "confirmed" if verified else "not-confirmed"
        name = f"{repo_id}-{run_id[:8]}-{digest[:12]}-{label}.patch"
        return Response(
            data,
            media_type="text/x-diff; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "X-PerfPilot-Patch-Digest": digest,
                "X-PerfPilot-Independently-Confirmed": "true" if verified else "false",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/api/v1/studio/repositories/{repo_id}/runs/{run_id}/report.md")
    def investigation_markdown(repo_id: str, run_id: str) -> Response:
        text = reported(reports.markdown, paths.root, paths.artifacts, repo_id, run_id)
        return Response(
            text,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{repo_id}-{run_id[:8]}-report.md"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    # ---------- M22 local repository onboarding ----------

    def onboarding(fn: Any, *args: Any) -> Any:
        try:
            return fn(*args)
        except local.OnboardingError as error:
            raise HTTPException(error.status, str(error)) from None

    @app.get("/api/v1/studio/local")
    def local_list() -> dict[str, Any]:
        return local.discover(paths.root)

    @app.get("/api/v1/studio/local/{repo_id}/analysis")
    def local_analysis(repo_id: str) -> dict[str, Any]:
        return onboarding(local.analyze, paths.root, repo_id)  # type: ignore[no-any-return]

    @app.get("/api/v1/studio/local/{repo_id}/config")
    def local_config(repo_id: str) -> dict[str, Any]:
        repo = onboarding(local.source_for, paths.root, repo_id)
        return {
            "schema_version": 1,
            "id": repo_id,
            "files": local.saved_files(paths.root, repo_id),
            "status": local.status(paths.root, repo_id, repo),
        }

    @app.post("/api/v1/studio/local/{repo_id}/validate")
    def local_validate(repo_id: str, payload: choices.LocalFiles) -> dict[str, Any]:
        repo = onboarding(local.source_for, paths.root, repo_id)
        git = local.git_state(repo)
        if not git.get("revision"):
            raise HTTPException(422, "Git state unavailable: " + "; ".join(git["problems"]))
        return local.validate_files(paths.root, repo_id, payload.files(), git["revision"])

    @app.post("/api/v1/studio/local/{repo_id}/workload/generate")
    def local_workload_generate(
        repo_id: str, payload: choices.WorkloadGenerateRequest
    ) -> dict[str, Any]:
        from perfpilot.studio import workload_discovery, workload_generate

        repo = onboarding(local.source_for, paths.root, repo_id)
        git = local.git_state(repo)
        if not git.get("revision"):
            raise HTTPException(422, "Git state unavailable: " + "; ".join(git["problems"]))
        if not payload.prefer_ai:
            discovery = onboarding(
                lambda: workload_discovery.discover_workload(
                    repo,
                    repo_id=repo_id,
                    revision=git["revision"],
                    config_dir=local.config_dir(paths.root, repo_id),
                )
            )
            draft = workload_generate.try_deterministic_adapter(
                repo,
                discovery,
                repo_id=repo_id,
                revision=git["revision"],
                config_dir=local.config_dir(paths.root, repo_id),
            )
            if draft is not None:
                return {
                    "schema_version": 1,
                    "needs_approval": False,
                    "draft": draft.model_dump(mode="json"),
                }
        plan = onboarding(
            lambda: workload_generate.plan_ai_generation(
                paths.root,
                paths.artifacts,
                repo_id,
                provider=payload.provider,
                contract_id=payload.contract_id,
                max_usd=payload.max_usd,
            )
        )
        return {
            "schema_version": 1,
            "needs_approval": True,
            "plan": plan.model_dump(mode="json"),
        }

    @app.post("/api/v1/studio/local/{repo_id}/workload/generate/approve")
    def local_workload_generate_approve(
        repo_id: str, payload: choices.WorkloadGenerateApproval
    ) -> dict[str, Any]:
        from perfpilot.studio import workload_generate

        draft = onboarding(
            lambda: workload_generate.execute_ai_generation(
                paths.root,
                paths.artifacts,
                repo_id,
                plan_id=payload.plan_id,
                plan_sha256=payload.plan_sha256,
                confirm=payload.confirm,
            )
        )
        return {
            "schema_version": 1,
            "needs_approval": False,
            "draft": draft.model_dump(mode="json"),
        }

    @app.post("/api/v1/studio/local/{repo_id}/workload/validate")
    def local_workload_validate(repo_id: str) -> dict[str, Any]:
        from perfpilot.studio import workload_validate

        record = onboarding(
            lambda: workload_validate.validate_workload(paths.root, paths.artifacts, repo_id)
        )
        return {"schema_version": 1, "validation": record.model_dump(mode="json")}

    @app.post("/api/v1/studio/local/{repo_id}/config")
    def local_save(repo_id: str, payload: choices.LocalFiles) -> dict[str, Any]:
        if supervisor.active is not None:
            raise HTTPException(409, "Wait for the running job before changing configuration")
        return onboarding(local.save, paths.root, repo_id, payload.files())  # type: ignore[no-any-return]

    @app.get("/api/v1/studio/local/{repo_id}/build-plan")
    def local_build_plan(repo_id: str) -> dict[str, Any]:
        plan = onboarding(local.build_plan, paths.root, repo_id, repositories.inspect_image)
        return {**plan, "confirmation_phrase": local.confirmation(repo_id, "build")}

    @app.post("/api/v1/studio/local/{repo_id}/build", status_code=202)
    async def local_build(repo_id: str, payload: choices.PlanApproval) -> dict[str, Any]:
        plan = onboarding(local.build_plan, paths.root, repo_id, repositories.inspect_image)
        if payload.confirm != local.confirmation(repo_id, "build"):
            raise HTTPException(422, "Typed confirmation does not match")
        if payload.plan_sha256 != plan["plan_sha256"]:
            raise HTTPException(
                409, "The build plan changed after you reviewed it; review it again"
            )
        argv = [
            *choices.cli_prefix()[:1], "-m", "perfpilot.studio.build", "--root", str(paths.root),
            "--id", repo_id, "--plan-sha256", plan["plan_sha256"],
        ]  # fmt: skip
        return await start(
            "image_build", argv, f"Prepare Docker image: {repo_id}",
            {"mode": "build", "repository": repo_id},
        )  # fmt: skip

    def local_target(repo_id: str) -> Any:
        known(repo_id)  # registered local repositories only
        return repositories.load_target(paths.root, paths.artifacts, repo_id)

    async def derived_requests(repo_id: str) -> tuple[Any, list[dict[str, Any]]]:
        from perfpilot.cli.approvals import preparation_request
        from perfpilot.cli.custom import PURPOSES, preparation_environment
        from perfpilot.cli.tasks import custom_task

        target = local_target(repo_id)
        task = custom_task(target)
        out = []
        for purpose in PURPOSES:
            state = await preparation_environment(target, purpose).preparation_status()
            if not state.get("prepared_present"):
                out.append(preparation_request(task, purpose, state, paths.artifacts))
        return target, out

    @app.get("/api/v1/studio/local/{repo_id}/derived")
    async def local_derived(repo_id: str) -> dict[str, Any]:
        _, requests = await derived_requests(repo_id)
        digest = hashlib.sha256(json.dumps(requests, sort_keys=True).encode()).hexdigest()
        return {
            "schema_version": 1,
            "requests": requests,
            "requests_sha256": digest,
            "confirmation_phrase": local.confirmation(repo_id, "prepare"),
            "note": "Builds perfpilot-prepared images FROM the pinned image with network disabled. "
            "No workload, tests or model requests run.",
        }

    @app.post("/api/v1/studio/local/{repo_id}/derived", status_code=202)
    async def local_derived_prepare(repo_id: str, payload: choices.PlanApproval) -> dict[str, Any]:
        target, requests = await derived_requests(repo_id)
        digest = hashlib.sha256(json.dumps(requests, sort_keys=True).encode()).hexdigest()
        if payload.confirm != local.confirmation(repo_id, "prepare"):
            raise HTTPException(422, "Typed confirmation does not match")
        if payload.plan_sha256 != digest:
            raise HTTPException(409, "The preparation requests changed; review them again")
        folder = Path(target.spec.environment.artifact_dir) / "preparation-approvals"
        approvals = []
        for request in requests:
            path = folder / f"{request['purpose']}-{request['prepared_key'][:16]}.json"
            local._atomic_write(path, json.dumps({**request, "status": "approved"}).encode())
            approvals += ["--approval", str(path)]
        argv = choices._common(
            ["repo", "prepare", "--config", str(target.config_path), *approvals],
            paths.root, paths.artifacts,
        )  # fmt: skip
        return await start(
            "derived_prepare", argv, f"Prepare derived images: {repo_id}",
            {"mode": "build", "repository": repo_id},
        )  # fmt: skip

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
