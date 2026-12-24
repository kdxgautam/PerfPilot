"""Indexing and live optimization for operator repositories (M15). Operator interface only.

Both flows mirror M14's two steps. Without ``--approval`` they run a free preflight and write
a pending manifest (exit 5). With an approved manifest they repeat every identity and budget
check, consume the manifest by exclusive file creation and only then make paid requests.

* ``repo index``: source snapshot and AST index, then a manifest binding the exact missing
  embedding set and a conservative SIE reservation. Its approval transmits only that set.
* ``optimize --config --live``: cache-only. It refuses any missing embedding, reuses the M14
  dispatch and never builds images or generates embeddings.

Preparing the snapshot image needs its own preparation approval (``--image-approval``).
Authorizations live under the task's artifact directory, ``<artifacts>/custom/<id>``.
"""

from __future__ import annotations

import dataclasses
import json
import math
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from perfpilot.cli.approvals import authorize_preparation
from perfpilot.cli.codes import ExitCode, Refused
from perfpilot.cli.live import (
    LiveRuntime,
    ModelChoice,
    attach_combined,
    contract_inputs,
    credential_check,
    dispatch,
    image_states,
    manifest_rows,
    model_terms,
    require_images,
)
from perfpilot.cli.output import Reporter
from perfpilot.cli.settings import setting
from perfpilot.cli.tasks import custom_task, load_target
from perfpilot.evaluation.authorization import (
    CONTRACT_PROVIDERS,
    MAX_SEARCHES,
    PROVIDER_MODELS,
    SIE_REQUEST_CEILING,
    SIE_TOKEN_CEILING,
    SIE_USD_CEILING,
    CustomLiveAuthorization,
    IndexAuthorization,
    check_custom_authorization,
    check_index_authorization,
    consume_once,
    consumption_record,
    encode_reservation,
    load_custom_authorization,
    load_index_authorization,
    representation_aggregate,
    retrieval_reservation,
)
from perfpilot.execution.artifacts import observe_events

INDEX_ATTEMPTS = 2  # matches encode_reservation's two attempts per batch


def _target(config: Path, rt: LiveRuntime) -> Any:
    return load_target(config, rt.paths.artifacts, rt.paths.retrieval)


def _task_runtime(rt: LiveRuntime, target: Any) -> LiveRuntime:
    """The same runtime with artifacts scoped to the task, so manifests live beside it."""
    paths = dataclasses.replace(rt.paths, artifacts=target.spec.environment.artifact_dir)
    return dataclasses.replace(rt, paths=paths)


def _write_pending(root: Path, auth: Any) -> Path:
    path = root / "authorizations" / f"{auth.authorization_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        stream.write(auth.model_dump_json(indent=2) + "\n")
    return path


def _missing(index: Any, model_key: str, dimension: int) -> list[Any]:
    from perfpilot.retrieval.snapshot import digest

    return [
        c
        for c in index.chunks
        if not index.store.has_cached(digest([model_key, c.representation()]), model_key, dimension)
    ]


def _sie_key(rt: LiveRuntime) -> None:
    paths = rt.paths
    if not (
        setting("SUPERLINKED_API_KEY", paths.settings) or setting("SIE_API_KEY", paths.settings)
    ):
        raise Refused("Missing credentials for SIE indexing: SUPERLINKED_API_KEY")


# Indexing


