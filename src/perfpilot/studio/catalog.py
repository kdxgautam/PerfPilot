"""Server-side allowlists. The browser sends identifiers from these lists, never commands,
paths, model names or free-form arguments."""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from perfpilot.adapters.fixture import FIXTURE_TASK
from perfpilot.evaluation.authorization import (
    LIVE_TASKS,
    LLM_RUN_CEILING,
    cumulative_budget_ceiling,
    llm_exposure,
    retrieval_reservation,
    sie_budget_readonly,
)

SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
CONFIG_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
PROVIDERS = {
    "gemini": "Google Gemini (reference default)",
    "openai": "OpenAI",
    "superlinked": "Superlinked SIE Serverless (operator model contract)",
}
POLICIES = {"m18": "M18 default", "m19": "M19 caller-chain investigation (opt-in)"}
DEFAULT_LLM_RUN_USD = 2.0


class Refusal(Exception):
    """A request outside the allowlists. Maps to HTTP 422."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PreflightRequest(_Strict):
    task: str | None = Field(default=None, max_length=64)
    config_id: str | None = Field(default=None, max_length=64)
    provider: str = Field(max_length=32)
    contract_id: str | None = Field(default=None, max_length=64)
    policy: str = Field(default="m18", max_length=8)
    llm_run_usd: float | None = Field(default=None, gt=0, le=LLM_RUN_CEILING)


class StartRequest(_Strict):
    authorization_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    scripted_fixture: bool = False
    config_id: str | None = Field(default=None, max_length=64)
    # Catalogue id whose authorization directory and schema apply (M21); default SymPy 26063.
    repository: str | None = Field(default=None, max_length=64)


class SessionRequest(_Strict):
    token: str = Field(min_length=20, max_length=128)


class ApproveRequest(_Strict):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: str = Field(max_length=64)
    repository: str | None = Field(default=None, max_length=64)


class LocalFiles(_Strict):
    """Operator-reviewed preparation files for one local repository (M22)."""

    dockerfile: str = Field(min_length=1, max_length=64 * 1024)
    workload: str = Field(min_length=1, max_length=64 * 1024)
    config: str = Field(min_length=1, max_length=64 * 1024)

    def files(self) -> dict[str, str]:
        return {"dockerfile": self.dockerfile, "workload": self.workload, "config": self.config}


class OneClickPlan(_Strict):
    """Environment preparation choices for one parent plan (M23)."""

    provider: str = Field(max_length=32)
    contract_id: str | None = Field(default=None, max_length=64)
    policy: str = Field(default="m19", max_length=8)
    indexing_usd: float = Field(default=0.50, gt=0, le=5.0)
    inference_usd: float = Field(default=2.00, gt=0, le=10.0)
    combined_usd: float = Field(default=2.50, gt=0, le=12.0)
    deadline_minutes: int = Field(default=120, ge=10, le=480)
    dockerfile: str | None = Field(default=None, max_length=64 * 1024)
    workload: str | None = Field(default=None, max_length=64 * 1024)
    config: str | None = Field(default=None, max_length=64 * 1024)


class PlanApproval(_Strict):
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: str = Field(max_length=64)


class WorkloadGenerateRequest(_Strict):
    provider: str = Field(default="superlinked", max_length=32)
    contract_id: str | None = Field(default=None, max_length=64)
    max_usd: float = Field(default=0.15, gt=0, le=0.50)
    prefer_ai: bool = False
    focus_hint: str | None = Field(default=None, max_length=200)
    repair_problems: list[str] | None = Field(default=None, max_length=10)


class WorkloadGenerateApproval(_Strict):
    plan_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: str = Field(max_length=64)


class DraftRequest(_Strict):
    """Operator-supplied onboarding files. Validated in a temporary directory only."""

    config: str = Field(min_length=1, max_length=64 * 1024)
    workload: str = Field(min_length=1, max_length=64 * 1024)


def cli_prefix() -> list[str]:
    """The same interpreter and package that run Studio; never a PATH lookup or a shell."""
    return [sys.executable, "-m", "perfpilot.cli"]


def contract_files(root: Path) -> dict[str, Path]:
    """Operator model contracts under examples/models, keyed by file stem. Invalid files are
    omitted rather than offered."""
    from perfpilot.agents.model_contract import load_contract

    found: dict[str, Path] = {}
    folder = root / "examples" / "models"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        if not SLUG.fullmatch(path.stem) or path.is_symlink() or not path.is_file():
            continue
        try:
            load_contract(path)
        except (ValueError, OSError):
            continue
        found[path.stem] = path
    return found


def custom_config_files(root: Path) -> dict[str, Path]:
    """Allowlisted operator configurations, keyed by catalogue id (see repositories.REGISTRY)."""
    from perfpilot.studio.repositories import custom_configs

    return custom_configs(root)


def catalog(
    root: Path, credentials: dict[str, bool], artifacts: Path | None = None
) -> dict[str, Any]:
    from perfpilot.agents.model_contract import load_contract
    from perfpilot.studio import repositories

    contracts = []
    for stem, path in contract_files(root).items():
        c = load_contract(path)
        contracts.append(
            {
                "id": stem,
                "provider": c.provider,
                "model": c.model,
                "reasoning": c.reasoning_label,
                "price_basis": c.price_basis,
            }
        )
    artifacts = artifacts or root / "artifacts" / "cli"
    summaries = {s["id"]: s for s in repositories.summaries(root, artifacts)}
    custom_repos = []
    for config_id in custom_config_files(root):
        try:
            summary = summaries[config_id]
            ready = repositories.readiness(root, artifacts, config_id)
        except Exception:
            continue
        usable = ready["image_ready"]
        custom_repos.append(
            {
                "config_id": config_id,
                "task_id": summary.get("task"),
                "repository": summary.get("repository"),
                "description": summary.get("description"),
                "image_reference": summary.get("image_reference"),
                "image_available": ready["local_image_id"] is not None,
                "image_id_matches": ready["local_image_id"] == ready["pinned_image_id"],
                # Index coverage is checked by the free preflight, not assumed here.
                "supported_modes": ["profile", "live"] if usable else [],
            }
        )
    _, retrieval_usd = retrieval_reservation()
    base_dir = artifacts.resolve().parent
    try:
        llm_usd = float(llm_exposure(base_dir / "llm-ledger.sqlite"))
    except Exception:
        llm_usd = 0.0
    try:
        sie_usd = float(
            sie_budget_readonly(base_dir / "retrieval").get("settled_plus_reserved_usd", 0.0)
        )
    except Exception:
        sie_usd = 0.0
    combined_cap = cumulative_budget_ceiling()
    return {
        "schema_version": 1,
        "spend": {
            "llm_exposure_usd": round(llm_usd, 4),
            "sie_exposure_usd": round(sie_usd, 4),
            "combined_exposure_usd": round(llm_usd + sie_usd, 4),
            "combined_ceiling_usd": combined_cap,
        },
        "tasks": [
            *[
                {"id": t, "mode": "live", "label": "Live autonomous run (paid inference)"}
                for t in LIVE_TASKS
            ],
            {
                "id": FIXTURE_TASK,
                "mode": "scripted",
                "label": "SCRIPTED fixture: real Docker, scripted model, no paid inference",
            },
        ],
        "custom_repositories": custom_repos,
        "providers": [{"id": k, "label": v} for k, v in PROVIDERS.items()],
        "contracts": contracts,
        "policies": [{"id": k, "label": v} for k, v in POLICIES.items()],
        "budgets": {
            "llm_run_usd": {"default": DEFAULT_LLM_RUN_USD, "max": LLM_RUN_CEILING},
            "superlinked_combined_usd": combined_cap,
            "max_retrieval_reservation_usd": retrieval_usd,
        },
        "credentials_present": credentials,
        "notes": [
            "A preflight is free: it checks images, SIE metadata and the cache, then writes a "
            "pending authorization. Nothing is spent until you approve and start it.",
            "Each approved authorization can be used once.",
        ],
    }


def _config(root: Path, config_id: str) -> Path:
    path = custom_config_files(root).get(config_id)
    if path is None:
        raise Refusal(f"Unknown custom repository config: {config_id}")
    return path


def preflight_argv(root: Path, artifacts: Path, request: PreflightRequest) -> list[str]:
    if (request.task is None) == (request.config_id is None):
        raise Refusal("Pass exactly one of task or config_id")
    if request.provider not in PROVIDERS:
        raise Refusal("Unknown provider")
    if request.policy not in POLICIES:
        raise Refusal("Unknown investigation policy")
    if request.task is not None:
        if request.task not in LIVE_TASKS:
            raise Refusal("Live execution is allowed only for an approved benchmark task")
        target = ["--task", request.task]
    else:
        target = ["--config", str(_config(root, str(request.config_id)))]
    argv = [
        "optimize", *target, "--live", "--provider", request.provider,
        "--investigation-policy", request.policy,
    ]  # fmt: skip
    if request.provider == "superlinked":
        path = contract_files(root).get(request.contract_id or "")
        if path is None:
            raise Refusal("Superlinked generation needs one of the listed model contracts")
        argv += ["--model-contract", str(path)]
    elif request.contract_id is not None:
        raise Refusal("A model contract applies only to the Superlinked provider")
    if request.llm_run_usd is not None:
        argv += ["--llm-run-usd", f"{request.llm_run_usd:.4f}"]
    return _common(argv, root, artifacts)


def execute_argv(
    root: Path, artifacts: Path, task_or_config: str, manifest: Path, is_config: bool
) -> list[str]:
    if is_config:
        target = ["--config", str(_config(root, task_or_config))]
    else:
        if task_or_config not in LIVE_TASKS:
            raise Refusal("Live execution is allowed only for an approved benchmark task")
        target = ["--task", task_or_config]
    return _common(["optimize", *target, "--live", "--approval", str(manifest)], root, artifacts)


def fixture_argv(root: Path, artifacts: Path) -> list[str]:
    return _common(["optimize", "--task", FIXTURE_TASK], root, artifacts)


def custom_profile_argv(root: Path, artifacts: Path, config_id: str) -> list[str]:
    """Baseline profiling for a custom repository (diagnostic, no verdict)."""
    return _common(["profile", "--config", str(_config(root, config_id))], root, artifacts)


def task_profile_argv(root: Path, artifacts: Path, task: str) -> list[str]:
    """Baseline profiling of a live-enabled registered task. Without --approval the CLI
    refuses (exit 5) instead of preparing a missing image."""
    if task not in LIVE_TASKS:
        raise Refusal("Profiling here is limited to live-enabled registered tasks")
    return _common(["profile", "--task", task], root, artifacts)


def repo_check_argv(root: Path, artifacts: Path, config_id: str) -> list[str]:
    """`perfpilot repo check`: read-only config and image validation."""
    return _common(["repo", "check", "--config", str(_config(root, config_id))], root, artifacts)


def index_check_argv(root: Path, artifacts: Path, config_id: str) -> list[str]:
    """`perfpilot repo index` without --approval: a free preflight. It links a fully cached
    index, or writes a pending transmission request; it never transmits source."""
    return _common(["repo", "index", "--config", str(_config(root, config_id))], root, artifacts)


def doctor_argv(root: Path, artifacts: Path) -> list[str]:
    return _common(["doctor"], root, artifacts)


def _common(argv: Sequence[str], root: Path, artifacts: Path) -> list[str]:
    return [*cli_prefix(), *argv, "--json", "--root", str(root), "--artifacts", str(artifacts)]
