"""M18 compatibility smoke tests for Superlinked generation models (single-use, paid).

Each approved model runs one synthetic investigation and one synthetic candidate proposal
through the real ``SuperlinkedProvider``: genuine tool calls answered by host tools over a
synthetic module, multi-turn tool responses, the real ``InvestigationResult`` and
``CandidateProposal`` schemas, host-side validation of typed references and of the patch, and
the provider's billing headers. No repository source, retrieval or Docker work is involved.

The preflight is free and writes a pending manifest that binds every contract, per-model cap,
the total cap, the ledgers and a digest of the synthetic scenario. Execution repeats every
catalog, identity and budget check, then consumes the manifest before the first paid request.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import Field, model_validator

from perfpilot.agents.model_contract import ModelContract, catalog_failures
from perfpilot.agents.references import EvidenceRegistry, ReferenceProblem
from perfpilot.schemas.execution import Model
from perfpilot.schemas.optimization import CandidateProposal, InvestigationResult

SMOKE_TOTAL_CEILING = 2.0  # largest operator-approved additional smoke reservation per manifest
SMOKE_MAX_OUTPUT_TOKENS = 32_768  # the contracts' real output allowance
# Per-model cap = two worst-case requests at this serialized size: one in flight plus one
# unresolved, on top of settled charges. Each request is still bounded by its real size.
SMOKE_CAP_INPUT_BYTES = 48 * 1024
SMOKE_DEADLINE_SECONDS = 600.0
INVESTIGATION_TOOLS = ["get_profile", "read_source", "lookup_symbol"]
CANDIDATE_TOOLS = ["read_source"]
STOP_MARKERS = ("exceeded conservative reservation", "exceeded the contract")

SYNTHETIC_PATH = "synthetic/dedupe.py"
SYNTHETIC_SOURCE = '''"""Synthetic module for provider compatibility tests; not repository code."""


def dedupe_sorted(values):
    """Return the distinct values in ascending order."""
    result = []
    for value in sorted(values):
        if value not in result:
            result.append(value)
    return result
'''
WORKLOAD = "dedupe_sorted([i % 500 for i in range(20_000)])"
INVESTIGATION_PROMPT = """You are the investigation role of a performance engineering agent.
This is a synthetic compatibility exercise; the module is not real repository code.

Workload: {workload}
Initial profile evidence: runtime function {fn} accounts for most of the cumulative time.

Use the tools in two steps. First call get_profile with runtime_id {fn} to receive that
function's measurements and its source reference. Then call read_source with the source
reference you received. Do not guess references; pass each exactly as shown.

Then return an InvestigationResult. Each hypothesis must cite only the FN and SRC references
whose content you received, and must explain the mechanism that makes the code slow."""
CANDIDATE_PROMPT = """You are the optimization role of a performance engineering agent.
This is a synthetic compatibility exercise; the module is not real repository code.

Hypothesis {hypothesis_id}: {mechanism}
Workload: {workload}

