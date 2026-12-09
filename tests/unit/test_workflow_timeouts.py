"""M18 deadline gates sized from the provider's physical request timeout. Scripted models and
fake verifiers only."""

import json
from pathlib import Path

import pytest
from test_agent_recovery import run
from test_optimization import (
    FINDING,
    PATCH,
    FakeProvider,
    FakeVerifier,
    fixture,
    offline_plan,
    proposal_for,
)

from perfpilot.schemas.optimization import WorkflowConfig

pytestmark = pytest.mark.asyncio


class Timed(FakeProvider):
    can_request = None

    def __init__(self, outputs, timeout=None):
        super().__init__(outputs)
        if timeout is not None:
            self.request_timeout_seconds = timeout
        self.windows = []

    async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
        self.windows.append(self.can_request())
        return await super().respond(prompt, schema, tool, tool_names, max_tools, max_requests)


def skipped(result):
    path = Path(result.report_artifact).with_name("events.jsonl")
    events = [json.loads(line) for line in path.read_text().splitlines()]
    return [e.get("reason") for e in events if e["event"] == "stage_skipped"]


# 300 s final reserve + 240 s investigation + 50 s: enough for a 90 s provider only.
TIGHT = WorkflowConfig(deadline_seconds=590)


async def test_default_providers_keep_the_90_second_gates(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    provider = Timed([FINDING, proposal_for(PATCH)])
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=TIGHT)
    assert provider.requests >= 1 and provider.windows[0] is True
    assert "investigation_budget" not in skipped(result)


async def test_a_180_second_provider_is_not_started_without_room(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    provider = Timed([FINDING, proposal_for(PATCH)], timeout=180.0)
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=TIGHT)
    assert provider.requests == 0 and provider.windows == []
    assert "investigation_budget" in skipped(result)


async def test_a_180_second_provider_gets_a_window_that_fits_its_requests(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    provider = Timed([FINDING, proposal_for(PATCH)], timeout=180.0)
    result = await run(
        spec,
        index,
        provider,
        profile=profile,
        engine=FakeVerifier(),
        config=WorkflowConfig(deadline_seconds=1200),
    )
    assert result.status == "accepted"
    # Investigation and generation windows are 240 + 90 s, so a 180 s request still fits.
    assert provider.windows == [True, True]
