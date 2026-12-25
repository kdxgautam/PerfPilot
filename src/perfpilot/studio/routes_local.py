"""Local onboarding, one-click orchestration, and report routes for Studio."""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Response

from perfpilot.studio import catalog as choices
from perfpilot.studio import local, oneclick, parent, reports, repositories
from perfpilot.studio.supervisor import RunSupervisor


def register_local_and_oneclick_routes(
    app: FastAPI,
    *,
    paths: Any,
    supervisor: RunSupervisor,
    start: Callable[[str, list[str], str, dict[str, Any]], Awaitable[dict[str, Any]]],
    known: Callable[[str], repositories.Entry],
) -> None:
    """Register M22/M22.1/M23/M24 Studio routes while preserving all existing paths and checks."""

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
        return {
            "schema_version": 1,
            "items": oneclick.choices(paths.root),
            "defaults": parent.DEFAULTS,
            "hard_caps": parent.HARD_CAPS,
        }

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
            *choices.cli_prefix()[:1],
            "-m",
            "perfpilot.studio.orchestrate",
            "--root",
            str(paths.root),
            "--artifacts",
            str(paths.artifacts),
            "--parent",
            parent_id,
        ]
        try:
            return await start(
                "oneclick",
                argv,
                f"Optimization: {plan['repository_id']}",
                {"mode": "oneclick", "repository": plan["repository_id"], "parent": parent_id},
            )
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
        hint = (payload.focus_hint or "").strip() or None
        repairs = [p.strip() for p in (payload.repair_problems or []) if p.strip()]
        if not payload.prefer_ai and hint is None and not repairs:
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
                focus_hint=hint,
                repair_problems=repairs or None,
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
        calibrated_src: str | None = None
        if (
            record.calibration
            and record.calibration.applied
            and record.smoke
            and record.smoke.median_seconds is not None
        ):
            wl = local.saved_files(paths.root, repo_id).get("workload") or ""
            calibrated_src, _ = workload_validate.calibrate_repetitions(
                wl, record.smoke.median_seconds
            )
        return {
            "schema_version": 1,
            "validation": record.model_dump(mode="json"),
            "calibrated_workload": calibrated_src,
        }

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
            *choices.cli_prefix()[:1],
            "-m",
            "perfpilot.studio.build",
            "--root",
            str(paths.root),
            "--id",
            repo_id,
            "--plan-sha256",
            plan["plan_sha256"],
        ]
        return await start(
            "image_build",
            argv,
            f"Prepare Docker image: {repo_id}",
            {"mode": "build", "repository": repo_id},
        )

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
            paths.root,
            paths.artifacts,
        )
        return await start(
            "derived_prepare",
            argv,
            f"Prepare derived images: {repo_id}",
            {"mode": "build", "repository": repo_id},
        )
