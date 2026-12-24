"""M23 parent authorization and orchestration, with a fake CLI that writes real child manifests.

The tabulate configuration (an existing prepared repository) is copied into a temporary root.
No Docker, provider or network call is made.
"""

import asyncio
import json
import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from perfpilot.api.app import create_app as create_public_app
from perfpilot.cli.settings import resolve_paths
from perfpilot.evaluation.authorization import (
    CustomLiveAuthorization,
    IndexAuthorization,
    consume_once,
)
from perfpilot.studio import manifests, oneclick, orchestrate, parent, reports, repositories

ROOT = Path(__file__).resolve().parents[2]
SYMPY = json.loads(
    (ROOT / "docs/milestones/M19-evidence/stage1-a37e969c/authorization.json").read_text()
)
INDEX = "1" * 64
KEYS = {"verify": "a" * 64, "profile": "b" * 64, "snapshot": "c" * 64}
RUN = "d" * 32


def make_root(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "root"
    shutil.copytree(ROOT / "examples/custom/tabulate", root / "examples/custom/tabulate")
    shutil.copytree(ROOT / "examples/models", root / "examples/models")
    return root, root / "artifacts/cli"


def request(**overrides):
    values = dict(
        provider="superlinked",
        contract_id="deepseek-v4.1-flash-high",
        policy="m19",
        indexing_usd=0.50,
        inference_usd=2.00,
        combined_usd=2.50,
        deadline_minutes=120,
        dockerfile=None,
        workload=None,
        config=None,
    )
    return SimpleNamespace(**{**values, **overrides})


class FakeCLI:
    """Behaves like the CLI for the commands the orchestrator runs, writing schema-valid child
    manifests with identities taken from the real target (or deliberately wrong ones)."""

    def __init__(self, root, artifacts, **options):
        self.root, self.artifacts, self.options = root, artifacts, options
        self.target = repositories.load_target(root, artifacts, "tabulate")
        self.calls: list[tuple[str, list[str]]] = []
        self.cancelled = False
        self.index_ready = options.get("index_ready", False)

    def cancel(self):
        self.cancelled = True

    @property
    def folder(self):
        return Path(self.target.spec.environment.artifact_dir) / "authorizations"

    def write(self, data):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{data['authorization_id']}.json").write_text(json.dumps(data))
        return data["authorization_id"]

    def index_manifest(self):
        t = self.target
        data = {
            "kind": "perfpilot_index_authorization",
            "authorization_id": "e" * 31 + "1",
            "authorization_status": "pending_operator_approval",
            "task": t.id,
            "repository": t.spec.repository,
            "revision": t.spec.revision,
            "config_sha256": t.config_sha256,
            "spec_sha256": t.spec_sha256,
            "original_image_id": t.image_id,
            "snapshot_image_key": KEYS["snapshot"],
            "snapshot_id": "2" * 64,
            "snapshot_files": 4,
            "source_bytes": 9000,
            "index_id": INDEX,
            "chunks": 40,
            "representation_hashes_sha256": "3" * 64,
            "missing_embeddings": 5,
            "missing_representations_sha256": "4" * 64,
            "sie_model_key": "5" * 64,
            "embedding_model": "m",
            "embedding_revision": "r",
            "conservative_input_tokens": 9000,
            "minimum_requests": 1,
            "max_new_tokens": 20000,
            "max_new_usd": self.options.get("index_usd", 0.0123),
            "max_new_requests": 2,
            "sie_cumulative_usd": 5.0,
            "sie_token_limit": 90_000_000,
            "sie_request_limit": 9000,
            "artifact_root": str(t.spec.environment.artifact_dir),
            "retrieval_store": str(
                resolve_paths(self.root, None, self.artifacts).retrieval.resolve()
            ),
            "prepared_at": "2026-12-12T00:00:00+00:00",
        }
        data.update(self.options.get("index_override", {}))
        IndexAuthorization.model_validate(data)
        return self.write(data)

    def live_manifest(self, argv):
        from perfpilot.agents.model_contract import load_contract

        t = self.target
        contract = load_contract(Path(argv[argv.index("--model-contract") + 1]))
        keep = (
            "snapshot_id",
            "chunks",
            "representation_hashes_sha256",
            "sie_model_key",
            "embedding_model",
            "embedding_revision",
            "reranking_model",
            "reranking_revision",
            "max_model_requests",
            "max_searches",
            "llm_cumulative_usd",
            "sie_cumulative_usd",
            "sie_token_limit",
            "sie_request_limit",
        )
        data = {
            **{k: SYMPY[k] for k in keep},
            "kind": "perfpilot_custom_live_authorization",
            "authorization_id": "f" * 31 + "2",
            "authorization_status": "pending_operator_approval",
            "task": t.id,
            "repository": t.spec.repository,
            "revision": t.spec.revision,
            "workload_sha256": t.workload_sha256,
            "original_image_id": t.image_id,
            "prepared_images": {"verify": KEYS["verify"], "profile": KEYS["profile"]},
            "index_id": INDEX,
            "provider": "superlinked",
            "model": contract.model,
            "reasoning": contract.reasoning_label,
            "model_contract": contract.model_dump(mode="json"),
            "superlinked_combined_usd": 20.0,
            "fresh_baseline": True,
            "investigation_policy": argv[argv.index("--investigation-policy") + 1],
            "llm_run_usd": float(argv[argv.index("--llm-run-usd") + 1]),
            "config_sha256": t.config_sha256,
            "spec_sha256": t.spec_sha256,
            "image_reference": t.image_reference,
            "retrieval_roots": list(t.retrieval.source_roots),
            "artifact_root": str(t.spec.environment.artifact_dir),
            "retrieval_store": str(
                resolve_paths(self.root, None, self.artifacts).retrieval.resolve()
            ),
            "prepared_at": "2026-12-12T00:00:00+00:00",
        }
        data.update(self.options.get("live_override", {}))
        CustomLiveAuthorization.model_validate(data)
        return self.write(data)

    def consume(self, argv):
        path = Path(argv[argv.index("--approval") + 1])
        auth_id = path.stem
        consume_once(
            path.with_name(f"{auth_id}.consumed.json"), {"status": "consumed_before_dispatch"}
        )

    def run(self, argv, stage, deadline):
        self.calls.append((stage, list(argv)))
        if self.cancelled:
            raise orchestrate.Cancelled("cancelled")
        hook = self.options.get(f"on_{stage}")
        args = argv[3:]
        line = lambda code, **r: (code, {"exit_code": code, "result": r})  # noqa: E731
        if args[:2] == ["repo", "prepare"]:
            if self.options.get("derived_fails"):
                return line(6, error="derived image build failed")
            return line(0, prepared=["verify"])
        if args[:2] == ["repo", "check"]:
            if self.options.get("check_fails"):
                return line(
                    5, error="check failed", approval_request={"problems": ["Image x is absent"]}
                )
            return line(0, config_sha256=self.target.config_sha256, problems=[])
        if args[:2] == ["repo", "index"] and "--approval" not in args:
            if self.index_ready:
                return line(0, index_id=INDEX, chunks=40, cache_hits=40, cache_misses=0)
            return line(
                5,
                error="needs approval",
                approval_request={"authorization_id": self.index_manifest()},
            )
        if args[:2] == ["repo", "index"]:
            self.consume(args)
            if self.options.get("paid_index_fails"):
                return line(6, error="SIE indexing request failed")
            self.index_ready = True
            return line(0, index_id=INDEX, state="ready")
        if args[0] == "optimize" and "--approval" not in args:
            if self.options.get("preflight_fails"):
                return line(6, error="live preflight unavailable")
            return line(
                5,
                error="needs approval",
                approval_request={"authorization_id": self.live_manifest(args)},
            )
        if args[0] == "optimize":
            if not self.options.get("crash_before_consume"):
                self.consume(args)
            if hook:
                hook(self)
            if self.cancelled:
                raise orchestrate.Cancelled("cancelled during the live run")
            if self.options.get("optimize_fails"):
                return line(6, error="provider failed during live run")
            if self.options.get("invalid_baseline"):
                return line(6, run_id=RUN, status="invalid_baseline")
            return line(0, run_id=RUN, final_verdict="accepted", status="accepted")
        raise AssertionError(f"unexpected command {args}")


def fake_report(root, artifacts, rid, run_id):
    return {
        "summary": {
            "independently_verified": True,
            "host_verdict": "accepted",
            "confirmed_speedup": 1.2,
        }
    }


def setup(tmp_path, **options):
    root, artifacts = make_root(tmp_path)
    plan = oneclick.create(root, artifacts, "tabulate", request(**options.pop("req", {})))
    parent.approve(artifacts, plan["parent_id"], plan["plan_sha256"], plan["confirmation_phrase"])
    cli = FakeCLI(root, artifacts, **options)
    target = cli.target
    orchestrator = orchestrate.Orchestrator(
        root,
        artifacts,
        plan["parent_id"],
        cli,  # type: ignore[arg-type]
        derived_states=lambda t: {
            p: {"prepared_present": True, "prepared_key": k, "original_image_id": target.image_id}
            for p, k in KEYS.items()
        },
        inspect_image=lambda ref: {"id": ref},
        report_builder=fake_report,
    )
    return root, artifacts, plan, cli, orchestrator


def results(capsys):
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    return [x for x in lines if x["type"] == "result"][-1], lines


def consumption(cli, auth_id):
    path = cli.folder / f"{auth_id}.consumed.json"
    return json.loads(path.read_text()) if path.exists() else None


def test_full_run_authorizes_in_scope_children_and_reserves_their_maximum(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(tmp_path)
    assert orchestrate.execute(orch) == 0
    result, lines = results(capsys)
    assert result["result"]["run_id"] == RUN and result["result"]["independently_verified"]
    stages = [stage for stage, _ in cli.calls]
    assert stages == ["environment", "index", "index", "index", "preflight", "optimization"]
    preflight = cli.calls[4][1]
    assert preflight[preflight.index("--model-contract") + 1].endswith(
        "deepseek-v4.1-flash-high.json"
    )
    assert preflight[preflight.index("--investigation-policy") + 1] == "m19"
    ledger = parent.Ledger(artifacts).summary(plan["parent_id"])
    assert ledger["state"] == "succeeded"
    kinds = {r["kind"]: r for r in ledger["reservations"]}
    assert kinds["indexing"]["amount"] == pytest.approx(0.0123)
    assert kinds["inference"]["amount"] <= 2.0 and kinds["inference"]["state"] == "consumed"
    assert ledger["reserved"]["combined_usd"] <= 2.5
    audit = [
        json.loads(x)
        for x in (artifacts.parent / "studio/approvals.jsonl").read_text().splitlines()
    ]
    assert {a["approved_by_parent"] for a in audit} == {plan["parent_id"]}
    assert all(a["changed"] == ["authorization_status"] for a in audit)
    assert any(x.get("event", {}).get("event") == "parent_budget" for x in lines)


def test_identity_mismatch_fails_closed_and_blocks_manual_approval(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(tmp_path, index_override={"config_sha256": "9" * 64})
    assert orchestrate.execute(orch) == 5
    result, _ = results(capsys)
    assert (
        result["result"]["kind"] == "identity_mismatch"
        and "config_sha256" in result["result"]["error"]
    )
    assert consumption(cli, "e" * 31 + "1")["status"] == "invalidated_by_parent"
    assert parent.Ledger(artifacts).summary(plan["parent_id"])["reservations"] == []
    assert not any(stage == "preflight" for stage, _ in cli.calls)
    import hashlib

    digest = hashlib.sha256((cli.folder / f"{'e' * 31}1.json").read_bytes()).hexdigest()
    with pytest.raises(manifests.ManifestError, match="already used"):
        manifests.approve(
            cli.folder.parent, "e" * 31 + "1", digest, "approve eeeeeeee", IndexAuthorization
        )
    assert parent.Ledger(artifacts).owner("e" * 31 + "1") == plan["parent_id"]


def test_live_child_with_a_different_model_or_index_is_refused(tmp_path, capsys):
    for override in (
        {"index_id": "7" * 64},
        {"investigation_policy": "m18"},
        {"prepared_images": {"verify": "0" * 64, "profile": KEYS["profile"]}},
    ):
        sub = tmp_path / str(len(list(tmp_path.iterdir())))
        root, artifacts, plan, cli, orch = setup(sub, index_ready=True, live_override=override)
        assert orchestrate.execute(orch) == 5, override
        result, _ = results(capsys)
        assert result["result"]["kind"] == "identity_mismatch"
        assert consumption(cli, "f" * 31 + "2")["status"] == "invalidated_by_parent"
        assert not any(stage == "optimization" for stage, _ in cli.calls)


def test_budget_exceeded_stops_without_approval_and_invalidates_the_child(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(tmp_path, index_usd=0.75)
    assert orchestrate.execute(orch) == 5
    result, _ = results(capsys)
    assert result["result"]["kind"] == "budget_exceeded" and "indexing" in result["result"]["error"]
    data = json.loads((cli.folder / f"{'e' * 31}1.json").read_text())
    assert data["authorization_status"] == "pending_operator_approval"
    assert consumption(cli, "e" * 31 + "1")["status"] == "invalidated_by_parent"
    assert parent.Ledger(artifacts).summary(plan["parent_id"])["reservations"] == []


def test_low_inference_ceiling_fails_before_any_live_preflight(tmp_path, capsys):
    root, artifacts = make_root(tmp_path)
    with pytest.raises(parent.ParentError, match="retrieval reservation"):
        oneclick.create(root, artifacts, "tabulate", request(inference_usd=0.2))


def test_reservations_are_atomic_under_concurrency(tmp_path):
    root, artifacts = make_root(tmp_path)
    plan = oneclick.create(root, artifacts, "tabulate", request())
    parent.approve(artifacts, plan["parent_id"], plan["plan_sha256"], plan["confirmation_phrase"])
    ledger, outcomes = parent.Ledger(artifacts), []

    def grab(n):
        try:
            parent.Ledger(artifacts).reserve(plan["parent_id"], f"child-{n}", "m", "inference", 0.6)
            outcomes.append("ok")
        except parent.BudgetExceeded:
            outcomes.append("refused")

    threads = [threading.Thread(target=grab, args=(n,)) for n in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert outcomes.count("ok") == 3  # 3 × $0.60 ≤ $2.00 inference ceiling < 4 × $0.60
    assert ledger.summary(plan["parent_id"])["reserved"]["inference_usd"] == pytest.approx(1.8)
    with pytest.raises(parent.BudgetExceeded):
        ledger.reserve(plan["parent_id"], "idx", "m", "indexing", 0.71)  # combined 2.50 - 1.80
    ledger.reserve(plan["parent_id"], "idx", "m", "indexing", 0.5)
    with pytest.raises(parent.ParentError, match="already reserved"):
        ledger.reserve(plan["parent_id"], "idx", "m", "indexing", 0.01)


def test_configuration_change_after_approval_stops_the_run(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(tmp_path)
    config = root / "examples/custom/tabulate/perfpilot.toml"
    config.write_text(config.read_text().replace("Format a 3,000-row", "Format a 3,001-row"))
    assert orchestrate.execute(orch) == 5
    result, _ = results(capsys)
    assert (
        result["result"]["kind"] == "identity_mismatch"
        and "perfpilot.toml" in result["result"]["error"]
    )
    assert cli.calls == []


def test_contract_change_after_approval_stops_the_run(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(tmp_path, index_ready=True)
    contract = root / "examples/models/deepseek-v4.1-flash-high.json"
    contract.write_text(
        contract.read_text().replace('"max_output_tokens": 32768', '"max_output_tokens": 32000')
    )
    assert orchestrate.execute(orch) == 5
    assert "model contract" in results(capsys)[0]["result"]["error"]


def test_duplicate_start_and_approval_replay_are_refused(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(tmp_path, index_ready=True)
    with pytest.raises(parent.ParentError, match="already approved"):
        parent.approve(
            artifacts, plan["parent_id"], plan["plan_sha256"], plan["confirmation_phrase"]
        )
    assert orchestrate.execute(orch) == 0
    again = orchestrate.Orchestrator(root, artifacts, plan["parent_id"], FakeCLI(root, artifacts))
    assert orchestrate.execute(again) != 0
    assert "already started" in results(capsys)[0]["result"]["error"]
    other = oneclick.create(root, artifacts, "tabulate", request())
    with pytest.raises(parent.IdentityMismatch):
        parent.approve(
            artifacts, other["parent_id"], plan["plan_sha256"], other["confirmation_phrase"]
        )
    tampered = parent.parent_dir(artifacts, other["parent_id"]) / "plan.json"
    data = json.loads(tampered.read_text())
    data["budget"]["combined_usd"] = 9.0
    tampered.write_text(json.dumps(data))
    with pytest.raises(parent.IdentityMismatch, match="modified"):
        parent.approve(
            artifacts, other["parent_id"], other["plan_sha256"], other["confirmation_phrase"]
        )


def test_failed_stage_reports_the_blocker_and_ends_the_parent(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(tmp_path, check_fails=True)
    assert orchestrate.execute(orch) == 6
    result, _ = results(capsys)
    assert (
        result["result"]["stage"] == "environment"
        and "Image x is absent" in result["result"]["error"]
    )
    assert result["result"]["recovery"].startswith("Fix the reported problem")
    assert parent.Ledger(artifacts).state(plan["parent_id"]) == "failed"


def test_cancellation_during_the_live_run_keeps_the_consumed_reservation(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(
        tmp_path, index_ready=True, on_optimization=lambda c: c.cancel()
    )
    assert orchestrate.execute(orch) == 130
    assert results(capsys)[0]["result"]["kind"] == "cancelled"
    summary = parent.Ledger(artifacts).summary(plan["parent_id"])
    assert summary["state"] == "cancelled"
    assert [r["state"] for r in summary["reservations"]] == ["consumed"]  # held until reconciled


def test_cancellation_before_live_start_invalidates_the_authorized_child(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(tmp_path, index_ready=True)
    original = orch.optimize

    def cancel_then_run(child):
        cli.cancel()
        return original(child)

    orch.optimize = cancel_then_run  # type: ignore[method-assign]
    assert orchestrate.execute(orch) == 130
    assert consumption(cli, "f" * 31 + "2")["status"] == "invalidated_by_parent"
    summary = parent.Ledger(artifacts).summary(plan["parent_id"])
    assert [r["state"] for r in summary["reservations"]] == ["released"]


def test_interruption_between_authorization_and_consumption_is_recovered(tmp_path):
    root, artifacts, plan, cli, orch = setup(tmp_path, index_ready=True)
    orch.plan = parent.require_approved(artifacts, plan["parent_id"])
    parent.Ledger(artifacts).set_state(plan["parent_id"], "running")
    (parent.parent_dir(artifacts, plan["parent_id"]) / "state.jsonl").write_text("{}\n")
    target = repositories.load_target(root, artifacts, "tabulate")
    orch.facts["prepared_keys"] = KEYS
    child = orch.preflight(target, INDEX)  # child approved; then the process "dies"
    assert (
        json.loads((cli.folder / f"{child.authorization_id}.json").read_text())[
            "authorization_status"
        ]
        == "approved"
    )
    assert parent.recover(artifacts) == [plan["parent_id"]]
    assert consumption(cli, child.authorization_id)["status"] == "invalidated_by_parent"
    summary = parent.Ledger(artifacts).summary(plan["parent_id"])
    assert summary["state"] == "interrupted" and summary["reservations"][0]["state"] == "released"
    assert parent.recover(artifacts) == []


def test_interruption_after_consumption_keeps_the_reservation(tmp_path):
    root, artifacts, plan, cli, orch = setup(tmp_path, index_ready=True)
    orch.plan = parent.require_approved(artifacts, plan["parent_id"])
    parent.Ledger(artifacts).set_state(plan["parent_id"], "running")
    (parent.parent_dir(artifacts, plan["parent_id"]) / "state.jsonl").write_text("{}\n")
    orch.facts["prepared_keys"] = KEYS
    child = orch.preflight(repositories.load_target(root, artifacts, "tabulate"), INDEX)
    consume_once(
        cli.folder / f"{child.authorization_id}.consumed.json",
        {"status": "consumed_before_dispatch"},
    )
    parent.recover(artifacts)
    summary = parent.Ledger(artifacts).summary(plan["parent_id"])
    assert summary["reservations"][0]["state"] == "consumed"
    assert summary["reserved"]["inference_usd"] > 0


def test_expired_parent_cannot_be_approved_or_continue(tmp_path, capsys):
    root, artifacts = make_root(tmp_path)
    plan = oneclick.create(root, artifacts, "tabulate", request())
    data = json.loads((parent.parent_dir(artifacts, plan["parent_id"]) / "plan.json").read_text())
    data["deadline_at"] = "2026-01-01T00:00:00+00:00"
    shutil.rmtree(parent.parent_dir(artifacts, plan["parent_id"]))
    data.pop("plan_sha256")
    expired = parent.write_plan(artifacts, data)
    with pytest.raises(parent.Expired):
        parent.approve(
            artifacts,
            expired["parent_id"],
            expired["plan_sha256"],
            parent.confirmation(expired["parent_id"]),
        )


FAKE_CHILD = """
import signal, sys, time, json, pathlib
marker = pathlib.Path(sys.argv[1])
def stop(*_):
    marker.write_text("cleaned up")
    print(json.dumps({"schema": "perfpilot.cli.v1", "type": "result", "command": "x",
                      "exit_code": 130, "result": {}}), flush=True)
    sys.exit(130)
signal.signal(signal.SIGINT, stop)
print(json.dumps({"schema": "perfpilot.cli.v1", "type": "event",
                  "event": {"event": "x"}}), flush=True)
time.sleep(30)
"""


def test_runner_passes_cancellation_to_the_child_process(tmp_path):
    marker = tmp_path / "marker"
    runner = orchestrate.Runner()
    threading.Timer(0.8, runner.cancel).start()
    started = time.monotonic()
    with pytest.raises(orchestrate.Cancelled):
        runner.run(
            [sys.executable, "-c", FAKE_CHILD, str(marker)], "optimization", time.monotonic() + 60
        )
    assert marker.read_text() == "cleaned up" and time.monotonic() - started < 10


def test_runner_enforces_the_deadline_inside_a_child(tmp_path):
    marker = tmp_path / "marker"
    with pytest.raises(parent.Expired):
        orchestrate.Runner().run(
            [sys.executable, "-c", FAKE_CHILD, str(marker)], "index", time.monotonic() + 1.0
        )
    assert marker.read_text() == "cleaned up"


@pytest.mark.parametrize("stage", ["derived", "index", "preflight", "optimization", "report"])
def test_failure_at_every_stage_ends_parent_cleanly(tmp_path, capsys, stage):
    options: dict[str, object] = {}
    if stage == "derived":
        options["derived_fails"] = True
    elif stage == "index":
        options["paid_index_fails"] = True
    elif stage == "preflight":
        options.update(index_ready=True, preflight_fails=True)
    elif stage == "optimization":
        options.update(index_ready=True, optimize_fails=True)
    elif stage == "report":
        options["index_ready"] = True

    root, artifacts, plan, cli, orch = setup(tmp_path, **options)
    target = cli.target
    if stage == "derived":
        orch.derived_states = lambda t: {
            p: {
                "prepared_present": p != "verify",
                "prepared_key": k,
                "original_image_id": target.image_id,
            }
            for p, k in KEYS.items()
        }
    elif stage == "report":

        def broken_report(*args):
            raise reports.ReportError("corrupt report", 409)

        orch.report_builder = broken_report

    assert orchestrate.execute(orch) == 6
    result, _ = results(capsys)
    assert result["result"]["stage"] == stage
    summary = parent.Ledger(artifacts).summary(plan["parent_id"])
    assert summary["state"] == "failed"

    if stage == "derived":
        approvals = parent.parent_dir(artifacts, plan["parent_id"]) / "derived-approvals"
        assert list(approvals.glob("*.json")) == []
    elif stage == "index":
        assert [(r["kind"], r["state"]) for r in summary["reservations"]] == [
            ("indexing", "consumed")
        ]
    elif stage == "preflight":
        assert summary["reservations"] == []
    elif stage in ("optimization", "report"):
        assert [(r["kind"], r["state"]) for r in summary["reservations"]] == [
            ("inference", "consumed")
        ]


def test_public_api_cannot_reach_oneclick_or_studio_routes():
    app = create_public_app(ROOT / "demo" / "evidence-m19")

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            health = await client.get("/api/v1/health")
            assert health.status_code == 200 and health.json()["mode"] == "historical_evidence"
            assert (await client.get("/api/v1/studio/oneclick/repositories")).status_code == 404
            assert (
                await client.post("/api/v1/studio/oneclick/local-jmespath-py-6dda38/plan", json={})
            ).status_code == 404
            assert (
                await client.post(
                    f"/api/v1/studio/oneclick/parents/{'0' * 32}/start", json={}
                )
            ).status_code == 404
            assert (
                await client.post("/api/v1/studio/session", json={"token": "x"})
            ).status_code == 404

    asyncio.run(check())


def test_invalid_baseline_failure_reports_status_and_run_id(tmp_path, capsys):
    root, artifacts, plan, cli, orch = setup(tmp_path, index_ready=True, invalid_baseline=True)
    assert orchestrate.execute(orch) == 6
    result, _ = results(capsys)
    error = result["result"]["error"]
    assert "invalid_baseline" in error and RUN in error and "None" not in error