Call read_source with source_ref {src} to read the current file {path}. Then return a
CandidateProposal whose patch is a unified diff that applies to that file exactly: start with
'diff --git a/{path} b/{path}', then '--- a/{path}' and '+++ b/{path}', then valid @@ hunks.
Keep the function name and the result identical for every input, and remove the quadratic
membership test. No test, benchmark or timing edits. Return no markdown fences."""
# Candidate-only smokes start from this fixed hypothesis instead of a model investigation.
FIXED_HYPOTHESIS = {
    "id": "H1",
    "mechanism": (
        "`value not in result` scans the result list for every input value, so the loop is "
        "O(n*d) for n values and d distinct values; the input is already sorted, so a set or "
        "a comparison with the last kept value removes the scan."
    ),
}
# "m19_investigation": the investigation phase only, through the M19 wire schema
# (InvestigationResultReviewed) with the M19 policy text, then host reference and review checks.
Mode = Literal["full", "candidate", "m19_investigation"]


def investigation_prompt(mode: str) -> str:
    if mode != "m19_investigation":
        return INVESTIGATION_PROMPT
    from perfpilot.agents.investigation_policy import POLICY

    return INVESTIGATION_PROMPT + "\n\n" + POLICY


def scenario_sha256(mode: Mode = "full") -> str:
    """Digest of everything the operator approves the models to receive."""
    text = json.dumps(
        {
            "mode": mode,
            "fixed_hypothesis": FIXED_HYPOTHESIS if mode == "candidate" else None,
            "source": SYNTHETIC_SOURCE,
            "workload": WORKLOAD,
            "investigation": investigation_prompt(mode),
            "candidate": CANDIDATE_PROMPT,
            "tools": [INVESTIGATION_TOOLS, CANDIDATE_TOOLS],
        },
        sort_keys=True,
    )
    return hashlib.sha256(text.encode()).hexdigest()


def _ceil(value: float, step: float) -> float:
    return math.ceil(round(value / step, 6)) * step


def smoke_contract(contract: ModelContract) -> ModelContract:
    """The approved contract with the output allowance limited for the smoke."""
    return contract.model_copy(
        update={"max_output_tokens": min(contract.max_output_tokens, SMOKE_MAX_OUTPUT_TOKENS)}
    )


def model_cap(contract: ModelContract) -> float:
    return round(_ceil(2 * contract.reservation_usd(SMOKE_CAP_INPUT_BYTES), 0.01), 2)


class SmokeModel(Model):
    contract: ModelContract
    run_usd: float = Field(gt=0, le=SMOKE_TOTAL_CEILING)


class SmokeAuthorization(Model):
    schema_version: Literal[1] = 1
    kind: Literal["perfpilot_model_smoke_authorization"] = "perfpilot_model_smoke_authorization"
    authorization_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    authorization_status: Literal["pending_operator_approval", "approved"]
    approved_runs: Literal[1] = 1
    # "candidate": candidate generation only, from a fixed synthetic hypothesis.
    mode: Mode = "full"
    models: list[SmokeModel] = Field(min_length=1, max_length=3)
    total_usd: float = Field(gt=0, le=SMOKE_TOTAL_CEILING)
    llm_cumulative_usd: float = Field(gt=0, le=20.0)
    superlinked_combined_usd: float = Field(gt=0, le=20.0)
    scenario_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    artifact_root: str
    ledger: str
    retrieval_store: str
    prepared_at: str
    basis: dict[str, Any]

    @model_validator(mode="after")
    def coherent(self) -> SmokeAuthorization:
        names = [m.contract.model for m in self.models]
        if len(set(names)) != len(names):
            raise ValueError("Each model may appear once")
        if sum(m.run_usd for m in self.models) > self.total_usd + 1e-9:
            raise ValueError("Per-model caps exceed the total smoke cap")
        if any(m.contract.max_output_tokens > SMOKE_MAX_OUTPUT_TOKENS for m in self.models):
            raise ValueError("Smoke output allowance exceeds the smoke bound")
        return self

    def consumption_path(self, root: Path) -> Path:
        return root / "authorizations" / f"{self.authorization_id}.consumed.json"


def build_authorization(
    contracts: list[ModelContract],
    *,
    artifact_root: Path,
    ledger: Path,
    retrieval_store: Path,
    llm_exposure_usd: float,
    combined_ceiling: float,
    basis: dict[str, Any],
    mode: Mode = "full",
) -> SmokeAuthorization:
    bounded = [smoke_contract(c) for c in contracts]
    caps = [model_cap(c) for c in bounded]
    total = round(sum(caps), 2)
    if total > SMOKE_TOTAL_CEILING:
        raise ValueError(
            f"Smoke caps total ${total:.2f}, above the approved ${SMOKE_TOTAL_CEILING:.2f}"
        )
    models = [SmokeModel(contract=c, run_usd=cap) for c, cap in zip(bounded, caps, strict=True)]
    cumulative = _ceil(llm_exposure_usd + total, 1e-6)
    if cumulative > 20.0:
        raise ValueError("Smoke cap cannot fit the cumulative LLM ceiling")
    return SmokeAuthorization(
        authorization_id=uuid.uuid4().hex,
        authorization_status="pending_operator_approval",
        mode=mode,
        models=models,
        total_usd=total,
        llm_cumulative_usd=round(cumulative, 6),
        superlinked_combined_usd=combined_ceiling,
        scenario_sha256=scenario_sha256(mode),
        artifact_root=str(artifact_root),
        ledger=str(ledger.resolve()),
        retrieval_store=str(retrieval_store.resolve()),
        prepared_at=datetime.now(UTC).isoformat(),
        basis=basis,
    )


def check_smoke(
    auth: SmokeAuthorization,
    *,
    catalog: dict[str, dict[str, Any] | None],
    artifact_root: Path,
    ledger: Path,
    retrieval_store: Path,
    llm_exposure_usd: float,
    combined_exposure_usd: float,
) -> list[str]:
    """Every failed check; an empty list means the approved smoke may consume and run."""
    failures = []
    if auth.authorization_status != "approved":
        failures.append("authorization_status is not approved")
    if auth.scenario_sha256 != scenario_sha256(auth.mode):
        failures.append("synthetic scenario changed since approval")
    if Path(auth.artifact_root) != artifact_root:
        failures.append("artifact_root differs from the configured smoke directory")
    if auth.ledger != str(ledger.resolve()):
        failures.append("LLM ledger differs from the approved ledger")
    if auth.retrieval_store != str(retrieval_store.resolve()):
        failures.append("retrieval store differs from the approved ledger")
    for item in auth.models:
        failures += [
            f"{item.contract.model}: {f}"
            for f in catalog_failures(item.contract, catalog.get(item.contract.model))
        ]
    if llm_exposure_usd + auth.total_usd > auth.llm_cumulative_usd + 1e-9:
        failures.append("LLM exposure grew; the smoke cap no longer fits the approved ceiling")
    if combined_exposure_usd + auth.total_usd > auth.superlinked_combined_usd:
        failures.append("combined Superlinked reservation cannot fit the combined ceiling")
    if auth.consumption_path(artifact_root).exists():
        failures.append("authorization already consumed")
    return failures


class SyntheticTools:
    """Host tools over the synthetic module, with real typed references."""

    def __init__(self) -> None:
        self.refs = EvidenceRegistry(uuid.uuid4().hex)
        self.fn = self.refs.ref("FN", f"{SYNTHETIC_PATH}:dedupe_sorted")
        self.src = self.refs.ref("SRC", f"{SYNTHETIC_PATH}#chunk-1")
        self.definition = self.refs.ref("DEF", f"{SYNTHETIC_PATH}#def-dedupe_sorted")
        self.trace: list[dict[str, Any]] = []

    async def __call__(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        value = str(args.get("query", ""))
        try:
            result = self._dispatch(name, value)
            self.trace.append({"tool": name, "argument": value[:80], "ok": True})
            return result
        except ReferenceProblem as problem:
            self.trace.append({"tool": name, "argument": value[:80], "error": problem.code})
            return problem.feedback()

    def _dispatch(self, name: str, value: str) -> dict[str, Any]:
        if name == "get_profile":
            if not value.strip():
                return {"functions": [{"function_id": self.fn, "cumulative_share": 0.97}]}
            self.refs.resolve(value, ("FN",))
            self.refs.expose("FN", f"{SYNTHETIC_PATH}:dedupe_sorted")
            return {
                "function_id": self.fn,
                "name": "dedupe_sorted",
                "file": SYNTHETIC_PATH,
                "line": 4,
                "calls": 1,
                "cumulative_share": 0.97,
                "self_share": 0.95,
                "hot_line": "if value not in result:",
                "source_ref": self.src,
            }
        if name == "read_source":
            kind, canonical = self.refs.resolve(value, ("SRC", "DEF"))
            self.refs.expose(kind, canonical)
            self.refs.expose("SRC", f"{SYNTHETIC_PATH}#chunk-1")  # the content returned
            return {
                "source_ref": self.src,
                "path": SYNTHETIC_PATH,
                "start_line": 1,
                "content": SYNTHETIC_SOURCE,
                "complete": True,
            }
        if name == "lookup_symbol":
            return {"matches": [{"source_ref": self.src, "definition_ref": self.definition}]}
        raise ValueError(f"unknown tool {name}")

    def validate(self, result: InvestigationResult) -> list[str]:
        """Host validation: every citation resolves and its content was exposed."""
        problems = []
        for hypothesis in result.hypotheses:
            for value in hypothesis.function_ids:
                problems += self._check(value, ("FN",))
            for value in hypothesis.chunk_ids:
                problems += self._check(value, ("SRC",))
        if not result.hypotheses:
            problems.append("no hypotheses returned")
        return problems

    def _check(self, value: str, kinds: tuple[Any, ...]) -> list[str]:
        try:
            self.refs.resolve(value, kinds, require_exposed=True)
        except ReferenceProblem as problem:
            return [f"{problem.code}:{value[:40]}"]
        return []


def validate_patch(patch: str) -> list[str]:
    """Every host rule a live candidate meets, against a synthetic snapshot: the workflow's
    ``validate_candidate`` (structure, headers, write policy, size, prohibited edits), exact
    application with ``post_image_digest``, and ``git apply --check`` with the container's
    flags in a fresh temporary directory (never the host repository)."""
    from perfpilot.agents.workflow import post_image_digest, validate_candidate
    from perfpilot.schemas.execution import EnvironmentConfig
    from perfpilot.schemas.optimization import WorkflowConfig

    environment = EnvironmentConfig(
        image="synthetic", repository_dir="/synthetic", writable_paths=["synthetic"]
    )
    file = SimpleNamespace(path=SYNTHETIC_PATH, content=SYNTHETIC_SOURCE, editable=True)
    index: Any = SimpleNamespace(snapshot=SimpleNamespace(files=[file]))
    spec: Any = SimpleNamespace(environment=environment)
    try:
        proposal = CandidateProposal(
            hypothesis_id="H1", rationale="r", patch=patch, preservation="p", risks=""
        )
        validate_candidate(proposal, index, spec, WorkflowConfig())
    except ValueError as error:
        return [f"host validation: {str(error)[:240]}"]
    problems = []
    if post_image_digest(patch, index) is None:
        problems.append("patch does not apply exactly to the synthetic snapshot")
    with tempfile.TemporaryDirectory(prefix="perfpilot-smoke-") as root:
        target = Path(root) / SYNTHETIC_PATH
        target.parent.mkdir(parents=True)
        target.write_text(SYNTHETIC_SOURCE)
        check = subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "--check", "-"],
            cwd=root,
            input=patch,
            capture_output=True,
            text=True,
            timeout=30,
        )
    if check.returncode != 0:
        problems.append("git apply --check failed: " + check.stderr.strip()[:200])
    return problems


ProviderFactory = Callable[[ModelContract, float], Any]


async def smoke_model(
    item: SmokeModel, make_provider: ProviderFactory, mode: Mode = "full"
) -> dict[str, Any]:
    """One model's sanitized compatibility record; raises nothing except cancellation."""
    contract = item.contract
    provider = make_provider(contract, item.run_usd)
    deadline = time.monotonic() + SMOKE_DEADLINE_SECONDS
    provider.can_request = lambda: time.monotonic() < deadline - contract.request_timeout_seconds
    tools = SyntheticTools()
    record: dict[str, Any] = {
        "model": contract.model,
        "reasoning_effort": contract.reasoning_label,
        "structured_reasoning_effort": contract.structured_reasoning_effort or "catalog_default",
        "price_basis": contract.price_basis,
        "contract_prices_usd_per_million": [
            contract.input_usd_per_million,
            contract.output_usd_per_million,
        ],
        "max_output_tokens": contract.max_output_tokens,
        "run_cap_usd": item.run_usd,
        "request_timeout_seconds": contract.request_timeout_seconds,
        "mode": mode,
        "phases": {},
    }
    started = time.monotonic()
    try:
        hypothesis: Any = SimpleNamespace(**FIXED_HYPOTHESIS)
        if mode == "m19_investigation":
            from perfpilot.agents.investigation_policy import bind_reviews
            from perfpilot.schemas.optimization import InvestigationResultReviewed

            prompt = investigation_prompt(mode).format(workload=WORKLOAD, fn=tools.fn)
            wire = await provider.respond(
                prompt, InvestigationResultReviewed, tools, INVESTIGATION_TOOLS, 4, 4
            )
            assert isinstance(wire, InvestigationResultReviewed)
            canonical = wire.canonical()
            problems = tools.validate(canonical)
            empty_graph: Any = SimpleNamespace(report=SimpleNamespace(edges=[]))
            bound, flags = bind_reviews(canonical.hypotheses, wire.reviews, empty_graph, set())
            # Edge flags need a profile graph; the synthetic fixture has none.
            flags = {
                k: [f for f in v if f != "no_cited_caller_callee_edge"] for k, v in flags.items()
            }
            record["phases"]["investigation"] = {
                "schema": "InvestigationResultReviewed",
                "schema_valid": True,
                "reference_problems": problems,
                "reviews_bound": sorted(bound),
                "review_flags": {k: v for k, v in flags.items() if v},
                "categories": sorted({r.category for r in bound.values()}),
                "result": wire.model_dump(),
            }
            record["status"] = "completed"
        if mode == "full":
            prompt = INVESTIGATION_PROMPT.format(workload=WORKLOAD, fn=tools.fn)
            investigation = await provider.respond(
                prompt, InvestigationResult, tools, INVESTIGATION_TOOLS, 4, 4
            )
            assert isinstance(investigation, InvestigationResult)
            problems = tools.validate(investigation)
            record["phases"]["investigation"] = {
                "schema_valid": True,
                "reference_problems": problems,
                "result": investigation.model_dump(),
            }
            hypothesis = investigation.hypotheses[0] if investigation.hypotheses else None
        if mode != "m19_investigation":
            await candidate_phase(record, provider, tools, hypothesis)
    except Exception as error:  # a compatibility finding, recorded without content
        record["status"] = "failed"
        record["error"] = {"type": type(error).__name__, "message": str(error)[:300]}
    finally:
        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        record["tool_trace"] = tools.trace
        record["requests"] = provider.requests
        record["billing"] = provider.billing
        record["usage"] = provider.usage
        await provider.close()
    record["stop"] = any(m in record.get("error", {}).get("message", "") for m in STOP_MARKERS)
    return record


