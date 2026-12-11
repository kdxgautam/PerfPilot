"""Local Studio trust boundary and child supervision, without Docker or providers."""

import asyncio
import hashlib
import json
import sys
from pathlib import Path

import httpx
import pytest

from perfpilot.cli.settings import resolve_paths
from perfpilot.studio.app import create_app
from perfpilot.studio.manifests import ManifestError, approve, describe
from perfpilot.studio.security import SessionGate
from perfpilot.studio.supervisor import RunSupervisor

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "docs/milestones/M19-evidence/stage1-a37e969c/authorization.json"


def manifest(tmp_path):
    raw = json.loads(SOURCE.read_text())
    raw["authorization_status"] = "pending_operator_approval"
    auth_id = raw["authorization_id"]
    folder = tmp_path / "authorizations"
    folder.mkdir()
    path = folder / f"{auth_id}.json"
    path.write_text(json.dumps(raw))
    return auth_id, path


def test_manifest_approval_is_exact_and_single_use(tmp_path):
    auth_id, path = manifest(tmp_path)
    before = json.loads(path.read_text())
    view = describe(tmp_path, auth_id)
    assert view["limits"]["maximum_new_spend_usd"] > 0
    with pytest.raises(ManifestError, match="changed"):
        approve(tmp_path, auth_id, "0" * 64, view["confirmation_phrase"])
    with pytest.raises(ManifestError, match="confirmation"):
        approve(tmp_path, auth_id, view["sha256"], "yes")
    approve(tmp_path, auth_id, view["sha256"], view["confirmation_phrase"])
    after = json.loads(path.read_text())
    assert {key for key in before if before[key] != after[key]} == {"authorization_status"}
    with pytest.raises(ManifestError, match="already approved"):
        approve(
            tmp_path,
            auth_id,
            hashlib.sha256(path.read_bytes()).hexdigest(),
            view["confirmation_phrase"],
        )
    (tmp_path / "authorizations" / f"{auth_id}.consumed.json").write_text("{}")
    with pytest.raises(ManifestError, match="already used"):
        approve(
            tmp_path,
            auth_id,
            hashlib.sha256(path.read_bytes()).hexdigest(),
            view["confirmation_phrase"],
        )


FAKE = """
import json, sys, time
def line(kind, **fields):
 print(json.dumps({'schema':'perfpilot.cli.v1','type':kind,**fields}), flush=True)
line('event', event={'event':'stage_started','stage':'baseline',
                     'at':'2026-12-11T00:00:00Z', 'api_key':'sk-123456789abcdefgh'})
time.sleep(0.3)
line('event', event={'event':'run_completed','at':'2026-12-11T00:00:01Z'})
line('result', command='optimize', exit_code=0,
     result={'status':'completed','authorization_id':'a'*32})
"""


async def spawn(_argv, cwd):
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        "-c",
        FAKE,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


@pytest.mark.asyncio
async def test_studio_session_jobs_sse_and_public_boundary(tmp_path):
    paths = resolve_paths(ROOT, ROOT / "demo/evidence-m19", tmp_path / "cli")
    gate = SessionGate(8000, allowed_hosts=frozenset({"testserver"}))
    supervisor = RunSupervisor(ROOT, tmp_path / "studio", spawn=spawn)
    app = create_app(paths, gate=gate, supervisor=supervisor)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/api/v1/studio/session")).status_code == 404
        assert (
            await client.get("/api/v1/health", headers={"Host": "evil.test"})
        ).status_code == 403
        assert (
            await client.post("/api/v1/studio/session", json={"token": gate.launch_token})
        ).status_code == 403
        origin = {"Origin": "http://testserver"}
        opened = await client.post(
            "/api/v1/studio/session", json={"token": gate.launch_token}, headers=origin
        )
        assert opened.status_code == 200
        csrf = opened.json()["csrf"]
        assert (
            await client.post(
                "/api/v1/studio/session", json={"token": gate.launch_token}, headers=origin
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/studio/runs", json={"scripted_fixture": True}, headers=origin
            )
        ).status_code == 403
        headers = {**origin, "X-PerfPilot-CSRF": csrf}
        started = await client.post(
            "/api/v1/studio/runs", json={"scripted_fixture": True}, headers=headers
        )
        assert started.status_code == 202
        job_id = started.json()["id"]
        duplicate = await client.post(
            "/api/v1/studio/runs", json={"scripted_fixture": True}, headers=headers
        )
        assert duplicate.status_code == 409
        await supervisor.get(job_id).task
        stream = await client.get(f"/api/v1/studio/jobs/{job_id}/events")
        assert stream.status_code == 200
        assert stream.text.count("data: ") == 3
        assert "sk-123456789abcdefgh" not in stream.text
        assert "[REDACTED]" in stream.text
        resumed = await client.get(
            f"/api/v1/studio/jobs/{job_id}/events", headers={"Last-Event-ID": "2"}
        )
        assert resumed.text.count("data: ") == 1
        assert (await client.get(f"/api/v1/studio/jobs/{job_id}")).json()["state"] == "succeeded"
        assert (await client.post("/api/v1/health", headers=headers)).status_code == 405
        assert (
            await client.post("/api/v1/studio/jobs/bad/cancel", headers=headers)
        ).status_code == 404
        assert await supervisor.shutdown() is None
    assert not list((tmp_path / "studio").glob("jobs/*/stderr.txt")) or all(
        p.stat().st_size == 0 for p in (tmp_path / "studio").glob("jobs/*/stderr.txt")
    )


@pytest.mark.asyncio
async def test_stream_disconnect_does_not_cancel_and_cancel_is_single_signal(tmp_path):
    async def sleepy(_argv, cwd):
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            "import json,time; print(json.dumps({'schema':'perfpilot.cli.v1',"
            "'type':'event','event':{'event':'baseline'}}),flush=True); time.sleep(20)",
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    supervisor = RunSupervisor(ROOT, tmp_path / "studio", spawn=sleepy)
    job = await supervisor.start("run", ["unused"], label="SCRIPTED fixture")
    stream = supervisor.events(job)
    first = await asyncio.wait_for(anext(stream), 2)
    assert first is not None and first[0] == 1
    await stream.aclose()
    assert supervisor.active is job and not job.cancel_requested
    await supervisor.cancel(job.id)
    with pytest.raises(RuntimeError, match="cancelling"):
        await supervisor.cancel(job.id)
    await asyncio.wait_for(job.task, 5)
    assert job.state == "cancelled"
    assert supervisor.active is None


def test_release_context_excludes_studio():
    dockerfile = (ROOT / "Dockerfile.release").read_text()
    assert "COPY src/perfpilot/api/" in dockerfile
    assert "COPY src/perfpilot/studio/" not in dockerfile
    assert "COPY src/perfpilot/ /app/perfpilot/" not in dockerfile
