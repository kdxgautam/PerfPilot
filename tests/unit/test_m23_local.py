"""M23 with a local repository: image provenance, rebuild under the parent, and Studio routes."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_m22_local import IMAGE, FakeClient, edited, make_repo  # same directory (rootdir import)

from perfpilot.cli.settings import resolve_paths
from perfpilot.studio import build, local, oneclick, orchestrate, parent
from perfpilot.studio.app import create_app
from perfpilot.studio.security import SessionGate
from perfpilot.studio.supervisor import RunSupervisor

ROOT = Path(__file__).resolve().parents[2]


def req(files, **kw):
    base = dict(
        provider="gemini",
        contract_id=None,
        policy="m19",
        indexing_usd=0.5,
        inference_usd=2.0,
        combined_usd=2.5,
        deadline_minutes=120,
    )
    return SimpleNamespace(**{**base, **kw, **files})


def prepared(tmp_path, monkeypatch, built=True):
    make_repo(tmp_path)
    rid = local.local_id("widget")
    files = edited(local.analyze(tmp_path, rid)["proposal"])
    local.save(tmp_path, rid, files)
    monkeypatch.setattr(build, "_inspect", lambda ref: None)
    if built:
        plan = local.build_plan(tmp_path, rid, lambda ref: None)
        assert build.run(tmp_path, rid, plan["plan_sha256"], lambda: FakeClient([])) == 0
    monkeypatch.setattr(
        "perfpilot.studio.repositories.inspect_image",
        lambda ref: {"id": ref} if ref == IMAGE else None,
    )
    return rid, local.saved_files(tmp_path, rid)


class BuildRunner:
    def __init__(self, root):
        self.root, self.calls, self.cancelled = root, [], False

    def cancel(self):
        self.cancelled = True

    def run(self, argv, stage, deadline):
        self.calls.append((stage, list(argv)))
        assert stage == "image" and argv[1:3] == ["-m", "perfpilot.studio.build"]
        rid, digest = argv[argv.index("--id") + 1], argv[argv.index("--plan-sha256") + 1]
        code = build.run(self.root, rid, digest, lambda: FakeClient([]))
        return code, {"exit_code": code, "result": {}}


def orchestrator(root, artifacts, parent_id, runner):
    return orchestrate.Orchestrator(
        root,
        artifacts,
        parent_id,
        runner,
        inspect_image=lambda ref: {"id": ref} if ref == IMAGE else None,
    )


def start(root, artifacts, rid, files):
    plan = oneclick.create(root, artifacts, rid, req(files))
    parent.approve(artifacts, plan["parent_id"], plan["plan_sha256"], plan["confirmation_phrase"])
    return plan


def run_image(orch, artifacts, plan):
    orch.plan = parent.require_approved(artifacts, plan["parent_id"])
    orch.facts["approved_config"] = local.saved_files(orch.root, plan["repository_id"])["config"]
    (parent.parent_dir(artifacts, plan["parent_id"]) / "state.jsonl").touch()
    orch.image()
    orch.register()


def test_valid_provenance_reuses_the_image_without_building(tmp_path, monkeypatch, capsys):
    rid, files = prepared(tmp_path, monkeypatch)
    artifacts = tmp_path / "cli"
    status = oneclick.status(tmp_path, artifacts, rid)
    assert (
        status["artifacts"]["image"]["reusable"]
        and status["artifacts"]["image"]["image_id"] == IMAGE
    )
    plan = start(tmp_path, artifacts, rid, files)
    assert plan["build"]["reuse_image_id"] == IMAGE and plan["image"]["pinned_id"] == IMAGE
    runner = BuildRunner(tmp_path)
    run_image(orchestrator(tmp_path, artifacts, plan["parent_id"], runner), artifacts, plan)
    assert runner.calls == []
    assert local.status(tmp_path, rid)["registered"]


def test_missing_provenance_rebuilds_from_the_approved_plan(tmp_path, monkeypatch):
    rid, files = prepared(tmp_path, monkeypatch)
    (local.config_dir(tmp_path, rid) / "provenance.json").unlink()  # e.g. a pre-M23 image
    artifacts = tmp_path / "cli"
    assert (
        "no build provenance"
        in oneclick.status(tmp_path, artifacts, rid)["artifacts"]["image"]["reason"]
    )
    plan = start(tmp_path, artifacts, rid, files)
    assert plan["build"]["reuse_image_id"] is None
    runner = BuildRunner(tmp_path)
    orch = orchestrator(tmp_path, artifacts, plan["parent_id"], runner)
    run_image(orch, artifacts, plan)
    assert [c[0] for c in runner.calls] == ["image"]
    assert runner.calls[0][1][-1] == plan["build"]["plan_sha256"]
    assert local.read_provenance(tmp_path, rid)["plan_sha256"] == plan["build"]["plan_sha256"]
    assert orch.facts["image_id"] == IMAGE


def test_tampered_provenance_or_missing_image_fails_closed(tmp_path, monkeypatch):
    rid, files = prepared(tmp_path, monkeypatch)
    artifacts = tmp_path / "cli"
    plan = start(tmp_path, artifacts, rid, files)
    path = local.config_dir(tmp_path, rid) / "provenance.json"
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, "image_id": "sha256:" + "9" * 64}))
    orch = orchestrator(tmp_path, artifacts, plan["parent_id"], BuildRunner(tmp_path))
    with pytest.raises(parent.IdentityMismatch, match="provenance"):
        run_image(orch, artifacts, plan)
    path.write_text(json.dumps(record))
    plan2 = start(tmp_path, artifacts, rid, files)
    gone = orchestrate.Orchestrator(
        tmp_path,
        artifacts,
        plan2["parent_id"],
        BuildRunner(tmp_path),
        inspect_image=lambda ref: None,
    )
    with pytest.raises(parent.IdentityMismatch, match="not present"):
        run_image(gone, artifacts, plan2)


def test_template_workload_and_dirty_tree_cannot_be_planned(tmp_path, monkeypatch):
    rid, files = prepared(tmp_path, monkeypatch)
    artifacts = tmp_path / "cli"
    proposal = local.analyze(tmp_path, rid)["proposal"]
    with pytest.raises(parent.ParentError, match="real workload"):
        oneclick.create(tmp_path, artifacts, rid, req({**files, "workload": proposal["workload"]}))
    (local.source_for(tmp_path, rid) / "scratch.txt").write_text("x")
    with pytest.raises(parent.ParentError, match="clean"):
        oneclick.create(tmp_path, artifacts, rid, req(files))


def test_edit_after_approval_stops_the_run(tmp_path, monkeypatch):
    rid, files = prepared(tmp_path, monkeypatch)
    artifacts = tmp_path / "cli"
    plan = start(tmp_path, artifacts, rid, files)
    orch = orchestrator(tmp_path, artifacts, plan["parent_id"], BuildRunner(tmp_path))
    orch.plan = parent.require_approved(artifacts, plan["parent_id"])
    orch.facts["approved_config"] = files["config"]
    workload = local.config_dir(tmp_path, rid) / "workload.py"
    workload.write_text(workload.read_text() + "\n# edited later\n")
    with pytest.raises(parent.IdentityMismatch, match="workload.py"):
        orch.check_inputs()


class Recorder:
    def __init__(self):
        self.argv = []

    async def __call__(self, argv, cwd):
        self.argv.append(list(argv))
        script = (
            "import json;print(json.dumps({'schema':'perfpilot.cli.v1','type':'result',"
            "'command':'studio optimize','exit_code':0,'result':{'run_id':'d'*32}}))"
        )
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            script,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )


def test_routes_plan_start_once_and_protect_parent_children(tmp_path, monkeypatch):
    rid, files = prepared(tmp_path, monkeypatch)
    paths = resolve_paths(tmp_path, ROOT / "demo/evidence-m19", tmp_path / "cli")
    gate = SessionGate(8000, allowed_hosts=frozenset({"testserver"}))
    spawn = Recorder()
    supervisor = RunSupervisor(tmp_path, tmp_path / "studio", spawn=spawn)
    app = create_app(paths, gate=gate, supervisor=supervisor)

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            origin = {"Origin": "http://testserver"}
            csrf = (
                await client.post(
                    "/api/v1/studio/session", json={"token": gate.launch_token}, headers=origin
                )
            ).json()["csrf"]
            headers = {**origin, "X-PerfPilot-CSRF": csrf}
            listed = (await client.get("/api/v1/studio/oneclick/repositories")).json()
            assert listed["defaults"] == {
                "indexing_usd": 0.5,
                "inference_usd": 2.0,
                "combined_usd": 2.5,
                "deadline_minutes": 120,
            }
            assert [i["id"] for i in listed["items"]] == [rid]
            assert (await client.get("/api/v1/studio/oneclick/..%2Fetc")).status_code == 404
            body = {"provider": "gemini", "policy": "m19", **files}
            assert (
                await client.post(f"/api/v1/studio/oneclick/{rid}/plan", json=body)
            ).status_code == 403
            plan = (
                await client.post(f"/api/v1/studio/oneclick/{rid}/plan", json=body, headers=headers)
            ).json()
            pid = plan["parent_id"]
            url = f"/api/v1/studio/oneclick/parents/{pid}/start"
            wrong = await client.post(
                url, json={"plan_sha256": plan["plan_sha256"], "confirm": "no"}, headers=headers
            )
            assert wrong.status_code == 422 and spawn.argv == []
            ok = await client.post(
                url,
                json={"plan_sha256": plan["plan_sha256"], "confirm": plan["confirmation_phrase"]},
                headers=headers,
            )
            assert ok.status_code == 202 and ok.json()["kind"] == "oneclick"
            await supervisor.get(ok.json()["id"]).task
            argv = spawn.argv[-1]
            assert argv[1:3] == ["-m", "perfpilot.studio.orchestrate"] and argv[-1] == pid
            replay = await client.post(
                url,
                json={"plan_sha256": plan["plan_sha256"], "confirm": plan["confirmation_phrase"]},
                headers=headers,
            )
            assert replay.status_code == 409 and len(spawn.argv) == 1
            # A child created by this parent can never be approved manually.
            parent.Ledger(paths.artifacts).register_child(pid, "a" * 32, "x/authorizations/a.json")
            manual = await client.post(
                f"/api/v1/studio/authorizations/{'a' * 32}/approve",
                json={"sha256": "0" * 64, "confirm": "approve aaaaaaaa"},
                headers=headers,
            )
            assert manual.status_code == 409 and "one-click parent" in manual.text
            view = (await client.get(f"/api/v1/studio/oneclick/parents/{pid}")).json()
            assert view["approved"] and view["plan"]["budget"]["combined_usd"] == 2.5

    asyncio.run(go())


def test_image_build_failure_ends_parent_with_no_reservations_or_provenance(
    tmp_path, monkeypatch, capsys
):
    rid, files = prepared(tmp_path, monkeypatch)
    (local.config_dir(tmp_path, rid) / "provenance.json").unlink()
    artifacts = tmp_path / "cli"
    plan = start(tmp_path, artifacts, rid, files)

    class FailingBuildRunner:
        cancelled = False

        def cancel(self):
            self.cancelled = True

        def run(self, argv, stage, deadline):
            assert stage == "image"
            return 1, {"exit_code": 1, "result": {"error": "pip returned non-zero code: 2"}}

    orch = orchestrator(tmp_path, artifacts, plan["parent_id"], FailingBuildRunner())
    assert orchestrate.execute(orch) == 6
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    result = [x for x in lines if x["type"] == "result"][-1]
    assert result["result"]["stage"] == "image"
    assert "pip returned non-zero code: 2" in result["result"]["error"]
    summary = parent.Ledger(artifacts).summary(plan["parent_id"])
    assert summary["state"] == "failed" and summary["reservations"] == []
    assert local.read_provenance(tmp_path, rid) is None