async def candidate_phase(
    record: dict[str, Any], provider: Any, tools: Any, hypothesis: Any
) -> None:
    candidate_started = provider.requests
    candidate = await provider.respond(
        CANDIDATE_PROMPT.format(
            hypothesis_id=hypothesis.id if hypothesis else "h1",
            mechanism=hypothesis.mechanism if hypothesis else "Quadratic membership test.",
            workload=WORKLOAD,
            src=tools.src,
            path=SYNTHETIC_PATH,
        ),
        CandidateProposal,
        tools,
        CANDIDATE_TOOLS,
        2,
        provider.requests + 3,
    )
    assert isinstance(candidate, CandidateProposal)
    patch_problems = validate_patch(candidate.patch)
    phase_billing = provider.billing[candidate_started:]
    record["phases"]["candidate"] = {
        "schema_valid": True,
        "hypothesis_matches": hypothesis is not None and candidate.hypothesis_id == hypothesis.id,
        "patch_lines": len(candidate.patch.split("\n")) - 1,
        "patch_valid": not patch_problems,
        "patch_problems": patch_problems,
        "requests": len(phase_billing),
        "latency_seconds": round(sum(b.get("latency_seconds", 0) for b in phase_billing), 3),
        "output_tokens": sum(b.get("completion_tokens") or 0 for b in phase_billing),
        "result": candidate.model_dump(),
    }
    record["status"] = "completed"


