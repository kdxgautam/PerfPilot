"""Local Studio cancellation on the real scripted Docker fixture. No provider is used."""

import asyncio
from contextlib import closing
from pathlib import Path

import docker
import httpx
import pytest
from test_docker import require_image

from perfpilot.cli.settings import resolve_paths
from perfpilot.studio.app import create_app
from perfpilot.studio.security import SessionGate
from perfpilot.studio.supervisor import RunSupervisor

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_scripted_studio_job_streams_and_cleans_up_on_cancel(tmp_path):
    require_image("perfpilot-fixture:m5")
    with closing(docker.from_env()) as client:
        before = {c.id for c in client.containers.list(filters={"name": "perfpilot-"})}
    paths = resolve_paths(ROOT, ROOT / "demo/evidence-m19", tmp_path / "cli")
    gate = SessionGate(8000, allowed_hosts=frozenset({"testserver"}))
    supervisor = RunSupervisor(ROOT, tmp_path / "studio")
    app = create_app(paths, gate=gate, supervisor=supervisor)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as browser:
        headers = {"Origin": "http://testserver"}
        opened = await browser.post(
            "/api/v1/studio/session", json={"token": gate.launch_token}, headers=headers
        )
        headers["X-PerfPilot-CSRF"] = opened.json()["csrf"]
        started = await browser.post(
            "/api/v1/studio/runs", json={"scripted_fixture": True}, headers=headers
        )
        assert started.status_code == 202
        job = supervisor.get(started.json()["id"])
        assert job is not None

        async def docker_started():
            while not any(
                line.get("type") == "event" and line.get("source") == "container"
                for line in job.lines
            ):
                if job.terminal:
                    raise AssertionError("Fixture ended before Docker started")
                await asyncio.sleep(0.05)

        await asyncio.wait_for(docker_started(), 90)
        response = await browser.post(f"/api/v1/studio/jobs/{job.id}/cancel", headers=headers)
        assert response.status_code == 200
        await asyncio.wait_for(job.task, 240)
        events = await browser.get(f"/api/v1/studio/jobs/{job.id}/events")
        assert events.status_code == 200 and "data: " in events.text
        assert job.cancel_requested and job.terminal
    with closing(docker.from_env()) as client:
        after = {c.id for c in client.containers.list(filters={"name": "perfpilot-"})}
    assert after <= before
