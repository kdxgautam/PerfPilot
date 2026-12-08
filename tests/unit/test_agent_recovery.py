"""M17 workflow-level recovery regressions, reproducing the M16 failure patterns with fakes.

Everything here is simulated: scripted model outputs, fake verifiers and fake transports. No
network, Docker or paid request is possible (tests/unit/conftest.py blocks them).
"""

import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_optimization import (
    FINDING,
    PATCH,
    FakeProvider,
    FakeVerifier,
    fixture,
    offline_plan,
    proposal_for,
    shown,
)

import perfpilot.agents.provider as provider_module
from perfpilot.agents.openai_provider import OpenAIProvider
from perfpilot.agents.workflow import run_optimization
from perfpilot.schemas.optimization import Hypothesis, InvestigationResult, WorkflowConfig

pytestmark = pytest.mark.asyncio


async def run(*args, **kwargs):
    """Scripted subclasses are offline fakes; approve them explicitly (no network exists)."""
    kwargs.setdefault("live_approved", True)
    return await run_optimization(*args, **kwargs)


def events(result):
    path = Path(result.report_artifact).with_name("events.jsonl")
    return [json.loads(line) for line in path.read_text().splitlines()]


def kinds(result):
    return [e["event"] for e in events(result)]


def finding(function_ids, chunk_ids, hid="h1"):
    return InvestigationResult(
        bottleneck="b",
        observations=[],
        hypotheses=[
            Hypothesis(
                id=hid,
                observation="o",
                mechanism="m",
                risk="",
                function_ids=function_ids,
                chunk_ids=chunk_ids,
            )
        ],
        uncertainty="",
        termination_reason="x",
    )


class ToolScript(FakeProvider):
    """Runs scripted tool calls (computed from the prompt) before returning an output."""

    def __init__(self, outputs, calls=()):
        super().__init__(outputs)
        self.calls = list(calls)
        self.results = []
        self.ceilings = []

    async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
        self.ceilings.append(getattr(self, "request_ceiling", None))
        if schema is InvestigationResult and self.calls:
            for name, make in self.calls:
                self.results.append(await tool(name, {"query": make(prompt)}))
            self.calls = []
        return await super().respond(prompt, schema, tool, tool_names, max_tools, max_requests)


# Typed references and recoverable tool feedback


async def test_runtime_reference_passed_to_read_source_gets_typed_feedback(tmp_path, monkeypatch):
    """M16 run 1: runtime identities were sent to read_source as definitions."""
    spec, index, profile, chunk = fixture(tmp_path)
    chunk.definition_start, chunk.definition_end = 1, 3
    index.snapshot.files[0].content = chunk.source
    offline_plan(monkeypatch, chunk)
    provider = ToolScript(
        [FINDING, proposal_for(PATCH)],
        calls=[
            ("read_source", lambda p: shown(p, "FN")),
            ("read_source", lambda p: shown(p, "DEF")),
        ],
    )
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier())
    wrong, valid = provider.results
    assert wrong["error"] == "REF_WRONG_TYPE"
    assert wrong["expected"] == "SRC-<run>-<number> or DEF-<run>-<number>"
    assert wrong["valid_refs"] and all(r.startswith(("SRC-", "DEF-")) for r in wrong["valid_refs"])
    assert "source" not in wrong and "def total" not in json.dumps(wrong)
    assert valid["value"]["path"] == "src/algorithm.py"
    denied = [e for e in events(result) if e["event"] == "tool_denied"]
    assert [d["reason"] for d in denied] == ["REF_WRONG_TYPE"] and denied[0]["recoverable"]
    assert result.status == "accepted"


# The 84-hex value cited in M16 run 2: two runtime identities run together.
CONCATENATED_M16 = (
    "380dc9d2e7dfee370ef10ca0a29afecc8534a7d42a492ec0c1e13a0b38e0e1dc024479cda3358a336714"
)


@pytest.mark.parametrize(
    "make",
    [
        lambda p: shown(p, "FN") + shown(p, "FN"),  # concatenated references
        lambda p: CONCATENATED_M16,
        lambda p: json.dumps({"runtime_id": shown(p, "FN")}),  # JSON-wrapped
        lambda p: "function",  # a canonical identity is never accepted
    ],
)
async def test_malformed_runtime_values_never_resolve(tmp_path, monkeypatch, make):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    empty = FINDING.model_copy(update={"hypotheses": [], "termination_reason": "insufficient"})
    provider = ToolScript([empty], calls=[("get_call_context", make)])
    await run(spec, index, provider, profile=profile, engine=FakeVerifier())
    assert provider.results[0]["error"] == "REF_MALFORMED"
    assert len(provider.results[0]["received"]) <= 80


