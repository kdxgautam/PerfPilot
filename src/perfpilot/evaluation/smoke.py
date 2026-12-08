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
from typing import Any, Literal

from pydantic import Field, model_validator

from perfpilot.agents.model_contract import ModelContract, catalog_failures
from perfpilot.agents.references import EvidenceRegistry, ReferenceProblem
from perfpilot.schemas.execution import Model
from perfpilot.schemas.optimization import CandidateProposal, InvestigationResult

SMOKE_TOTAL_CEILING = 1.0  # operator-approved maximum additional smoke reservation
SMOKE_MAX_OUTPUT_TOKENS = 16_384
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
CandidateProposal whose patch is a unified diff (--- a/{path} and +++ b/{path}) that applies
to that file exactly, keeps the function name and result identical for every input, and
removes the quadratic membership test."""


def scenario_sha256() -> str:
    """Digest of everything the operator approves the models to receive."""
    text = json.dumps(
        {
            "source": SYNTHETIC_SOURCE,
            "workload": WORKLOAD,
            "investigation": INVESTIGATION_PROMPT,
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
        models=models,
        total_usd=total,
        llm_cumulative_usd=round(cumulative, 6),
        superlinked_combined_usd=combined_ceiling,
        scenario_sha256=scenario_sha256(),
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
    if auth.scenario_sha256 != scenario_sha256():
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
    """The patch must touch only the synthetic file and apply to it exactly (never the host
    repository: it is checked with ``git apply --check`` in a fresh temporary directory)."""
    targets = {
        line[4:].strip().removeprefix("a/").removeprefix("b/")
        for line in patch.splitlines()
        if line.startswith(("--- ", "+++ ")) and not line.endswith("/dev/null")
    }
    if targets != {SYNTHETIC_PATH}:
        return [f"patch targets {sorted(targets)[:3]}, expected only {SYNTHETIC_PATH}"]
    with tempfile.TemporaryDirectory(prefix="perfpilot-smoke-") as root:
        target = Path(root) / SYNTHETIC_PATH
        target.parent.mkdir(parents=True)
        target.write_text(SYNTHETIC_SOURCE)
        text = patch if patch.endswith("\n") else patch + "\n"
        check = subprocess.run(
            ["git", "apply", "--check", "--recount", "-"],
            cwd=root,
            input=text,
            capture_output=True,
            text=True,
            timeout=30,
        )
    if check.returncode != 0:
        return ["patch does not apply: " + check.stderr.strip()[:200]]
    return []


ProviderFactory = Callable[[ModelContract, float], Any]


async def smoke_model(item: SmokeModel, make_provider: ProviderFactory) -> dict[str, Any]:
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
        "phases": {},
    }
    started = time.monotonic()
    try:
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
        record["phases"]["candidate"] = {
            "schema_valid": True,
            "hypothesis_matches": hypothesis is not None
            and candidate.hypothesis_id == hypothesis.id,
            "patch_problems": validate_patch(candidate.patch),
            "result": candidate.model_dump(),
        }
        record["status"] = "completed"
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


async def run_smoke(
    auth: SmokeAuthorization,
    make_provider: ProviderFactory,
    on_model: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> list[dict[str, Any]]:
    """Models run sequentially in manifest order; a billing stop ends the whole smoke."""
    records = []
    for item in auth.models:
        record = await smoke_model(item, make_provider)
        records.append(record)
        if on_model is not None:
            await on_model(record)
        if record["stop"]:
            break
    return records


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
                "stop": r["stop"],
            }
        )
    return rows


def evidence_document(auth: SmokeAuthorization, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Sanitized evidence: no credentials, no reasoning text, no repository source."""
    return {
        "kind": "perfpilot_model_smoke_evidence",
        "authorization_id": auth.authorization_id,
        "scenario_sha256": auth.scenario_sha256,
        "total_cap_usd": auth.total_usd,
        "recorded_at": datetime.now(UTC).isoformat(),
        "summary": summarize(records),
        "models": records,
    }