async def index_preflight(
    config: Path, image_approval: Path | None, reporter: Reporter, rt: LiveRuntime, session: Any
) -> int:
    target = _target(config, rt)
    task, spec, retrieval = custom_task(target), target.spec, target.retrieval
    root = target.spec.environment.artifact_dir
    _sie_key(rt)
    reporter.note(
        "INDEX PREFLIGHT — no paid inference. Exports the source snapshot, builds the AST "
        "index and counts cached embeddings, then writes a transmission request.",
        style="bold magenta",
    )
    with reporter, observe_events(reporter.observe):
        status = await rt.image_status(spec, "snapshot", retrieval)
        try:
            basis = authorize_preparation(
                task, "snapshot", status, image_approval, rt.paths.artifacts
            )
        except Refused as error:
            raise Refused(
                str(error).replace("with --approval", "with --image-approval"), error.request
            ) from None
        await session.stage("image_check", "completed", reason=f"snapshot {basis}")
        metadata = await rt.metadata(rt.paths)
        await session.stage("sie_metadata", "completed", reason=metadata["embedding_revision"][:12])
        snapshot = await rt.snapshot(spec, retrieval)
        await session.stage("snapshot_export", "completed", files=len(snapshot.files))
        index = await rt.build_index(spec, retrieval, snapshot)
        try:
            await session.stage(
                "source_index", "completed", index_id=index.id[:16], chunks=len(index.chunks)
            )
            key, dimension = metadata["model_key"], metadata["dimension"]
            coverage = index.cache_coverage(key, dimension)
            status = await rt.image_status(spec, "snapshot", retrieval)
            ready = None
            if not coverage["cache_misses"]:
                ready = await index.link_from_cache(key, dimension)
            missing = _missing(index, key, dimension)
            representations = representation_aggregate(c.representation() for c in index.chunks)
            missing_hash = representation_aggregate(c.representation() for c in missing)
        finally:
            index.store.close()
    if ready is not None:
        reporter.section(
            "INDEX READY (cache only, no transmission needed)",
            [f"index {index.id[:16]}… · {ready.embedded}/{ready.chunks} embedded"],
        )
        reporter.result("repo index", ExitCode.OK, {"index_id": index.id, **coverage})
        return ExitCode.OK
    requests = math.ceil(coverage["cache_misses"] / retrieval.batch_size)
    tokens, usd = encode_reservation(coverage["conservative_input_tokens"], requests)
    sie = rt.sie_budget(rt.paths.retrieval)
    auth = IndexAuthorization(
        authorization_id=uuid.uuid4().hex,
        authorization_status="pending_operator_approval",
        task=target.id,
        repository=spec.repository,
        revision=spec.revision,
        config_sha256=target.config_sha256,
        spec_sha256=target.spec_sha256,
        original_image_id=target.image_id,
        snapshot_image_key=status["prepared_key"],
        snapshot_id=snapshot.id,
        snapshot_files=len(snapshot.files),
        source_bytes=sum(f.byte_count for f in snapshot.files),
        index_id=index.id,
        chunks=len(index.chunks),
        representation_hashes_sha256=representations,
        missing_embeddings=coverage["cache_misses"],
        missing_representations_sha256=missing_hash,
        sie_model_key=metadata["model_key"],
        embedding_model=metadata["embedding_model"],
        embedding_revision=metadata["embedding_revision"],
        conservative_input_tokens=coverage["conservative_input_tokens"],
        minimum_requests=requests,
        max_new_tokens=tokens,
        max_new_usd=round(usd + 0.000005, 6),
        max_new_requests=INDEX_ATTEMPTS * requests,
        sie_cumulative_usd=SIE_USD_CEILING,
        sie_token_limit=SIE_TOKEN_CEILING,
        sie_request_limit=SIE_REQUEST_CEILING,
        artifact_root=str(root),
        retrieval_store=str(rt.paths.retrieval.resolve()),
        prepared_at=datetime.now(UTC).isoformat(),
        basis={"cache": coverage, "sie_budget": sie, "snapshot_preparation": basis},
    )
    path = _write_pending(root, auth)
    reporter.section(
        "PROPOSED SOURCE TRANSMISSION (pending operator approval)", index_rows(auth, sie)
    )
    raise Refused(
        "Source transmission needs operator approval. Review the manifest, set "
        f'authorization_status to "approved", then run: perfpilot repo index --config {config} '
        f"--approval {path}",
        {"manifest": str(path), "authorization_id": auth.authorization_id},
    )


