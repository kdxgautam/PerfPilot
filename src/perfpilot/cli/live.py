"""Live autonomous optimization for the one approved task. Operator interface only.

Two steps, both through ``perfpilot optimize --task sympy__sympy-26063 --live``:

1. Without ``--approval``: a free preflight. It checks prepared images (never builds),
   reads the SIE model catalog (no inference), exports the source snapshot in Docker,
   builds the AST index and links cached embeddings in strict cache-only mode, then writes
   a pending authorization manifest and exits 5. No paid request is possible in this step.
2. With ``--approval`` naming that manifest after the operator sets it to ``approved``:
   every identity and budget check is repeated, the authorization is consumed by
   exclusive file creation, and one workflow runs with paid inference and SIE retrieval.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from perfpilot.cli.codes import ExitCode, Refused, workflow_exit
from perfpilot.cli.output import Reporter
from perfpilot.cli.settings import Paths, resolve_paths, setting
from perfpilot.cli.tasks import build_spec, get_task
from perfpilot.evaluation.authorization import (
    CONTRACT_PROVIDERS,
    LIVE_TASKS,
    LLM_RUN_CEILING,
    PROVIDER_MODELS,
    SIE_REQUEST_CEILING,
    SIE_TOKEN_CEILING,
    SIE_USD_CEILING,
    SUPERLINKED_COMBINED_CEILING,
    LiveAuthorization,
    check_authorization,
    consume_once,
    consumption_record,
    llm_exposure,
    llm_exposure_by_provider,
    load_authorization,
    model_contract_failures,
    representation_aggregate,
    retrieval_reservation,
    sie_budget_readonly,
)
from perfpilot.execution.artifacts import observe_events

DEFAULT_LLM_RUN_USD = 2.0


def retrieval_config(paths: Paths) -> Any:
    from perfpilot.schemas.retrieval import RetrievalConfig

    return RetrievalConfig(source_roots=["sympy"], storage_dir=paths.retrieval)


async def _image_status(spec: Any, purpose: str, config: Any) -> dict[str, Any]:
    if purpose == "snapshot":
        from perfpilot.retrieval.snapshot import export_environment

        return await export_environment(spec, config).preparation_status()
    from perfpilot.cli.execute import _verification_status

    return await _verification_status(spec, purpose)


async def _metadata(paths: Paths) -> dict[str, Any]:
    from perfpilot.retrieval.sie import credentials, model_metadata

    url, key = credentials(paths.settings)
    return await model_metadata(url, key)


async def _snapshot(spec: Any, config: Any) -> Any:
    from perfpilot.retrieval.snapshot import acquire_snapshot

    return await acquire_snapshot(spec, config)


async def _build_index(spec: Any, config: Any, snapshot: Any) -> Any:
    from perfpilot.retrieval import build_index

    return await build_index(spec, config, snapshot=snapshot)


def _open_index(config: Any, index_id: str) -> Any:
    from perfpilot.retrieval import RetrievalIndex
    from perfpilot.retrieval.storage import Store

    return RetrievalIndex(Store(config.storage_dir), index_id, config)


def _make_search(index: Any, paths: Paths, auth: LiveAuthorization) -> Any:
    from perfpilot.retrieval.sie import SIEProvider, credentials
    from perfpilot.schemas.retrieval import InferenceConfig

    url, key = credentials(paths.settings)
    attach_combined(index.store, paths, getattr(auth, "superlinked_combined_usd", None))
    return SIEProvider(
        index.store,
        url,
        key,
        config=InferenceConfig(
            token_limit=auth.sie_token_limit,
            ceiling_usd=auth.sie_cumulative_usd,
            request_limit=auth.sie_request_limit,
        ),
    )


def combined_ceiling(paths: Paths, ceiling: float | None = None) -> Any:
    """The cross-ledger guard every Superlinked reservation (SIE or generation) passes."""
    from perfpilot.agents.combined_budget import CombinedCeiling
    from perfpilot.evaluation.authorization import cumulative_budget_ceiling

    return CombinedCeiling(
        paths.retrieval / "index.sqlite",
        paths.ledger,
        cumulative_budget_ceiling(SUPERLINKED_COMBINED_CEILING) if ceiling is None else ceiling,
    )


def attach_combined(store: Any, paths: Paths, ceiling: float | None = None) -> None:
    """Make every SIE reservation in this store pass the combined Superlinked ceiling."""
    if Path(store.root).resolve() != paths.retrieval.resolve():
        raise Refused("SIE store differs from the configured retrieval ledger")
    store.admission = combined_ceiling(paths, ceiling)


def _superlinked_key(paths: Paths) -> str:
    key = setting("SUPERLINKED_API_KEY", paths.settings) or setting("SIE_API_KEY", paths.settings)
    if not key:
        raise Refused("Missing credentials for live execution: SIE_API_KEY")
    return key


async def _model_catalog(paths: Paths, model: str) -> dict[str, Any] | None:
    """Free authenticated catalog read for one generation model."""
    from perfpilot.agents.model_contract import SUPERLINKED_URL, fetch_catalog_entry

    return await fetch_catalog_entry(SUPERLINKED_URL, _superlinked_key(paths), model)


def _make_model(auth: LiveAuthorization, paths: Paths) -> Any:
    if auth.provider == "superlinked":
        from perfpilot.agents.superlinked_provider import SuperlinkedProvider

        assert auth.model_contract is not None  # enforced by the manifest validator
        assert auth.superlinked_combined_usd is not None
        return SuperlinkedProvider(
            _superlinked_key(paths),
            auth.model_contract,
            combined=combined_ceiling(paths, auth.superlinked_combined_usd),
            ledger=paths.ledger,
            run_limit=auth.llm_run_usd,
            cumulative_limit=auth.llm_cumulative_usd,
        )
    if auth.provider == "openai":
        from perfpilot.agents.openai_provider import OpenAIProvider

        key = setting("OPENAI_API_KEY", paths.settings)
        if not key:
            raise Refused("OPENAI_API_KEY is not configured")
        return OpenAIProvider(
            key,
            model=auth.model,
            ledger=paths.ledger,
            run_limit=auth.llm_run_usd,
            cumulative_limit=auth.llm_cumulative_usd,
        )
    from perfpilot.agents.provider import GeminiProvider

    project = setting("GOOGLE_CLOUD_PROJECT", paths.settings)
    if not project:
        raise Refused("GOOGLE_CLOUD_PROJECT is not configured")
    return GeminiProvider(
        project,
        model=auth.model,
        ledger=paths.ledger,
        run_limit=auth.llm_run_usd,
        cumulative_limit=auth.llm_cumulative_usd,
    )


async def _run(spec: Any, index: Any, model: Any, search: Any, auth: LiveAuthorization) -> Any:
    from perfpilot.agents.workflow import run_optimization
    from perfpilot.schemas.optimization import WorkflowConfig

    policy_name = getattr(auth, "investigation_policy", "m18")
    policy_lit: Any = "m19" if policy_name == "m19" else "m18"
    config = WorkflowConfig(
        model=auth.model,
        model_requests=auth.max_model_requests,
        sie_searches=auth.max_searches,
        sie_token_allowance=auth.sie_token_limit,
        llm_run_usd=auth.llm_run_usd,
        llm_cumulative_usd=auth.llm_cumulative_usd,
        fresh_baseline=bool(getattr(auth, "fresh_baseline", False)),
        investigation_policy=policy_lit,
        patch_apply_repairs=1 if policy_lit == "m19" else 0,
        patch_mode="edits" if policy_lit == "m19" else "diff",
    )
    return await run_optimization(
        spec, index, model, config=config, retrieval=search, live_approved=True
    )


@dataclass
class LiveRuntime:
    """Live entry points; tests substitute deterministic fakes for every external effect."""

    paths: Paths = field(default_factory=resolve_paths)
    image_status: Any = _image_status
    metadata: Any = _metadata
    snapshot: Any = _snapshot
    build_index: Any = _build_index
    open_index: Any = _open_index
    make_search: Any = _make_search
    make_model: Any = _make_model
    run_optimization: Any = _run
    sie_budget: Any = sie_budget_readonly
    llm_exposure: Any = llm_exposure
    extra: dict[str, Any] = field(default_factory=dict)
    model_catalog: Any = _model_catalog
    provider_exposure: Any = llm_exposure_by_provider


@dataclass(frozen=True)
class ModelChoice:
    """The operator's model request for a new manifest (provider plus optional contract)."""

    provider: str = "gemini"
    contract_path: Path | None = None
    llm_run_usd: float | None = None
    investigation_policy: str = "m18"


