"""`perfpilot models smoke`: thin CLI over the M18 compatibility smoke engine.

Without --approval: free catalog and ledger checks, then a pending single-use manifest.
With --approval: every check again, consumption before the first paid request, then the
synthetic smoke through the real Superlinked adapter, with sanitized evidence on disk.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from perfpilot.cli.codes import ExitCode, Refused
from perfpilot.cli.output import Reporter
from perfpilot.cli.settings import Paths, resolve_paths
from perfpilot.evaluation.authorization import (
    SUPERLINKED_COMBINED_CEILING,
    consume_once,
    llm_exposure,
    llm_exposure_by_provider,
    sie_budget_readonly,
)


def _make_provider(paths: Paths, auth: Any) -> Any:
    from perfpilot.agents.superlinked_provider import SuperlinkedProvider
    from perfpilot.cli.live import _superlinked_key, combined_ceiling

    def make(contract: Any, run_usd: float) -> Any:
        return SuperlinkedProvider(
            _superlinked_key(paths),
            contract,
            combined=combined_ceiling(paths, auth.superlinked_combined_usd),
            ledger=paths.ledger,
            run_limit=run_usd,
            cumulative_limit=auth.llm_cumulative_usd,
        )

    return make


async def _catalog(paths: Paths, model: str) -> dict[str, Any] | None:
    from perfpilot.cli.live import _model_catalog

    return await _model_catalog(paths, model)


@dataclass
class SmokeRuntime:
    """External effects of the smoke; unit tests substitute fakes for each."""

    paths: Paths = field(default_factory=resolve_paths)
    model_catalog: Any = _catalog
    make_provider: Any = _make_provider
    llm_exposure: Any = llm_exposure
    provider_exposure: Any = llm_exposure_by_provider
    sie_budget: Any = sie_budget_readonly

    @property
    def root(self) -> Path:
        return self.paths.artifacts / "smoke"

    def combined_exposure(self) -> float:
        sie = float(self.sie_budget(self.paths.retrieval)["settled_plus_reserved_usd"])
        return sie + float(self.provider_exposure(self.paths.ledger, "superlinked"))


async def prepare(
    contracts: list[Path], reporter: Reporter, rt: SmokeRuntime, mode: str = "full"
) -> int:
    from perfpilot.agents.model_contract import catalog_failures, load_contract
    from perfpilot.evaluation.smoke import build_authorization

    if not contracts:
        raise Refused("models smoke needs at least one --model-contract")
    loaded = []
    for path in contracts:
        try:
            contract = load_contract(path)
        except ValueError as error:
            raise Refused(f"Invalid model contract {path}: {str(error)[:300]}") from None
        failures = catalog_failures(contract, await rt.model_catalog(rt.paths, contract.model))
        if failures:
            raise Refused(f"Model contract {path} refused: " + "; ".join(failures))
        loaded.append(contract)
    llm = float(rt.llm_exposure(rt.paths.ledger))
    combined = rt.combined_exposure()
    try:
        auth = build_authorization(
            loaded,
            artifact_root=rt.root,
            ledger=rt.paths.ledger,
            retrieval_store=rt.paths.retrieval,
            llm_exposure_usd=llm,
            combined_ceiling=SUPERLINKED_COMBINED_CEILING,
            basis={"llm_exposure_usd": llm, "combined_superlinked_exposure_usd": combined},
            mode=mode if mode in {"candidate", "m19_investigation"} else "full",  # type: ignore[arg-type]
        )
    except ValueError as error:
        raise Refused(str(error)) from None
    if combined + auth.total_usd > auth.superlinked_combined_usd:
        raise Refused("combined Superlinked reservation cannot fit the combined ceiling")
    path = rt.root / "authorizations" / f"{auth.authorization_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        stream.write(auth.model_dump_json(indent=2) + "\n")
    reporter.section(
        "PROPOSED MODEL SMOKE AUTHORIZATION (pending operator approval)",
        [
            f"{m.contract.model}: reasoning {m.contract.reasoning_label}, output ≤ "
            f"{m.contract.max_output_tokens:,}, {m.contract.price_basis} "
            f"${m.contract.input_usd_per_million}/${m.contract.output_usd_per_million} per 1M, "
            f"cap ${m.run_usd:.2f}"
            for m in auth.models
        ]
        + [
            f"total smoke cap ${auth.total_usd:.2f}; LLM cumulative ceiling "
            f"${auth.llm_cumulative_usd:.6f} (exposure ${llm:.6f}); combined Superlinked "
            f"exposure ${combined:.6f} of ${auth.superlinked_combined_usd:.2f}",
            f"{auth.mode} smoke · synthetic scenario {auth.scenario_sha256[:16]}… "
            "(no repository source)",
        ],
    )
    raise Refused(
        "Model smoke needs operator approval. Review the manifest, set authorization_status "
        f'to "approved", then run: perfpilot models smoke --approval {path}',
        {"manifest": str(path), "authorization_id": auth.authorization_id},
    )


async def execute(approval: Path, reporter: Reporter, rt: SmokeRuntime) -> int:
    from perfpilot.evaluation.smoke import (
        SmokeAuthorization,
        check_smoke,
        evidence_document,
        run_smoke,
    )

    try:
        auth = SmokeAuthorization.model_validate_json(approval.read_text())
    except (OSError, ValueError) as error:
        raise Refused(f"Invalid smoke authorization: {str(error)[:400]}") from None
    catalog = {
        m.contract.model: await rt.model_catalog(rt.paths, m.contract.model) for m in auth.models
    }
    llm = float(rt.llm_exposure(rt.paths.ledger))
    combined = rt.combined_exposure()
    failures = check_smoke(
        auth,
        catalog=catalog,
        artifact_root=rt.root,
        ledger=rt.paths.ledger,
        retrieval_store=rt.paths.retrieval,
        llm_exposure_usd=llm,
        combined_exposure_usd=combined,
    )
    if failures:
        raise Refused("Model smoke authorization refused: " + "; ".join(failures))
    factory = rt.make_provider(rt.paths, auth)
    try:
        consume_once(
            auth.consumption_path(rt.root),
            {
                "authorization_id": auth.authorization_id,
                "consumed_at_llm_exposure_usd": llm,
                "consumed_at_combined_exposure_usd": combined,
            },
        )
    except FileExistsError:
        raise Refused("Model smoke authorization refused: already consumed") from None

    async def progress(record: dict[str, Any]) -> None:
        reporter.note(f"{record['model']}: {record['status']} ({record['requests']} requests)")

    records = await run_smoke(auth, factory, progress)
    document = evidence_document(auth, records)
    out = rt.root / auth.authorization_id / "evidence.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(document, indent=2, default=str) + "\n")
    reporter.section(
        "MODEL SMOKE RESULTS",
        [
            f"{r['model']}: {r['status']} · {r['requests']} requests · actual "
            f"${r['actual_usd']:.6f} ({r['billed_requests']} billed, {r['unresolved']} "
            f"unresolved) · contract price ${r['contract_price_usd']:.6f} · max latency "
            f"{r['max_latency_seconds']}s · {r['output_tokens']:,} output tokens · patch "
            f"{'valid' if r['patch_valid'] else 'not valid'}" + (" · STOPPED" if r["stop"] else "")
            for r in document["summary"]
        ],
    )
    passed = all(
        r["status"] == "completed"
        and (
            r["investigation_valid"]
            if auth.mode == "m19_investigation"
            else auth.mode == "full" or r["patch_valid"]
        )
        for r in document["summary"]
    )
    code = ExitCode.OK if passed else ExitCode.INCONCLUSIVE
    reporter.result("models smoke", code, {"evidence": str(out), "summary": document["summary"]})
    return code


async def smoke(
    contracts: list[Path],
    approval: Path | None,
    reporter: Reporter,
    rt: SmokeRuntime,
    candidate_only: bool = False,
    m19_investigation: bool = False,
) -> int:
    if candidate_only and m19_investigation:
        raise Refused("Choose --candidate-only or --m19-investigation, not both")
    if approval is None:
        mode = (
            "candidate" if candidate_only else "m19_investigation" if m19_investigation else "full"
        )
        return await prepare(contracts, reporter, rt, mode)
    if contracts or candidate_only or m19_investigation:
        raise Refused(
            "--model-contract, --candidate-only and --m19-investigation apply only to a new "
            "smoke preflight"
        )
    return await execute(approval, reporter, rt)