def index_rows(auth: IndexAuthorization, sie: dict[str, Any]) -> list[str]:
    return [
        f"task: {auth.task} · {auth.repository} @ {auth.revision[:12]}",
        f"snapshot: {auth.snapshot_files} files · {auth.source_bytes:,} bytes · "
        f"index {auth.index_id[:16]}… · {auth.chunks} chunks",
        f"new embeddings: {auth.missing_embeddings} of {auth.chunks} with "
        f"{auth.embedding_model} @ {auth.embedding_revision[:12]}",
        f"conservative input tokens: {auth.conservative_input_tokens:,} in at least "
        f"{auth.minimum_requests} request(s)",
        f"maximum new SIE charge: ${auth.max_new_usd:.6f} ({auth.max_new_tokens:,} tokens, "
        f"{auth.max_new_requests} requests, two attempts per batch); cumulative exposure now "
        f"${float(sie['settled_plus_reserved_usd']):.4f} of ${auth.sie_cumulative_usd:.2f}, "
        f"{int(sie['conservative_input_tokens']):,} of {auth.sie_token_limit:,} tokens, "
        f"{int(sie['http_attempts'])} of {auth.sie_request_limit} requests",
        "only the listed missing representations may be transmitted; consumed before sending",
    ]


def _index_search(
    rt: LiveRuntime, store: Any, auth: IndexAuthorization, sie: dict[str, Any]
) -> Any:
    from perfpilot.retrieval.sie import SIEProvider, credentials
    from perfpilot.schemas.retrieval import InferenceConfig

    url, key = credentials(rt.paths.settings)
    # Cumulative ceilings tightened to exactly this approval's reservation.
    config = InferenceConfig(
        ceiling_usd=min(
            auth.sie_cumulative_usd, float(sie["settled_plus_reserved_usd"]) + auth.max_new_usd
        ),
        token_limit=min(
            auth.sie_token_limit, int(sie["conservative_input_tokens"]) + auth.max_new_tokens
        ),
        request_limit=min(
            auth.sie_request_limit, int(sie["http_attempts"]) + auth.max_new_requests
        ),
        attempts=INDEX_ATTEMPTS,
    )
    attach_combined(store, rt.paths)
    return SIEProvider(store, url, key, config=config)


