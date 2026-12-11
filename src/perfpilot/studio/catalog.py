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
    SUPERLINKED_COMBINED_CEILING,
    retrieval_reservation,
)

SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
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
    task: str = Field(max_length=64)
    provider: str = Field(max_length=32)
    contract_id: str | None = Field(default=None, max_length=64)
    policy: str = Field(default="m18", max_length=8)
    llm_run_usd: float | None = Field(default=None, gt=0, le=LLM_RUN_CEILING)


class StartRequest(_Strict):
    authorization_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    scripted_fixture: bool = False


class SessionRequest(_Strict):
    token: str = Field(min_length=20, max_length=128)


class ApproveRequest(_Strict):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: str = Field(max_length=64)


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


def catalog(root: Path, credentials: dict[str, bool]) -> dict[str, Any]:
    from perfpilot.agents.model_contract import load_contract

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
    _, retrieval_usd = retrieval_reservation()
    return {
        "schema_version": 1,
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
        "providers": [{"id": k, "label": v} for k, v in PROVIDERS.items()],
        "contracts": contracts,
        "policies": [{"id": k, "label": v} for k, v in POLICIES.items()],
        "budgets": {
            "llm_run_usd": {"default": DEFAULT_LLM_RUN_USD, "max": LLM_RUN_CEILING},
            "superlinked_combined_usd": SUPERLINKED_COMBINED_CEILING,
            "max_retrieval_reservation_usd": retrieval_usd,
        },
        "credentials_present": credentials,
        "notes": [
            "A preflight is free: it checks images, SIE metadata and the cache, then writes a "
            "pending authorization. Nothing is spent until you approve and start it.",
            "Each approved authorization can be used once.",
        ],
    }


def preflight_argv(root: Path, artifacts: Path, request: PreflightRequest) -> list[str]:
    if request.task not in LIVE_TASKS:
        raise Refusal("Live execution is allowed only for an approved benchmark task")
    if request.provider not in PROVIDERS:
        raise Refusal("Unknown provider")
    if request.policy not in POLICIES:
        raise Refusal("Unknown investigation policy")
    argv = [
        "optimize", "--task", request.task, "--live", "--provider", request.provider,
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


def execute_argv(root: Path, artifacts: Path, task: str, manifest: Path) -> list[str]:
    if task not in LIVE_TASKS:
        raise Refusal("Live execution is allowed only for an approved benchmark task")
    return _common(
        ["optimize", "--task", task, "--live", "--approval", str(manifest)], root, artifacts
    )


def fixture_argv(root: Path, artifacts: Path) -> list[str]:
    return _common(["optimize", "--task", FIXTURE_TASK], root, artifacts)


def doctor_argv(root: Path, artifacts: Path) -> list[str]:
    return _common(["doctor"], root, artifacts)


def _common(argv: Sequence[str], root: Path, artifacts: Path) -> list[str]:
    return [*cli_prefix(), *argv, "--json", "--root", str(root), "--artifacts", str(artifacts)]