async def test_unknown_cross_type_and_foreign_run_references_are_rejected(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)

    def foreign(prompt):
        namespace = shown(prompt, "FN").split("-")[1]
        other = "000000" if namespace != "000000" else "111111"
        return f"FN-{other}-001"  # same ordinal, another run

    empty = FINDING.model_copy(update={"hypotheses": [], "termination_reason": "insufficient"})
    provider = ToolScript(
        [empty],
        calls=[
            ("get_profile", lambda p: shown(p, "FN")[:-3] + "999"),
            ("get_profile", lambda p: shown(p, "SRC")),
            ("get_profile", foreign),
        ],
    )
    await run(spec, index, provider, profile=profile, engine=FakeVerifier())
    assert [r["error"] for r in provider.results] == [
        "REF_UNKNOWN",
        "REF_WRONG_TYPE",
        "REF_FOREIGN_RUN",
    ]


async def test_invalid_tool_calls_still_consume_the_tool_budget(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    empty = FINDING.model_copy(update={"hypotheses": [], "termination_reason": "insufficient"})
    calls = [("get_profile", lambda p: "bad")] * 61
    provider = ToolScript([empty], calls=calls)
    await run(spec, index, provider, profile=profile, engine=FakeVerifier())
    # 24 investigation + 12 x 3 optimization tools is the host-wide cap, invalid calls included.
    assert [r["error"] for r in provider.results[:60]] == ["REF_MALFORMED"] * 60
    assert provider.results[60] == {"error": "Tool budget exhausted"}


async def test_definition_reads_cannot_bypass_content_exposure(tmp_path, monkeypatch):
    """A listed (lookup) source reference is not citable until its content is read."""
    spec, index, profile, chunk = fixture(tmp_path)
    other = SimpleNamespace(
        id="other",
        definition_id="other-definition",
        path="src/algorithm.py",
        source="def other():\n    pass\n",
        start_line=10,
        definition_start=1,
        definition_end=2,
        qualified_name="other",
    )
    index.by_id["other"] = other
    index.chunks.append(other)
    index.snapshot.files[0].content = chunk.source
    index.lookup = lambda **kw: (
        [other]
        if kw.get("symbol") == "other" or kw.get("chunk_id") == "other"
        else [chunk]
        if kw.get("chunk_id") == "chunk"
        else []
    )
    offline_plan(monkeypatch, chunk)

    def script(read_definition):
        class Script(FakeProvider):
            async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
                self.requests += 1
                if schema is not InvestigationResult:
                    return proposal_for(PATCH)
                if "investigate" not in self.prompts:
                    self.prompts.append("investigate")
                    found = (await tool("lookup_symbol", {"query": "other"}))["value"][0]
                    self.listed = found["id"]
                    if read_definition:
                        read = await tool("read_source", {"query": found["definition_id"]})
                        assert read["value"]["chunk_id"] == self.listed
                # Corrections have no tools, so a listed-only source can never become citable.
                return finding([shown(prompt, "FN")], [self.listed])

        return Script([])

    listed_only = await run(spec, index, script(False), profile=profile, engine=FakeVerifier())
    assert listed_only.status == "insufficient_evidence"
    problems = [
        p["error"]
        for e in events(listed_only)
        if e["event"] == "investigation_rejected"
        for p in e["problems"]
    ]
    assert problems == ["REF_NOT_CONTENT_EXPOSED"] * 3
    read = await run(spec, index, script(True), profile=profile, engine=FakeVerifier())
    assert read.status == "accepted"
    assert read.investigation.hypotheses[0].chunk_ids == ["other"]


# Hypothesis correction


async def test_invalid_hypothesis_is_corrected_and_canonical_ids_are_stored(tmp_path, monkeypatch):
    """M16 run 2: one hypothesis cited a concatenated runtime identity."""
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)

    class Script(FakeProvider):
        async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
            self.requests += 1
            self.prompts.append(prompt)
            self.call_limits.append((max_tools, max_requests))
            if schema is InvestigationResult and self.requests == 1:
                return finding([shown(prompt, "FN") * 2], [shown(prompt, "SRC")])
            if schema is InvestigationResult:
                return finding([shown(prompt, "FN")], [shown(prompt, "SRC")])
            return proposal_for(PATCH)

    provider = Script([])
    verifier = FakeVerifier()
    result = await run(spec, index, provider, profile=profile, engine=verifier)
    assert result.status == "accepted"
    assert result.investigation.hypotheses[0].function_ids == ["function"]
    assert result.investigation.hypotheses[0].chunk_ids == ["chunk"]
    assert provider.call_limits == [(24, 4), (0, 2), (12, 6)]
    correction_prompt = provider.prompts[1]
    assert "REF_MALFORMED" in correction_prompt and "h1" in correction_prompt
    names = kinds(result)
    assert names.index("investigation_rejected") < names.index("investigation_corrected")
    [rejected] = [e for e in events(result) if e["event"] == "investigation_rejected"]
    record = json.loads(Path(rejected["artifact"]).read_text())
    assert record["kind"] == "rejected_investigation_attempt"
    assert record["result"]["hypotheses"][0]["function_ids"][0].count("FN-") == 2
    assert verifier.calls == [(PATCH, False), (PATCH, True)]