async def index_execute(
    config: Path, approval: Path, reporter: Reporter, rt: LiveRuntime, session: Any
) -> int:
    target = _target(config, rt)
    spec, retrieval = target.spec, target.retrieval
    root = target.spec.environment.artifact_dir
    try:
        auth = load_index_authorization(approval)
    except ValueError as error:
        raise Refused(f"Invalid index authorization: {str(error)[:400]}") from None
    _sie_key(rt)
    make_search = rt.extra.get("index_search", _index_search)
    status = await rt.image_status(spec, "snapshot", retrieval)
    try:
        index = rt.open_index(retrieval, auth.index_id)
    except ValueError:
        index = None
    search = None
    try:
        metadata = await rt.metadata(rt.paths)
        sie = rt.sie_budget(rt.paths.retrieval)
        coverage: dict[str, int] = {}
        missing: list[Any] = []
        hashes = ("", "")
        if index is not None:
            coverage = index.cache_coverage(metadata["model_key"], metadata["dimension"])
            missing = _missing(index, metadata["model_key"], metadata["dimension"])
            hashes = (
                representation_aggregate(c.representation() for c in index.chunks),
                representation_aggregate(c.representation() for c in missing),
            )
        failures = check_index_authorization(
            auth,
            target=target,
            snapshot_status=status,
            index=index,
            representation_hash=hashes[0],
            missing_hash=hashes[1],
            coverage=coverage,
            sie_model=metadata,
            sie_budget=sie,
            artifact_root=root,
        )
        if auth.retrieval_store != str(rt.paths.retrieval.resolve()):
            failures.append("retrieval store differs from the approved ledger")
        if failures:
            raise Refused("Index authorization refused: " + "; ".join(failures))
        search = make_search(rt, index.store, auth, sie)
        await search.preflight()
        if search.model_key != auth.sie_model_key:
            raise Refused("Index authorization refused: SIE model contract changed")
        try:
            consume_once(
                auth.consumption_path(root),
                {
                    "authorization_id": auth.authorization_id,
                    "task": auth.task,
                    "status": "consumed_before_transmission",
                    "consumed_at": datetime.now(UTC).isoformat(),
                    "pre_transmission_sie_budget": sie,
                    "max_new_usd": auth.max_new_usd,
                    "max_new_tokens": auth.max_new_tokens,
                },
            )
        except FileExistsError:
            raise Refused("Index authorization refused: already consumed") from None
        reporter.note(
            f"PAID SIE INDEXING — {auth.missing_embeddings} approved representations, at most "
            f"${auth.max_new_usd:.6f}.",
            style="bold magenta",
        )
        outcome_path = auth.consumption_path(root).with_name(
            f"{auth.authorization_id}.outcome.json"
        )
        with reporter, observe_events(reporter.observe):
            await session.stage("index_embedding", "started", reason=auth.authorization_id)
            search.approve([c.representation() for c in missing], [])
            try:
                manifest = await index.embed(search)
            except BaseException as error:
                # Record the consumed attempt; reservations stay in the ledger as recorded.
                with outcome_path.open("x") as stream:
                    json.dump(
                        {
                            "authorization_id": auth.authorization_id,
                            "index_id": index.id,
                            "state": "failed",
                            "error_type": type(error).__name__,
                            "sie_before": sie,
                            "sie_after": rt.sie_budget(rt.paths.retrieval),
                        },
                        stream,
                        indent=2,
                        default=str,
                    )
                await session.stage("index_embedding", "failed", reason=type(error).__name__)
                raise
            await session.stage(
                "index_embedding",
                "completed" if manifest.state == "ready" else "failed",
                reason=manifest.state,
                chunks=manifest.embedded,
            )
        after = rt.sie_budget(rt.paths.retrieval)
        final = index.cache_coverage(metadata["model_key"], metadata["dimension"])
        ready = manifest.state == "ready" and manifest.embedded == manifest.chunks
        outcome = {
            "authorization_id": auth.authorization_id,
            "index_id": index.id,
            "state": manifest.state,
            "embedded": manifest.embedded,
            "chunks": manifest.chunks,
            "cache_misses_after": final["cache_misses"],
            "error": manifest.error,
            "sie_before": sie,
            "sie_after": after,
        }
        with outcome_path.open("x") as stream:
            json.dump(outcome, stream, indent=2, default=str)
        reporter.section(
            "INDEX OUTCOME",
            [
                f"state {manifest.state} · {manifest.embedded}/{manifest.chunks} embedded · "
                f"{final['cache_misses']} still missing",
                f"SIE exposure ${float(sie['settled_plus_reserved_usd']):.6f} → "
                f"${float(after['settled_plus_reserved_usd']):.6f} · "
                f"{after['unknown_charges']} unresolved reservation(s)",
            ],
        )
        code = ExitCode.OK if ready and not final["cache_misses"] else ExitCode.INFRASTRUCTURE
        reporter.result("repo index", code, outcome)
        return code
    finally:
        if search is not None and hasattr(search, "close"):
            await search.close()
        if index is not None:
            index.store.close()


# Live optimization (cache only)


def custom_rows(auth: CustomLiveAuthorization) -> list[str]:
    return [
        f"config sha256 {auth.config_sha256[:16]}… · spec sha256 {auth.spec_sha256[:16]}…",
        f"image {auth.image_reference} = {auth.original_image_id[:19]}… · retrieval roots "
        + ", ".join(auth.retrieval_roots),
    ]


