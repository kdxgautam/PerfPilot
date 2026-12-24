"""Environment preparation and parent plans for one-click optimization (M23)."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from perfpilot.studio import catalog, local, parent, repositories, workload_validate

BUILTIN = ("tabulate", "sqlparse")
MIN_DEADLINE, MAX_DEADLINE = 10, 480


def _builtin_target(root: Path, artifacts: Path, rid: str) -> Any:
    return repositories.load_target(root, artifacts, rid)


def choices(root: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for rid, path in local.candidates(root).items():
        record = local.identity(root, rid) or {}
        items.append({"id": rid, "source": "local", "name": path.name,
                      "configured": bool(record), "image_id": record.get("image_id")})  # fmt: skip
    for rid in BUILTIN:
        if rid in repositories.custom_configs(root):
            items.append({"id": rid, "source": "builtin", "name": repositories.entry(rid).title,
                          "configured": True})  # fmt: skip
    return items


def _derived(target: Any) -> dict[str, bool] | None:
    from perfpilot.studio.orchestrate import _derived_states

    try:
        return {p: bool(s.get("prepared_present")) for p, s in _derived_states(target).items()}
    except Exception:
        return None


def _reuse(root: Path, rid: str, plan: dict[str, Any] | None, inspect: Any) -> dict[str, Any]:
    """Whether the existing image may be reused: provenance must match the current plan and the
    image must exist by its immutable ID. Tags and labels are not trusted."""
    provenance = local.read_provenance(root, rid)
    identity = local.identity(root, rid) or {}
    if not identity.get("image_id"):
        return {"reusable": False, "reason": "no image built for this configuration"}
    if not provenance:
        return {"reusable": False, "reason": "existing image has no build provenance record; it "
                "will be rebuilt from the reviewed Dockerfile"}  # fmt: skip
    if plan is None:
        return {"reusable": False, "reason": "save the configuration first"}
    keys = ("dockerfile_sha256", "context_sha256", "revision", "tag")
    changed = [k for k in keys if provenance.get(k) != plan.get(k)]
    if changed:
        return {
            "reusable": False,
            "reason": "inputs changed since the build: " + ", ".join(changed),
        }
    image_id = provenance.get("image_id")
    if image_id != identity.get("image_id"):
        return {"reusable": False, "reason": "provenance and pinned image disagree"}
    found = inspect(image_id)
    if not found or found.get("id") != image_id:
        return {"reusable": False, "reason": "image is no longer present locally"}
    return {"reusable": True, "image_id": image_id, "reason": "provenance matches"}


def status(root: Path, artifacts: Path, rid: str) -> dict[str, Any]:
    inspect = repositories.inspect_image
    if rid in BUILTIN:
        target = _builtin_target(root, artifacts, rid)
        found = inspect(target.image_id)
        views = {f["role"]: f for f in repositories.preparation_files(root, artifacts, rid)}
        return {
            "id": rid, "source": "builtin", "editable": False,
            "repository": target.spec.repository, "revision": target.spec.revision,
            "files": {"dockerfile": views["environment"]["content"],
                      "workload": views["workload"]["content"],
                      "config": views["config"]["content"]},
            "artifacts": {
                "config": "operator configuration in examples/custom (read-only)",
                "image": {"present": bool(found and found.get("id") == target.image_id),
                          "image_id": target.image_id, "reason": "pinned by immutable ID"},
                "derived": _derived(target),
                "index": "checked automatically at the start of the run (free)",
            },
        }  # fmt: skip
    repo = local.source_for(root, rid)
    git = local.git_state(repo)
    saved = local.saved_files(root, rid)
    files: dict[str, str | None] = dict(saved)
    origin = "saved"
    if not all(saved.values()):
        files = {k: v for k, v in local.analyze(root, rid)["proposal"].items()
                 if k in ("dockerfile", "workload", "config")}  # fmt: skip
        origin = "proposed"
    plan = None
    if origin == "saved" and git.get("clean"):
        try:
            plan = local.build_plan(root, rid, inspect)
        except local.OnboardingError:
            plan = None
    derived = None
    state = local.status(root, rid, repo)
    if state["registered"]:
        derived = _derived(repositories.load_target(root, artifacts, rid))
    return {
        "id": rid, "source": "local", "editable": True, "name": repo.name,
        "repository": git.get("remote") or repo.name, "revision": git.get("revision"),
        "git": git, "files": files, "files_origin": origin,
        "artifacts": {
            "config": "saved" if origin == "saved" else "not saved (proposal shown)",
            "image": _reuse(root, rid, plan, inspect),
            "registered": state["registered"],
            "derived": derived,
            "workload_validation": workload_validate.validation_status(root, rid),
            "index": "checked automatically at the start of the run (free)",
        },
    }  # fmt: skip


def _scopes(target: Any) -> dict[str, Any]:
    env = target.spec.environment
    return {"writable": list(env.writable_paths), "protected": list(env.protected_paths),
            "retrieval_roots": list(target.retrieval.source_roots),
            "tests": [" ".join(s) for s in target.spec.test_commands]}  # fmt: skip


def create(root: Path, artifacts: Path, rid: str, request: Any) -> dict[str, Any]:
    from perfpilot.adapters.custom import load_custom
    from perfpilot.evaluation.authorization import MAX_SEARCHES, retrieval_reservation

    if request.provider not in catalog.PROVIDERS:
        raise parent.ParentError("Unknown provider", 422)
    if request.policy not in catalog.POLICIES:
        raise parent.ParentError("Unknown investigation policy", 422)
    budget = {"indexing_usd": request.indexing_usd, "inference_usd": request.inference_usd,
              "combined_usd": request.combined_usd}  # fmt: skip
    for key, value in budget.items():
        if not 0 < value <= parent.HARD_CAPS[key]:
            raise parent.ParentError(
                f"{key} must be above 0 and at most {parent.HARD_CAPS[key]}", 422
            )
    _, retrieval_usd = retrieval_reservation(MAX_SEARCHES)
    if min(budget["inference_usd"], budget["combined_usd"]) < retrieval_usd + 0.01:
        raise parent.ParentError(
            f"The inference and combined ceilings must exceed the ${retrieval_usd:.4f} retrieval "
            "reservation plus at least $0.01 of LLM budget", 422)  # fmt: skip
    if not MIN_DEADLINE <= request.deadline_minutes <= MAX_DEADLINE:
        raise parent.ParentError(f"Deadline must be {MIN_DEADLINE}-{MAX_DEADLINE} minutes", 422)
    model: dict[str, Any] = {"provider": request.provider}
    if request.provider == "superlinked":
        path = catalog.contract_files(root).get(request.contract_id or "")
        if path is None:
            raise parent.ParentError("Choose one of the listed Superlinked model contracts", 422)
        from perfpilot.agents.model_contract import load_contract

        contract = load_contract(path)
        model.update(
            contract_id=request.contract_id,
            model=contract.model,
            reasoning=contract.reasoning_label,
            contract_path=str(path.relative_to(root)),
            contract_sha256=local.sha(path.read_text()),
        )
    elif request.contract_id:
        raise parent.ParentError("A model contract applies only to the Superlinked provider", 422)

    plan: dict[str, Any] = {
        "schema_version": 1, "kind": parent.KIND, "parent_id": secrets.token_hex(16),
        "created_at": datetime.now(UTC).isoformat(),
        "deadline_at": parent.deadline_after(request.deadline_minutes),
        "deadline_minutes": request.deadline_minutes,
        "repository_id": rid, "model": model, "policy": request.policy, "budget": budget,
        "derived": {"purposes": ["verify", "profile", "snapshot"]},
        "build_network": "Docker default build network (RUN steps may download packages)",
    }  # fmt: skip
    if rid in BUILTIN:
        target = _builtin_target(root, artifacts, rid)
        plan.update(source="builtin", config=str(target.config_path.relative_to(root)),
                    task=target.id, repository=target.spec.repository,
                    revision=target.spec.revision, build=None,
                    image={"reference": target.image_reference, "pinned_id": target.image_id},
                    files={"config_sha256": target.config_sha256,
                           "workload_sha256": target.workload_sha256},
                    scopes=_scopes(target))  # fmt: skip
    else:
        files = {"dockerfile": request.dockerfile or "", "workload": request.workload or "",
                 "config": request.config or ""}  # fmt: skip
        if local.TEMPLATE_MARKER in files["workload"]:
            raise parent.ParentError(
                "Write a real workload() first; the template is still in place", 422
            )
        try:
            local.save(root, rid, files)
        except local.OnboardingError as error:
            raise parent.ParentError(str(error), error.status) from None
        vstatus = workload_validate.validation_status(root, rid)
        if vstatus["state"] in ("failed", "stale"):
            raise parent.ParentError(
                "Workload validation is failed or stale; revalidate or edit workload.py "
                "before starting",
                422,
            )
        saved = local.saved_files(root, rid)
        record = local.identity(root, rid) or {}
        build = local.build_plan(root, rid, repositories.inspect_image)
        reuse = _reuse(root, rid, build, repositories.inspect_image)
        target = load_custom(local.config_dir(root, rid) / "perfpilot.toml",
                             artifact_root=artifacts)  # fmt: skip
        plan_files = {
            "dockerfile_sha256": local.sha(saved["dockerfile"]),
            "workload_sha256": local.sha(saved["workload"]),
            "config_sha256": local.sha(saved["config"]),
        }
        if vstatus["state"] == "valid":
            plan_files["workload_validation_sha256"] = vstatus["validation_sha256"]
        plan.update(source="local", config=f"{local.CONFIGS}/{rid}/perfpilot.toml",
                    task=rid, repository=record.get("remote") or record.get("name"),
                    revision=record["revision"],
                    files=plan_files,
                    build={k: build[k] for k in ("plan_sha256", "revision", "dockerfile_sha256",
                           "context_sha256", "context_files", "context_bytes", "tag",
                           "base_images", "network", "limits", "isolation")}
                    | {"reuse_image_id": reuse.get("image_id"), "reuse": reuse},
                    image={"reference": build["tag"], "pinned_id": reuse.get("image_id")},
                    scopes=_scopes(target))  # fmt: skip
    stored = parent.write_plan(artifacts, plan)
    return {**stored, "confirmation_phrase": parent.confirmation(stored["parent_id"])}


def view(artifacts: Path, parent_id: str) -> dict[str, Any]:
    import json

    plan = parent.read_plan(artifacts, parent_id)
    folder = parent.parent_dir(artifacts, parent_id)
    states = []
    if (folder / "state.jsonl").is_file():
        states = [json.loads(line) for line in (folder / "state.jsonl").read_text().splitlines()
                  if line.strip()][-200:]  # fmt: skip
    try:
        ledger = parent.Ledger(artifacts).summary(parent_id)
    except parent.ParentError:
        ledger = None
    return {"plan": plan, "approved": (folder / "approved.json").exists(), "ledger": ledger,
            "states": states, "confirmation_phrase": parent.confirmation(parent_id)}  # fmt: skip