@pytest.mark.parametrize("change", ["new_hypothesis", "changed_valid_hypothesis"])
async def test_corrections_may_not_add_hypotheses_or_rewrite_valid_ones(
    tmp_path, monkeypatch, change
):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)

    def two(prompt, bad, mechanism="m"):
        good = finding([shown(prompt, "FN")], [shown(prompt, "SRC")]).hypotheses[0]
        broken = good.model_copy(update={"id": "h2", "function_ids": [bad]})
        return InvestigationResult(
            bottleneck="b",
            observations=[],
            hypotheses=[good.model_copy(update={"mechanism": mechanism}), broken],
            uncertainty="",
            termination_reason="x",
        )

    class Script(FakeProvider):
        async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
            self.requests += 1
            if self.requests == 1:
                return two(prompt, "FN-zzz")
            fixed = two(prompt, shown(prompt, "FN"))
            if change == "new_hypothesis":
                extra = fixed.hypotheses[0].model_copy(update={"id": "h3"})
                return fixed.model_copy(update={"hypotheses": [*fixed.hypotheses, extra]})
            return two(prompt, shown(prompt, "FN"), mechanism="rewritten")

    result = await run(spec, index, Script([]), profile=profile, engine=FakeVerifier())
    assert result.status == "insufficient_evidence"
    expected = (
        "CORRECTION_CHANGED_HYPOTHESIS_IDS"
        if change == "new_hypothesis"
        else "CORRECTION_CHANGED_VALID_HYPOTHESIS"
    )
    rejected = [e for e in events(result) if e["event"] == "investigation_rejected"]
    assert len(rejected) == 3  # the original and both corrections
    assert expected in [p["error"] for p in rejected[1]["problems"]]