async def run_smoke(
    auth: SmokeAuthorization,
    make_provider: ProviderFactory,
    on_model: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> list[dict[str, Any]]:
    """Models run sequentially in manifest order; a billing stop ends the whole smoke."""
    records = []
    for item in auth.models:
        record = await smoke_model(item, make_provider, auth.mode)
        records.append(record)
        if on_model is not None:
            await on_model(record)
        if record["stop"]:
            break
    return records


def investigation_valid(record: dict[str, Any]) -> bool:
    phase = record["phases"].get("investigation")
    if not phase or phase.get("reference_problems") or not phase["result"].get("hypotheses"):
        return False
    hypotheses = {h["id"] for h in phase["result"]["hypotheses"]}
    if "reviews_bound" in phase:
        flags = phase.get("review_flags", {})
        return set(phase["reviews_bound"]) == hypotheses and not flags.get("_result")
    return True


def summarize(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for r in records:
        billing = r["billing"]
        charges = [b.get("charge_usd") for b in billing if b.get("settlement") == "credits_header"]
        prices = [b.get("contract_price_usd") for b in billing if "contract_price_usd" in b]
        rows.append(
            {
                "model": r["model"],
                "status": r["status"],
                "requests": r["requests"],
                "billed_requests": len(charges),
                "unresolved": sum(1 for b in billing if b.get("settlement") == "unresolved"),
                "actual_usd": round(sum(c for c in charges if c is not None), 8),
                "contract_price_usd": round(sum(p for p in prices if p is not None), 8),
                "max_latency_seconds": max(
                    (b.get("latency_seconds", 0) for b in billing), default=0
                ),
                "output_tokens": sum(b.get("completion_tokens") or 0 for b in billing),
                "patch_valid": r["phases"].get("candidate", {}).get("patch_valid", False),
                # M19 wire-schema smoke: references resolve, every hypothesis has its review.
                "investigation_valid": investigation_valid(r),
                "stop": r["stop"],
            }
        )
    return rows


def evidence_document(auth: SmokeAuthorization, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Sanitized evidence: no credentials, no reasoning text, no repository source."""
    return {
        "kind": "perfpilot_model_smoke_evidence",
        "authorization_id": auth.authorization_id,
        "mode": auth.mode,
        "scenario_sha256": auth.scenario_sha256,
        "total_cap_usd": auth.total_usd,
        "recorded_at": datetime.now(UTC).isoformat(),
        "summary": summarize(records),
        "models": records,
    }
