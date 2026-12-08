"""M18 contract-provider manifests on the M14 and M15 live paths. The catalog, ledgers, SIE and
model are fakes; no network request or paid call is possible."""

import json
from pathlib import Path

import pytest
from test_cli_custom_live import Custom
from test_cli_custom_live import approve as approve_custom
from test_cli_live import TASK, Harness
from test_superlinked_provider import contract, entry

from perfpilot.cli.codes import ExitCode
from perfpilot.evaluation.authorization import LiveAuthorization, load_custom_authorization


def write_contract(tmp_path, **changes):
    path = tmp_path / "contract.json"
    path.write_text(contract(**changes).model_dump_json())
    return path


def with_catalog(harness, catalog=None, exposure=0.0):
    harness.catalog = entry() if catalog is None else catalog
    harness.exposure = exposure

    async def model_catalog(paths, model):
        harness.calls.append(("catalog", model))
        return harness.catalog

    harness.rt.model_catalog = model_catalog
    harness.rt.provider_exposure = lambda ledger, provider: harness.exposure
    return harness


def live(harness, capsys, *extra):
    code = harness.main(["optimize", "--task", TASK, "--live", *extra, "--json"])
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]
    return code, lines[-1]["result"]


def superlinked_preflight(tmp_path, capsys, *extra, harness=None):
    harness = harness or with_catalog(Harness(tmp_path))
    path = write_contract(tmp_path)
    code, out = live(
        harness, capsys, "--provider", "superlinked", "--model-contract", str(path), *extra
    )
    return harness, code, out


def test_preflight_binds_the_contract_into_a_pending_manifest(tmp_path, capsys):
    harness, code, out = superlinked_preflight(tmp_path, capsys, "--llm-run-usd", "3")
    assert code == ExitCode.REFUSED, out
    manifest = Path(out["approval_request"]["manifest"])
    auth = LiveAuthorization.model_validate_json(manifest.read_text())
    assert auth.provider == "superlinked" and auth.model == contract().model
    assert auth.reasoning == "high" and auth.model_contract == contract()
    assert auth.llm_run_usd == 3 and auth.superlinked_combined_usd == 20
    assert harness.paid() == [] and ("catalog", contract().model) in harness.calls
    assert "k-sie-test" not in manifest.read_text()


def test_approved_contract_manifest_dispatches_once(tmp_path, capsys):
    harness, _, out = superlinked_preflight(tmp_path, capsys)
    manifest = out["approval_request"]["manifest"]
    harness.approve(manifest)
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.OK, lines[-1]
    assert [c for c in harness.calls if c[0] == "make_model"] == [("make_model", "superlinked")]
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED and "already consumed" in lines[-1]["result"]["error"]


def test_catalog_drift_after_approval_refuses_before_any_paid_client(tmp_path, capsys):
    harness, _, out = superlinked_preflight(tmp_path, capsys)
    manifest = out["approval_request"]["manifest"]
    harness.approve(manifest)
    harness.catalog = entry(revision="changed")
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED
    assert "catalog contract changed" in lines[-1]["result"]["error"]
    assert harness.paid() == []


def test_edited_contract_in_an_approved_manifest_is_refused(tmp_path, capsys):
    harness, _, out = superlinked_preflight(tmp_path, capsys)
    manifest = Path(out["approval_request"]["manifest"])
    data = json.loads(manifest.read_text())
    # Prices are operator-declared (the catalog publishes none), so a price edit is the
    # operator's authority; an under-priced request stops at runtime when the debited charge
    # exceeds its reservation (test_charge_above_the_reservation_stops_live_work).
    data["model_contract"]["reasoning_effort"] = "max"
    harness.approve(manifest, model_contract=data["model_contract"])
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED and "Invalid authorization" in lines[-1]["result"]["error"]


def test_combined_superlinked_ceiling_refuses_new_requests(tmp_path, capsys):
    harness = with_catalog(Harness(tmp_path), exposure=17.5)
    harness, code, out = superlinked_preflight(tmp_path, capsys, harness=harness)
    assert code == ExitCode.REFUSED
    assert "combined Superlinked reservation" in out["error"] and harness.paid() == []


def test_combined_ceiling_is_rechecked_at_execution(tmp_path, capsys):
    harness, _, out = superlinked_preflight(tmp_path, capsys)
    manifest = out["approval_request"]["manifest"]
    harness.approve(manifest)
    harness.exposure = 18.0
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED and harness.paid() == []
    assert "combined Superlinked reservation" in lines[-1]["result"]["error"]


@pytest.mark.parametrize(
    ("catalog", "message"),
    [
        ({}, "not in the authenticated catalog"),
        (entry(capabilities={"tools": True, "grammar": []}), "json_schema"),
    ],
)
def test_preflight_refuses_unusable_catalog_entries(tmp_path, capsys, catalog, message):
    harness = with_catalog(Harness(tmp_path), catalog=catalog or None)
    if not catalog:
        harness.catalog = None
    _, code, out = superlinked_preflight(tmp_path, capsys, harness=harness)
    assert code == ExitCode.REFUSED and message in out["error"]