async def test_explicit_withdrawal_after_correction_ends_without_candidate(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    bad = finding(["FN-bad"], ["chunk"])
    withdrawn = FINDING.model_copy(update={"hypotheses": [], "termination_reason": "none"})
    verifier = FakeVerifier()
    provider = FakeProvider([bad, withdrawn])
    result = await run(spec, index, provider, profile=profile, engine=verifier)
    assert result.status == "insufficient_evidence" and verifier.calls == []
    assert provider.requests == 2


async def test_correction_respects_the_reserved_generation_requests(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    provider = FakeProvider([finding(["FN-bad"], ["chunk"])])
    # 9 requests: investigation may start, but a correction would eat the 8 kept for candidates.
    result = await run(
        spec,
        index,
        provider,
        profile=profile,
        engine=FakeVerifier(),
        config=WorkflowConfig(model_requests=9),
    )
    assert result.status == "insufficient_evidence" and provider.requests == 1
    denied = next(e for e in events(result) if e["event"] == "investigation_denied")
    assert denied["reason"] == "correction_budget"


async def test_corrections_disabled_by_config_stop_immediately(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    provider = FakeProvider([finding(["FN-bad"], ["chunk"])])
    result = await run(
        spec,
        index,
        provider,
        profile=profile,
        engine=FakeVerifier(),
        config=WorkflowConfig(hypothesis_corrections=0),
    )
    assert result.status == "insufficient_evidence" and provider.requests == 1


async def test_phase_request_ceilings_are_set_explicitly(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)

    class Script(ToolScript):
        request_ceiling = None

    provider = Script([finding(["FN-bad"], ["chunk"]), FINDING, proposal_for(PATCH)])
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier())
    assert result.status == "accepted"
    # Investigation and correction keep 8 requests for candidates; generation may use the rest.
    assert provider.ceilings == [12, 12, 20]
    assert provider.request_ceiling is None  # reset after every phase


# Provider timeout recovery through the whole workflow (real OpenAI adapter, fake transport)


class ScriptedTransport:
    """A fake OpenAI client whose responses are computed from the request input."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.calls = []
        self.responses = self

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        step = self.steps.pop(0)
        outcome = step(kwargs) if callable(step) else step
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def close(self):
        pass


def usage():
    return SimpleNamespace(
        input_tokens=100,
        output_tokens=20,
        input_tokens_details=SimpleNamespace(
            cached_tokens=0, cache_write_tokens=0, cache_write_tokens_details=None
        ),
        output_tokens_details=SimpleNamespace(reasoning_tokens=0),
    )


def text_of(kwargs):
    return json.dumps(kwargs["input"], default=lambda item: getattr(item, "__dict__", str(item)))


def respond(value):
    return SimpleNamespace(
        output=[], output_text=json.dumps(value), usage=usage(), status="completed"
    )


def no_tools():
    return SimpleNamespace(output=[], usage=usage(), status="completed")


def investigation(kwargs):
    prompt = text_of(kwargs)
    return respond(finding([shown(prompt, "FN")], [shown(prompt, "SRC")]).model_dump())


async def run_with_transport(tmp_path, monkeypatch, steps, run_limit=10.0, **config):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    monkeypatch.setattr(provider_module, "RETRY_BACKOFF_SECONDS", 0)
    client = ScriptedTransport(steps)
    model = OpenAIProvider(
        "offline-key", ledger=tmp_path / "ledger.sqlite", client=client, run_limit=run_limit
    )
    result = await run(
        spec,
        index,
        model,
        profile=profile,
        engine=FakeVerifier(),
        config=WorkflowConfig(**config),
        live_approved=True,
    )
    rows = model.db.execute("SELECT settled FROM attempts ORDER BY rowid").fetchall()
    await model.close()
    return result, client, [r[0] for r in rows]


PROPOSAL = proposal_for(PATCH).model_dump()


async def test_final_generation_timeout_is_recovered_once(tmp_path, monkeypatch):
    """M16 run 1: the final structured generation request exceeded 90 s."""
    result, client, rows = await run_with_transport(
        tmp_path,
        monkeypatch,
        [no_tools(), investigation, no_tools(), TimeoutError(), respond(PROPOSAL)],
    )
    assert result.status == "accepted"
    assert len(client.calls) == 5
    assert rows[3] is None and all(r is not None for r in rows[:3] + rows[4:])
    assert result.llm_budget["unknown_charges"] == 1
    retry = [e for e in events(result) if e["event"] == "model_retry"]
    assert retry == [
        {"event": "model_retry", "at": retry[0]["at"], "attempt": 2, "error_type": "TimeoutError"}
    ]
    # The retried request resends exactly the same input; nothing is appended twice.
    assert client.calls[3]["input"] == client.calls[4]["input"]


async def test_timeout_without_financial_room_ends_honestly(tmp_path, monkeypatch):
    steps = [no_tools(), investigation, no_tools(), TimeoutError(), respond(PROPOSAL)]
    await run_with_transport(tmp_path / "probe", monkeypatch, list(steps))
    db = sqlite3.connect(tmp_path / "probe" / "ledger.sqlite")
    exposure = [
        r[0] for r in db.execute("SELECT coalesce(settled,reserved) FROM attempts ORDER BY rowid")
    ]
    retry = db.execute("SELECT reserved FROM attempts ORDER BY rowid").fetchall()[4][0]
    db.close()
    # The ledger counts settled or still-reserved amounts; leave less room than the retry needs.
    limit = sum(exposure[:4]) + retry / 2
    result, client, rows = await run_with_transport(
        tmp_path / "tight", monkeypatch, list(steps), run_limit=limit
    )
    assert result.status == "TimeoutError" and len(client.calls) == 4
    assert rows[3] is None and len(rows) == 4
    skipped = [e for e in events(result) if e["event"] == "model_retry_skipped"]
    assert [e["reason"] for e in skipped] == ["budget"]


async def test_second_timeout_is_not_retried_again(tmp_path, monkeypatch):
    result, client, rows = await run_with_transport(
        tmp_path,
        monkeypatch,
        [no_tools(), investigation, no_tools(), TimeoutError(), TimeoutError()],
    )
    assert result.status == "TimeoutError" and len(client.calls) == 5
    assert rows[3:] == [None, None]
    names = kinds(result)
    assert names.count("model_retry") == 1 and "model_retry_skipped" in names


async def test_rate_limit_is_never_retried_in_the_workflow(tmp_path, monkeypatch):
    import httpx
    import openai

    response = httpx.Response(429, request=httpx.Request("POST", "https://offline.invalid"))
    error = openai.RateLimitError("rate limited", response=response, body=None)
    result, client, rows = await run_with_transport(
        tmp_path, monkeypatch, [no_tools(), investigation, no_tools(), error]
    )
    assert result.status == "RateLimitError" and len(client.calls) == 4
    assert "model_retry" not in kinds(result)


async def test_cancellation_during_recovery_propagates_and_keeps_reservations(
    tmp_path, monkeypatch
):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    started = asyncio.Event()

    async def hang(kwargs):
        started.set()
        await asyncio.sleep(30)

    class Hanging(ScriptedTransport):
        async def create(self, **kwargs):
            self.calls.append(kwargs)
            step = self.steps.pop(0)
            if step is hang:
                await hang(kwargs)
            outcome = step(kwargs) if callable(step) else step
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

    monkeypatch.setattr(provider_module, "RETRY_BACKOFF_SECONDS", 0)
    client = Hanging([no_tools(), investigation, no_tools(), TimeoutError(), hang])
    model = OpenAIProvider("offline-key", ledger=tmp_path / "ledger.sqlite", client=client)
    task = asyncio.create_task(
        run_optimization(
            spec, index, model, profile=profile, engine=FakeVerifier(), live_approved=True
        )
    )
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    rows = [r[0] for r in model.db.execute("SELECT settled FROM attempts ORDER BY rowid")]
    assert rows[3:] == [None, None]  # the timed-out and the cancelled attempt stay unresolved
    [record] = [p for p in tmp_path.rglob("result.json") if "cancelled" in p.read_text()]
    assert json.loads(record.read_text())["status"] == "cancelled"
    await model.close()


async def test_ledger_rows_match_physical_requests(tmp_path, monkeypatch):
    result, client, rows = await run_with_transport(
        tmp_path,
        monkeypatch,
        [no_tools(), investigation, no_tools(), TimeoutError(), respond(PROPOSAL)],
    )
    db = sqlite3.connect(tmp_path / "ledger.sqlite")
    assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == len(client.calls) == 5
    assert db.execute("SELECT count(DISTINCT id) FROM attempts").fetchone()[0] == 5
    db.close()


async def test_a_retry_counts_toward_the_allowance_left_for_corrections(tmp_path, monkeypatch):
    """Retries and corrections share one request allowance; neither bypasses the reserve."""

    def invalid(kwargs):
        prompt = text_of(kwargs)
        return respond(finding(["FN-bad"], [shown(prompt, "SRC")]).model_dump())

    # 11 requests: investigation may use 3 (11 - 8 kept for candidates).
    result, client, rows = await run_with_transport(
        tmp_path,
        monkeypatch,
        [no_tools(), TimeoutError(), invalid],
        model_requests=11,
    )
    assert len(client.calls) == 3 and rows[1] is None
    names = kinds(result)
    assert names.count("model_retry") == 1
    assert "investigation_correction_requested" not in names
    denied = next(e for e in events(result) if e["event"] == "investigation_denied")
    assert denied["reason"] == "correction_budget"
    assert result.status == "insufficient_evidence"


async def test_provider_retries_config_disables_retry_through_the_workflow(tmp_path, monkeypatch):
    result, client, rows = await run_with_transport(
        tmp_path,
        monkeypatch,
        [no_tools(), investigation, no_tools(), TimeoutError()],
        provider_retries=0,
    )
    assert result.status == "TimeoutError" and len(client.calls) == 4
    assert "model_retry" not in kinds(result)


async def test_withdrawal_never_reaches_candidate_generation_or_a_verdict(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    withdrawn = FINDING.model_copy(update={"hypotheses": [], "termination_reason": "accepted"})
    verifier = FakeVerifier()
    result = await run(
        spec,
        index,
        FakeProvider([finding(["FN-bad"], ["chunk"]), withdrawn, proposal_for(PATCH)]),
        profile=profile,
        engine=verifier,
    )
    assert result.status == "insufficient_evidence"
    assert result.final_verdict is None and result.selected_patch is None
    assert result.attempts == [] and verifier.calls == []
    assert "generate" not in [e.get("stage") for e in events(result)]
