"""Compact model output and operator workflow contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from perfpilot.schemas.execution import Model


class Hypothesis(Model):
    id: str = Field(min_length=1, max_length=64)
    observation: str = Field(min_length=1, max_length=2000)
    mechanism: str = Field(min_length=1, max_length=2000)
    risk: str = Field(max_length=2000)
    function_ids: list[str] = Field(
        min_length=1,
        max_length=8,
        description="Runtime function references (FN-<run>-<number>) whose evidence was supplied",
    )
    chunk_ids: list[str] = Field(
        min_length=1,
        max_length=8,
        description="Source chunk references (SRC-<run>-<number>) whose source was supplied",
    )


class InvestigationResult(Model):
    bottleneck: str = Field(min_length=1, max_length=2000)
    observations: list[str] = Field(max_length=8)
    hypotheses: list[Hypothesis] = Field(max_length=3)
    uncertainty: str = Field(max_length=2000)
    termination_reason: str = Field(max_length=200)


Category = Literal["eliminate", "reduce_repetition", "algorithm", "reuse", "local", "other"]


class HypothesisReview(Model):
    """M19 inline self-review of one hypothesis. Advisory: never evidence or a verdict."""

    hypothesis_id: str = Field(min_length=1, max_length=64)
    category: Category
    root_cause_or_symptom: Literal["root_cause", "symptom", "unknown"]
    caller_purpose: str = Field(max_length=1000)
    preconditions: str = Field(max_length=1000)
    expected_impact: str = Field(max_length=500)
    regression_risks: str = Field(max_length=1000)


class InvestigationResultReviewed(InvestigationResult):
    """M19 wire schema; the host splits it into the canonical result and its reviews."""

    reviews: list[HypothesisReview] = Field(max_length=3)

    def canonical(self) -> InvestigationResult:
        return InvestigationResult.model_validate(self.model_dump(exclude={"reviews"}))


class CandidateProposal(Model):
    hypothesis_id: str
    rationale: str = Field(min_length=1, max_length=2000)
    patch: str = Field(min_length=1, max_length=256 * 1024)
    preservation: str = Field(min_length=1, max_length=2000)
    risks: str = Field(max_length=2000)


class WorkflowConfig(Model):
    model: str = "gemini-4-neon"
    thinking: Literal["medium"] = "medium"
    candidates: int = Field(default=3, ge=1, le=3)
    model_requests: int = Field(default=20, ge=2, le=20)
    investigation_tools: int = Field(default=24, ge=0, le=24)
    optimization_tools: int = Field(default=12, ge=0, le=12)
    sie_searches: int = Field(default=12, ge=0, le=12)
    sie_token_allowance: int = Field(default=75_000_000, ge=50_516_436)
    # Re-measure the baseline instead of reusing a cached one (custom live runs).
    fresh_baseline: bool = False
    # M17: bounded recovery. Corrections are per workflow run; retries are per failed request.
    hypothesis_corrections: int = Field(default=2, ge=0, le=2)
    provider_retries: int = Field(default=1, ge=0, le=1)
    # Bounded patch-hunk repair turns under m19 before consuming a candidate slot.
    patch_apply_repairs: int = Field(default=0, ge=0, le=2)
    # "diff" keeps M18/legacy unified diffs; "edits" asks for exact search/replace blocks
    # assembled into a canonical unified diff on the host.
    patch_mode: Literal["diff", "edits"] = "diff"
    deadline_seconds: float = Field(default=1200, gt=0)
    final_reserve_seconds: float = Field(default=300, gt=0)
    llm_run_usd: float = Field(default=10, gt=0, le=10)
    llm_cumulative_usd: float = Field(default=20, gt=0, le=20)
    max_files: int = Field(default=5, ge=1, le=5)
    max_changed_lines: int = Field(default=300, ge=1, le=300)
    # M19: "m18" keeps the M18 prompts, tool outputs, schemas and candidate selection exactly;
    # "m19" adds opportunity leads, structured tool views, inline review and outcome-aware
    # hypothesis selection. Both share every budget.
    investigation_policy: Literal["m18", "m19"] = "m18"


class Attempt(Model):
    patch_digest: str
    hypothesis_id: str
    verdict: str
    reason: str
    speedup: float | None = None
    patch_artifact: str | None = None
    verification_artifact: str | None = None


class WorkflowResult(Model):
    run_id: str
    status: str
    provider: str | None = None
    model: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    final_verdict: str | None = None
    final_speedup: float | None = None
    final_verification_artifact: str | None = None
    baseline_id: str | None = None
    profile_id: str | None = None
    index_id: str | None = None
    investigation: InvestigationResult | None = None
    attempts: list[Attempt] = Field(default_factory=list)
    selected_patch: str | None = None
    total_seconds: float = 0
    report_artifact: str | None = None
    llm_usage: list[dict[str, int]] = Field(default_factory=list)
    llm_budget: dict[str, float | int] = Field(default_factory=dict)
    sie_budget: dict[str, float | int] = Field(default_factory=dict)