async def live_preflight(
    config: Path,
    provider: str,
    reporter: Reporter,
    rt: LiveRuntime,
    session: Any,
    choice: ModelChoice | None = None,
) -> int:
    target = _target(config, rt)
    rt = _task_runtime(rt, target)
    spec, retrieval, paths = target.spec, target.retrieval, rt.paths
    choice = choice or ModelChoice(provider)
    if provider not in PROVIDER_MODELS and provider not in CONTRACT_PROVIDERS:
        raise Refused(f"Unknown provider {provider!r}")
    missing = credential_check(paths, provider)
    if missing:
        raise Refused("Missing credentials for live execution: " + ", ".join(missing))
    reporter.note(
        "CUSTOM LIVE PREFLIGHT — no paid inference. Checks prepared images, SIE model "
        "metadata, the source snapshot and cache-only coverage, then writes a request.",
        style="bold magenta",
    )
    with reporter, observe_events(reporter.observe):
        states = await image_states(spec, retrieval, rt, ("verify", "profile", "snapshot"))
        require_images(states)
        await session.stage("image_check", "completed", reason="verify, profile, snapshot present")
        metadata = await rt.metadata(paths)
        snapshot = await rt.snapshot(spec, retrieval)
        await session.stage("snapshot_export", "completed", files=len(snapshot.files))
        index = await rt.build_index(spec, retrieval, snapshot)
        try:
            coverage = index.cache_coverage(metadata["model_key"], metadata["dimension"])
            if coverage["cache_misses"]:
                raise Refused(
                    f"Custom live preflight refused: {coverage['cache_misses']} of "
                    f"{coverage['chunks']} embeddings are not cached. Run `perfpilot repo index "
                    f"--config {config}` and approve its transmission first."
                )
            manifest = await index.link_from_cache(metadata["model_key"], metadata["dimension"])
            await session.stage("cache_link", "completed", reason=manifest.state)
            representation_hash = representation_aggregate(c.representation() for c in index.chunks)
        finally:
            index.store.close()
    sie = rt.sie_budget(paths.retrieval)
    llm = rt.llm_exposure(paths.ledger)
    # Cumulative SIE limits tightened to this run's reservation, so the client enforces the
    # per-run maximum directly; existing exposure and unresolved reservations still count.
    search_tokens, search_usd = retrieval_reservation(MAX_SEARCHES)
    sie_usd = min(
        SIE_USD_CEILING,
        math.ceil((float(sie["settled_plus_reserved_usd"]) + search_usd) * 1e6) / 1e6,
    )
    sie_tokens = min(SIE_TOKEN_CEILING, int(sie["conservative_input_tokens"]) + search_tokens)
    sie_requests = min(SIE_REQUEST_CEILING, int(sie["http_attempts"]) + 2 * MAX_SEARCHES * 3)
    terms = await model_terms(choice, rt, sie)
    auth = CustomLiveAuthorization(
        authorization_id=uuid.uuid4().hex,
        authorization_status="pending_operator_approval",
        task=target.id,
        repository=spec.repository,
        revision=spec.revision,
        workload_sha256=target.workload_sha256,
        original_image_id=target.image_id,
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
        sie_cumulative_usd=sie_usd,
        sie_token_limit=sie_tokens,
        sie_request_limit=sie_requests,
        artifact_root=str(paths.artifacts),
        retrieval_store=str(paths.retrieval.resolve()),
        prepared_at=datetime.now(UTC).isoformat(),
        basis={"cache": coverage, "sie_budget": sie, "llm_exposure_usd": llm},
        config_sha256=target.config_sha256,
        spec_sha256=target.spec_sha256,
        image_reference=target.image_reference,
        retrieval_roots=list(retrieval.source_roots),
        **terms,
    )
    path = _write_pending(paths.artifacts, auth)
    reporter.section(
        "PROPOSED CUSTOM LIVE AUTHORIZATION (pending operator approval)",
        manifest_rows(auth, sie, llm) + custom_rows(auth),
    )
    raise Refused(
        "Live execution needs operator approval. Review the manifest, set "
        f'authorization_status to "approved", then run: perfpilot optimize --config {config} '
        f"--live --approval {path}",
        {"manifest": str(path), "authorization_id": auth.authorization_id},
    )