async def model_terms(choice: ModelChoice, rt: LiveRuntime, sie: dict[str, Any]) -> dict[str, Any]:
    """Manifest fields for the chosen model and investigation policy."""
    if choice.investigation_policy not in {"m18", "m19"}:
        raise Refused(f"Unknown investigation policy {choice.investigation_policy!r}")
    terms = await _model_terms(choice, rt, sie)
    return {**terms, "investigation_policy": choice.investigation_policy}


async def _model_terms(choice: ModelChoice, rt: LiveRuntime, sie: dict[str, Any]) -> dict[str, Any]:
    """Manifest fields for the chosen model; contract models are checked against the catalog."""
    run_usd = DEFAULT_LLM_RUN_USD if choice.llm_run_usd is None else choice.llm_run_usd
    if not 0 < run_usd <= LLM_RUN_CEILING:
        raise Refused(f"LLM per-run cap must be above $0 and at most ${LLM_RUN_CEILING:.2f}")
    if choice.provider in PROVIDER_MODELS:
        if choice.contract_path is not None:
            raise Refused("--model-contract applies only to --provider superlinked")
        return {
            "model": PROVIDER_MODELS[choice.provider],
            "llm_run_usd": run_usd,
            "fresh_baseline": True,
        }
    if choice.provider not in CONTRACT_PROVIDERS:
        raise Refused(f"Unknown provider {choice.provider!r}")
    if choice.contract_path is None:
        raise Refused("--provider superlinked needs an operator-approved --model-contract file")
    from perfpilot.agents.model_contract import catalog_failures, load_contract

    try:
        contract = load_contract(choice.contract_path)
    except ValueError as error:
        raise Refused(f"Invalid model contract: {str(error)[:400]}") from None
    entry = await rt.model_catalog(rt.paths, contract.model)
    failures = catalog_failures(contract, entry)
    if failures:
        raise Refused("Model contract refused: " + "; ".join(failures))
    terms: dict[str, Any] = {
        "model": contract.model,
        "reasoning": contract.reasoning_label,
        "model_contract": contract,
        "superlinked_combined_usd": SUPERLINKED_COMBINED_CEILING,
        "llm_run_usd": run_usd,
        "fresh_baseline": True,
    }
    probe = LiveAuthorization.model_construct(provider="superlinked", max_searches=12, **terms)
    exposure = rt.provider_exposure(rt.paths.ledger, "superlinked")
    combined = model_contract_failures(probe, entry, sie, exposure)
    if combined:
        raise Refused("Model contract refused: " + "; ".join(combined))
    return terms