def test_usage_errors_for_contract_flags(tmp_path, capsys):
    harness = with_catalog(Harness(tmp_path))
    code, out = live(harness, capsys, "--provider", "superlinked")
    assert code == ExitCode.REFUSED and "--model-contract" in out["error"]
    path = write_contract(tmp_path)
    code, out = live(harness, capsys, "--provider", "openai", "--model-contract", str(path))
    assert code == ExitCode.REFUSED and "only to --provider superlinked" in out["error"]
    code, out = live(harness, capsys, "--provider", "openai", "--llm-run-usd", "11")
    assert code == ExitCode.REFUSED and "at most $10.00" in out["error"]
    code, out = live(
        harness, capsys, "--approval", str(tmp_path / "a.json"), "--model-contract", str(path)
    )
    assert code == ExitCode.USAGE
    assert harness.paid() == []


def test_existing_openai_manifests_remain_valid_and_cannot_carry_a_contract(tmp_path, capsys):
    harness = Harness(tmp_path)
    code, out = harness.prepare(capsys)
    manifest = Path(out["approval_request"]["manifest"])
    data = json.loads(manifest.read_text())
    for key in ("model_contract", "superlinked_combined_usd"):
        data.pop(key, None)
    auth = LiveAuthorization.model_validate(data)
    assert auth.provider == "openai" and auth.reasoning == "medium"
    with pytest.raises(ValueError, match="contract providers"):
        LiveAuthorization.model_validate(
            {**data, "model_contract": contract().model_dump(), "superlinked_combined_usd": 20}
        )
    with pytest.raises(ValueError):
        LiveAuthorization.model_validate({**data, "reasoning": "high"})
    with pytest.raises(ValueError, match="require a model contract"):
        LiveAuthorization.model_validate({**data, "provider": "superlinked"})


def test_custom_preflight_writes_and_executes_a_contract_manifest(tmp_path, capsys):
    h = with_catalog(Custom(tmp_path))
    path = write_contract(tmp_path)
    code, out = h.live(capsys, "--provider", "superlinked", "--model-contract", str(path))
    assert code == ExitCode.REFUSED, out
    manifest = Path(out["approval_request"]["manifest"])
    auth = load_custom_authorization(manifest)
    assert auth.provider == "superlinked" and auth.model_contract == contract()
    approve_custom(manifest)
    code, result = h.live(capsys, "--approval", str(manifest))
    assert code == ExitCode.OK, result
    assert [c for c in h.calls if c[0] == "make_model"] == [("make_model", "superlinked")]


def test_new_manifests_require_a_fresh_baseline(tmp_path, capsys):
    harness, _, out = superlinked_preflight(tmp_path, capsys)
    manifest = Path(out["approval_request"]["manifest"])
    data = json.loads(manifest.read_text())
    assert data["fresh_baseline"] is True
    with pytest.raises(ValueError, match="fresh baseline"):
        LiveAuthorization.model_validate({**data, "fresh_baseline": False})
    (tmp_path / "openai").mkdir()
    openai = Harness(tmp_path / "openai")
    _, out = openai.prepare(capsys)
    assert json.loads(Path(out["approval_request"]["manifest"]).read_text())["fresh_baseline"]


def test_approved_contract_run_requests_a_fresh_baseline(tmp_path, capsys, monkeypatch):
    from perfpilot.cli import live as live_module

    configs = []

    async def run_optimization(spec, index, model, config, retrieval, live_approved):
        configs.append(config.fresh_baseline)
        raise RuntimeError("stop after configuration")

    monkeypatch.setattr("perfpilot.agents.workflow.run_optimization", run_optimization)
    harness, _, out = superlinked_preflight(tmp_path, capsys)
    auth = LiveAuthorization.model_validate_json(
        Path(out["approval_request"]["manifest"]).read_text()
    )
    with pytest.raises(RuntimeError):
        import asyncio

        asyncio.run(live_module._run(None, None, None, None, auth))
    assert configs == [True]


def test_real_model_factory_guards_both_ledgers(tmp_path, capsys):
    from perfpilot.cli import live as live_module

    harness, _, out = superlinked_preflight(tmp_path, capsys)
    auth = LiveAuthorization.model_validate_json(
        Path(out["approval_request"]["manifest"]).read_text()
    )
    model = live_module._make_model(auth, harness.paths)  # constructs a client; sends nothing
    try:
        assert model.combined.ceiling_usd == auth.superlinked_combined_usd
        assert model.combined.llm_ledger == harness.paths.ledger
        assert model.combined.sie_store == harness.paths.retrieval / "index.sqlite"
        assert model.run_limit == auth.llm_run_usd
    finally:
        model.db.close()

    class Store:
        root = harness.paths.retrieval
        admission = None

    store = Store()
    live_module.attach_combined(store, harness.paths, 7.5)
    assert store.admission.ceiling_usd == 7.5
    store.root = tmp_path / "elsewhere"
    with pytest.raises(Exception, match="SIE store differs"):
        live_module.attach_combined(store, harness.paths)