async def live_execute(
    config: Path, approval: Path, reporter: Reporter, rt: LiveRuntime, session: Any
) -> int:
    target = _target(config, rt)
    rt = _task_runtime(rt, target)
    spec, retrieval, paths = target.spec, target.retrieval, rt.paths
    try:
        auth = load_custom_authorization(approval)
    except ValueError as error:
        raise Refused(f"Invalid authorization manifest: {str(error)[:400]}") from None
    missing = credential_check(paths, auth.provider)
    if missing:
        raise Refused("Missing credentials for live execution: " + ", ".join(missing))
    states = await image_states(spec, retrieval, rt, ("verify", "profile"))
    try:
        index = rt.open_index(retrieval, auth.index_id)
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
        failures = check_custom_authorization(
            auth,
            target=target,
            image_status=states,
            index=index,
            representation_hash=representation_hash,
            sie_model=metadata,
            sie_budget=sie,
            llm_exposure_usd=llm,
            artifact_root=paths.artifacts,
            **await contract_inputs(auth, rt),
        )
        if auth.retrieval_store != str(paths.retrieval.resolve()):
            failures.append("retrieval store differs from the approved ledger")
        if index is not None and not failures:
            coverage = index.cache_coverage(metadata["model_key"], metadata["dimension"])
            if coverage["cache_misses"]:
                failures.append(f"{coverage['cache_misses']} embeddings are not cached")
        if failures:
            raise Refused("Custom live authorization refused: " + "; ".join(failures))
        search = rt.make_search(index, paths, auth)
        await search.preflight()
        if search.model_key != auth.sie_model_key:
            raise Refused("Custom live authorization refused: SIE model contract changed")
        model = rt.make_model(auth, paths)
        try:
            consume_once(
                auth.consumption_path(paths.artifacts),
                consumption_record(auth, sie_budget=sie, llm_exposure_usd=llm),
            )
        except FileExistsError:
            raise Refused("Custom live authorization refused: already consumed") from None
        code = await dispatch(spec, index, auth, search, model, sie, llm, reporter, rt, session)
        policy = target.config.verification.differential_policy
        if code == ExitCode.OK and (policy != "off" or target.config.differential is not None):
            from perfpilot.differential.gate import run_post_confirmation_differential

            outcome_path = auth.consumption_path(paths.artifacts).with_name(
                f"{auth.authorization_id}.outcome.json"
            )
            if outcome_path.is_file() and not outcome_path.is_symlink():
                outcome = json.loads(outcome_path.read_text(encoding="utf-8"))
                run_id = outcome.get("run_id")
                if isinstance(run_id, str) and run_id:
                    decision = run_post_confirmation_differential(
                        target,
                        run_id,
                        runner_factory=rt.extra.get("differential_runner"),
                    )
                    if decision is not None:
                        reporter.section(
                            "DIFFERENTIAL VERIFICATION",
                            [
                                f"policy: {decision.policy} · "
                                f"verdict: {decision.effective_verdict}",
                                f"confirmation level: {decision.confirmation_level} · "
                                f"export allowed: {'yes' if decision.export_allowed else 'no'}",
                                f"reason: {decision.reason}",
                            ],
                        )
                        if policy == "required" and not decision.export_allowed:
                            return ExitCode.NOT_ACCEPTED
        return code
    finally:
        if model is not None and hasattr(model, "close"):
            await model.close()
        if search is not None and hasattr(search, "close"):
            await search.close()
        if index is not None:
            index.store.close()


async def run(
    command: str,
    config: Path,
    approval: Path | None,
    reporter: Reporter,
    rt: LiveRuntime,
    *,
    provider: str = "gemini",
    image_approval: Path | None = None,
    choice: ModelChoice | None = None,
) -> int:
    """Single entry point for both flows; the unit-test guard wraps this function."""
    from perfpilot.cli.execute import Session

    session = Session(rt.paths.artifacts)
    if command == "index":
        if approval is None:
            return await index_preflight(config, image_approval, reporter, rt, session)
        return await index_execute(config, approval, reporter, rt, session)
    if approval is None:
        return await live_preflight(config, provider, reporter, rt, session, choice)
    return await live_execute(config, approval, reporter, rt, session)