async def contract_inputs(auth: LiveAuthorization, rt: LiveRuntime) -> dict[str, Any]:
    """Catalog entry and provider exposure for re-checking a contract manifest; none otherwise."""
    if auth.provider not in CONTRACT_PROVIDERS:
        return {}
    return {
        "llm_catalog": await rt.model_catalog(rt.paths, auth.model),
        "superlinked_llm_exposure_usd": rt.provider_exposure(rt.paths.ledger, auth.provider),
    }


def credential_check(paths: Paths, provider: str) -> list[str]:
    missing = []
    if not (
        setting("SUPERLINKED_API_KEY", paths.settings) or setting("SIE_API_KEY", paths.settings)
    ):
        missing.append("SUPERLINKED_API_KEY")
    if provider in CONTRACT_PROVIDERS:
        return missing  # Superlinked generation uses the same Superlinked key.
    needed = "OPENAI_API_KEY" if provider == "openai" else "GOOGLE_CLOUD_PROJECT"
    if not setting(needed, paths.settings):
        missing.append(needed)
    return missing


async def image_states(
    spec: Any, config: Any, rt: LiveRuntime, purposes: tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    return {purpose: await rt.image_status(spec, purpose, config) for purpose in purposes}


def require_images(states: dict[str, dict[str, Any]]) -> None:
    missing = [p for p, s in states.items() if not s.get("prepared_present")]
    if missing:
        raise Refused(
            "Prepared images are absent for: " + ", ".join(missing) + ". Live execution "
            "never prepares images; that needs a separate image-preparation approval."
        )


def manifest_rows(auth: LiveAuthorization, sie: dict[str, Any], llm: float) -> list[str]:
    tokens, usd = retrieval_reservation(auth.max_searches)
    return [
        f"task: {auth.task} · {auth.repository} @ {auth.revision[:12]}",
        f"workload sha256: {auth.workload_sha256[:16]}…",
        f"model: {auth.provider} {auth.model} (reasoning {auth.reasoning}), "
        f"at most {auth.max_model_requests} requests · investigation policy "
        f"{auth.investigation_policy}",
        f"retrieval: index {auth.index_id[:16]}… · {auth.chunks} chunks · "
        f"{auth.embedding_model} @ {auth.embedding_revision[:12]} + "
        f"{auth.reranking_model} @ {auth.reranking_revision[:12]} · "
        f"new embeddings: {auth.expected_new_embeddings}",
        f"maximum new LLM charge: ${auth.llm_run_usd:.2f} (reservation cap); "
        f"cumulative exposure now ${llm:.4f} of ${auth.llm_cumulative_usd:.2f}",
        f"maximum new SIE charge: ${usd:.4f} for at most {auth.max_searches} searches "
        f"({tokens:,} conservative tokens); cumulative exposure now "
        f"${float(sie['settled_plus_reserved_usd']):.4f} of ${auth.sie_cumulative_usd:.2f}",
        "one autonomous investigation; the authorization is consumed before dispatch",
        *contract_rows(auth),
    ]


def contract_rows(auth: LiveAuthorization) -> list[str]:
    contract = auth.model_contract
    if contract is None:
        return []
    return [
        f"model contract: reasoning {contract.reasoning_label} (structured "
        f"{contract.structured_reasoning_effort or 'catalog default'}) · context ≥ "
        f"{contract.min_context_tokens:,} · output ≤ {contract.max_output_tokens:,} tokens",
        f"price basis: {contract.price_basis} ${contract.input_usd_per_million}/"
        f"${contract.output_usd_per_million} per 1M in/out ({contract.price_source}) · catalog "
        f"{contract.catalog_digest[:16]}…",
        f"combined Superlinked ceiling (retrieval + generation): "
        f"${auth.superlinked_combined_usd:.2f} · fresh baseline: "
        f"{'yes' if auth.fresh_baseline else 'no'}",
    ]


async def prepare(
    task_id: str,
    provider: str,
    reporter: Reporter,
    rt: LiveRuntime,
    session: Any,
    choice: ModelChoice | None = None,
) -> int:
    """Free preflight and cache-only index recovery; writes a pending manifest."""
    task = get_task(task_id)
    if task.id not in LIVE_TASKS:
        raise Refused(f"Live execution is authorized only for {', '.join(LIVE_TASKS)}")
    choice = choice or ModelChoice(provider)
    if provider not in PROVIDER_MODELS and provider not in CONTRACT_PROVIDERS:
        raise Refused(f"Unknown provider {provider!r}")
    paths = rt.paths
    missing = credential_check(paths, provider)
    if missing:
        raise Refused("Missing credentials for live execution: " + ", ".join(missing))
    spec = build_spec(task.id, paths.artifacts)
    config = retrieval_config(paths)
    reporter.note(
        "LIVE PREFLIGHT — no paid inference. Checks images, SIE model metadata, the source "
        "snapshot and cache-only embedding coverage, then writes an authorization request.",
        style="bold magenta",
    )
    from perfpilot.retrieval.engine import CacheMiss

    with reporter, observe_events(reporter.observe):
        states = await image_states(spec, config, rt, ("verify", "profile", "snapshot"))
        await session.stage(
            "image_check",
            "completed",
            reason=", ".join(
                f"{p}={'present' if s.get('prepared_present') else 'absent'}"
                for p, s in states.items()
            ),
        )
        require_images(states)
        await session.stage("sie_metadata", "started")
        metadata = await rt.metadata(paths)
        await session.stage("sie_metadata", "completed", reason=metadata["embedding_revision"][:12])
        await session.stage("snapshot_export", "started")
        snapshot = await rt.snapshot(spec, config)
        await session.stage("snapshot_export", "completed", files=len(snapshot.files))
        await session.stage("source_index", "started")
        index = await rt.build_index(spec, config, snapshot)
        await session.stage(
            "source_index", "completed", index_id=index.id[:16], chunks=len(index.chunks)
        )
        try:
            coverage = index.cache_coverage(metadata["model_key"], metadata["dimension"])
            await session.stage(
                "cache_coverage",
                "completed" if not coverage["cache_misses"] else "failed",
                reason=f"{coverage['cache_hits']} hits, {coverage['cache_misses']} misses",
            )
            try:
                if coverage["cache_misses"]:
                    raise CacheMiss(coverage["cache_misses"], coverage["chunks"])
                manifest = await index.link_from_cache(metadata["model_key"], metadata["dimension"])
            except CacheMiss as miss:
                raise Refused(
                    f"Live preflight refused: {miss}. New embeddings need a separate "
                    "source-transmission and budget approval."
                ) from None
            await session.stage(
                "cache_link", "completed", reason=manifest.state, chunks=manifest.embedded
            )
            representation_hash = representation_aggregate(c.representation() for c in index.chunks)
        finally:
            index.store.close()
    sie = rt.sie_budget(paths.retrieval)
    llm = rt.llm_exposure(paths.ledger)
    terms = await model_terms(choice, rt, sie)
    auth = LiveAuthorization(
        authorization_id=uuid.uuid4().hex,
        authorization_status="pending_operator_approval",
        task=task.id,  # type: ignore[arg-type]  # checked against LIVE_TASKS above
        repository=spec.repository,
        revision=spec.revision,
        workload_sha256=hashlib.sha256(spec.workload_source.encode()).hexdigest(),
        original_image_id=states["verify"]["original_image_id"],
        prepared_images={p: states[p]["prepared_key"] for p in ("verify", "profile")},
        snapshot_id=snapshot.id,
        index_id=index.id,
        chunks=len(index.chunks),
        representation_hashes_sha256=representation_hash,
        sie_model_key=metadata["model_key"],
        embedding_model=metadata["embedding_model"],
        embedding_revision=metadata["embedding_revision"],
        reranking_model=metadata["reranking_model"],
        reranking_revision=metadata["reranking_revision"],
        provider=provider,  # type: ignore[arg-type]
        llm_cumulative_usd=20.0,
        sie_cumulative_usd=SIE_USD_CEILING,
        sie_token_limit=SIE_TOKEN_CEILING,
        sie_request_limit=SIE_REQUEST_CEILING,
        artifact_root=str(paths.artifacts),
        prepared_at=datetime.now(UTC).isoformat(),
        basis={"cache": coverage, "sie_budget": sie, "llm_exposure_usd": llm},
        **terms,
    )
    path = paths.artifacts / "authorizations" / f"{auth.authorization_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        stream.write(auth.model_dump_json(indent=2) + "\n")
    reporter.section(
        "PROPOSED LIVE AUTHORIZATION (pending operator approval)", manifest_rows(auth, sie, llm)
    )
    raise Refused(
        "Live execution needs operator approval. Review the manifest, set "
        f'authorization_status to "approved", then run: perfpilot optimize --task {task.id} '
        f"--live --approval {path}",
        {"manifest": str(path), "authorization_id": auth.authorization_id},
    )


async def execute(
    task_id: str, approval: Path, reporter: Reporter, rt: LiveRuntime, session: Any
) -> int:
    """Re-verify everything, prepare clients, consume the authorization once, then run."""
    paths = rt.paths
    try:
        auth = load_authorization(approval)
    except ValueError as error:
        raise Refused(f"Invalid authorization manifest: {str(error)[:400]}") from None
    missing = credential_check(paths, auth.provider)
    if missing:
        raise Refused("Missing credentials for live execution: " + ", ".join(missing))
    spec = build_spec(get_task(task_id).id, paths.artifacts)
    config = retrieval_config(paths)
    states = await image_states(spec, config, rt, ("verify", "profile"))
    try:
        index = rt.open_index(config, auth.index_id)
    except ValueError:
        index = None
    search = model = None
    try:
        metadata = await rt.metadata(paths)
        sie = rt.sie_budget(paths.retrieval)
        llm = rt.llm_exposure(paths.ledger)
        representation_hash = (
            representation_aggregate(c.representation() for c in index.chunks) if index else ""
        )
        failures = check_authorization(
            auth,
            task=task_id,
            spec=spec,
            image_status=states,
            index=index,
            representation_hash=representation_hash,
            sie_model=metadata,
            sie_budget=sie,
            llm_exposure_usd=llm,
            artifact_root=paths.artifacts,
            **await contract_inputs(auth, rt),
        )
        if index is not None and not failures:
            coverage = index.cache_coverage(metadata["model_key"], metadata["dimension"])
            if coverage["cache_misses"]:
                failures.append(f"{coverage['cache_misses']} embeddings are not cached")
        if failures:
            raise Refused("Live authorization refused: " + "; ".join(failures))
        # Free steps first, so a configuration failure cannot use up the single run.
        search = rt.make_search(index, paths, auth)
        await search.preflight()
        if search.model_key != auth.sie_model_key:
            raise Refused("Live authorization refused: SIE model contract changed")
        model = rt.make_model(auth, paths)
        try:
            consume_once(
                auth.consumption_path(paths.artifacts),
                consumption_record(auth, sie_budget=sie, llm_exposure_usd=llm),
            )
        except FileExistsError:
            raise Refused("Live authorization refused: authorization already consumed") from None
        return await dispatch(spec, index, auth, search, model, sie, llm, reporter, rt, session)
    finally:
        if model is not None and hasattr(model, "close"):
            await model.close()
        if search is not None and hasattr(search, "close"):
            await search.close()
        if index is not None:
            index.store.close()


async def dispatch(
    spec: Any,
    index: Any,
    auth: LiveAuthorization,
    search: Any,
    model: Any,
    sie_before: dict[str, Any],
    llm_before: float,
    reporter: Reporter,
    rt: LiveRuntime,
    session: Any,
) -> int:
    from perfpilot.cli.execute import _workflow_payload, _workflow_rows

    reporter.model_tag = "LIVE"
    reporter.note(
        f"LIVE AUTONOMOUS RUN — paid inference via {auth.provider} {auth.model} and "
        "Superlinked SIE retrieval. Model findings are model-generated; host verdicts decide.",
        style="bold magenta",
    )
    reporter.section("AUTHORIZED LIMITS", manifest_rows(auth, sie_before, llm_before))
    paths = rt.paths
    with reporter, observe_events(reporter.observe):
        await session.stage("live_dispatch", "started", reason=auth.authorization_id)
        search.approve([c.representation() for c in index.chunks], [])
        result = await rt.run_optimization(spec, index, model, search, auth)
    sie_after = rt.sie_budget(paths.retrieval)
    llm_after = rt.llm_exposure(paths.ledger)
    payload = _workflow_payload(result, scripted=False)
    payload["journal"] = str(session.path)
    payload["authorization_id"] = auth.authorization_id
    payload["accounting"] = {
        "llm_exposure_before_usd": llm_before,
        "llm_exposure_after_usd": llm_after,
        "llm_run_increase_usd": llm_after - llm_before,
        "sie_exposure_before_usd": sie_before["settled_plus_reserved_usd"],
        "sie_exposure_after_usd": sie_after["settled_plus_reserved_usd"],
        "sie_unresolved_after": sie_after["unknown_charges"],
        "llm_usage": result.llm_usage,
        "note": "LLM charges are adapter estimates; unresolved reservations are not settlements",
    }
    outcome = auth.consumption_path(paths.artifacts).with_name(
        f"{auth.authorization_id}.outcome.json"
    )
    with outcome.open("x") as stream:
        keys = ("run_id", "status", "final_verdict", "final_speedup", "report", "accounting")
        json.dump({k: payload[k] for k in keys}, stream, indent=2, default=str)
    code = workflow_exit(
        result.status,
        result.final_verdict,
        [a.verdict for a in result.attempts],
        result.error_type is not None,
    )
    model_rows, host_rows = _workflow_rows(payload)
    reporter.section("LIVE MODEL FINDINGS (model-generated; references host-validated)", model_rows)
    reporter.section("HOST VERDICT (authoritative)", host_rows)
    accounting = payload["accounting"]
    reporter.section(
        "INFERENCE ACCOUNTING",
        [
            f"LLM exposure ${accounting['llm_exposure_before_usd']:.4f} → "
            f"${accounting['llm_exposure_after_usd']:.4f} "
            f"(+${accounting['llm_run_increase_usd']:.4f}, estimated)",
            f"SIE exposure ${float(accounting['sie_exposure_before_usd']):.4f} → "
            f"${float(accounting['sie_exposure_after_usd']):.4f} · "
            f"{accounting['sie_unresolved_after']} unresolved reservation(s)",
            f"authorization {auth.authorization_id} consumed; outcome {outcome}",
        ],
    )
    reporter.result("optimize", code, payload)
    return code


async def optimize_live(
    task_id: str,
    approval: Path | None,
    provider: str,
    reporter: Reporter,
    rt: LiveRuntime,
    choice: ModelChoice | None = None,
) -> int:
    from perfpilot.cli.execute import Session

    session = Session(rt.paths.artifacts)
    if approval is None:
        return await prepare(task_id, provider, reporter, rt, session, choice)
    return await execute(task_id, approval, reporter, rt, session)


__all__ = ["ExitCode", "LiveRuntime", "optimize_live"]
