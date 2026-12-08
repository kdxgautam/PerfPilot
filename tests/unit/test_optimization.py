import asyncio
import difflib
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import perfpilot.agents.workflow as workflow
from perfpilot.agents.workflow import run_optimization, validate_candidate
from perfpilot.schemas.benchmarking import BenchmarkSpec, Verdict
from perfpilot.schemas.execution import EnvironmentConfig
from perfpilot.schemas.optimization import (
    CandidateProposal,
    Hypothesis,
    InvestigationResult,
    WorkflowConfig,
)
from perfpilot.schemas.retrieval import RetrievalConfig

SOURCE = "def calculate(items):\n    return sum(items)\n"
CHANGED = "def calculate(items):\n    return sum(x for x in items)\n"
PATCH = "diff --git a/src/algorithm.py b/src/algorithm.py\n" + "".join(
    difflib.unified_diff(
        SOURCE.splitlines(keepends=True),
        CHANGED.splitlines(keepends=True),
        fromfile="a/src/algorithm.py",
        tofile="b/src/algorithm.py",
    )
)


REFERENCE = re.compile(r"\b(FN|SRC|DEF)-[0-9a-f]{6}-\d{3,4}\b")


def shown(prompt, kind):
    """The first reference of a kind that the host put in the prompt."""
    return next(m[0] for m in REFERENCE.finditer(prompt) if m[1] == kind)


def cite(value, prompt):
    """Scripted outputs use the placeholders "function" and "chunk"; a model sees references."""
    if not isinstance(value, InvestigationResult):
        return value
    names = {"function": "FN", "chunk": "SRC"}
    return value.model_copy(
        update={
            "hypotheses": [
                h.model_copy(
                    update={
                        field: [
                            shown(prompt, names[i]) if i in names else i for i in getattr(h, field)
                        ]
                        for field in ("function_ids", "chunk_ids")
                    }
                )
                for h in value.hypotheses
            ]
        }
    )


class FakeProvider:
    def __init__(self, outputs, deny_tool=False):
        self.outputs = iter(outputs)
        self.requests = 0
        self.prompts = []
        self.call_limits = []
        self.deny_tool = deny_tool

    async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
        if self.deny_tool and schema is InvestigationResult:
            assert (await tool("get_call_context", {"query": "missing"}))["error"] == (
                "REF_MALFORMED"
            )
            assert (await tool("read_source", {"query": "missing"}))["error"] == "REF_MALFORMED"
        self.requests += 1
        self.prompts.append(prompt)
        self.call_limits.append((max_tools, max_requests))
        return schema.model_validate(cite(next(self.outputs), prompt))


class FakeVerifier:
    def __init__(self, final=Verdict.ACCEPTED):
        self.calls = []
        self.final = final

    async def establish_baseline(self, spec):
        return SimpleNamespace(valid=True, baseline_id="original", cache_hit=False)

    async def verify_candidate(self, spec, patch, refresh_baseline=False):
        self.calls.append((patch, refresh_baseline))
        verdict = self.final if refresh_baseline else Verdict.ACCEPTED
        return SimpleNamespace(
            patch_digest=hashlib.sha256(patch.encode()).hexdigest(),
            comparison=SimpleNamespace(verdict=verdict, reasons=[verdict.value], speedup=1.1),
            artifacts={"report": "offline-report"},
        )


def fixture(tmp_path):
    spec = BenchmarkSpec(
        benchmark_id="algorithm",
        repository="fixture",
        revision="one",
        environment=EnvironmentConfig(
            image="fixture", repository_dir="/testbed", artifact_dir=tmp_path
        ),
        workload_source="def workload(): pass\n",
        test_commands=[["tests/test_algorithm.py"]],
    )
    chunk = SimpleNamespace(
        id="chunk", definition_id="definition", path="src/algorithm.py", source=SOURCE, start_line=1
    )
    index = SimpleNamespace(
        id="index",
        config=RetrievalConfig(),
        manifest=SimpleNamespace(state="ready"),
        snapshot=SimpleNamespace(files=[SimpleNamespace(path="src/algorithm.py", editable=True)]),
        by_id={"chunk": chunk},
        chunks=[chunk],
        lookup=lambda **kwargs: [chunk] if kwargs.get("chunk_id") == "chunk" else [],
    )
    function = SimpleNamespace(identity=SimpleNamespace(id="function"))
    profile = SimpleNamespace(
        status="succeeded",
        profile_id="profile",
        report=SimpleNamespace(functions=[function]),
    )
    return spec, index, profile, chunk


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", ["ready", "Returned at the user requested stop"])
async def test_accepted_patch_requires_fresh_verification(tmp_path, monkeypatch, claim):
    spec, index, profile, chunk = fixture(tmp_path)
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    monkeypatch.setattr(
        workflow,
        "profile_plan",
        lambda *_: {
            "queries": [],
            "exclude": set(),
            "anchors": [{"chunk": chunk, "runtime": [{"function_id": "function"}]}],
        },
    )
    finding = InvestigationResult(
        bottleneck="Repeated work",
        observations=["One function"],
        hypotheses=[
            Hypothesis(
                id="h1",
                observation="Repeated work",
                mechanism="Less work",
                risk="None",
                function_ids=["function"],
                chunk_ids=["chunk"],
            )
        ],
        uncertainty="",
        termination_reason=claim,
    )
    proposal = CandidateProposal(
        hypothesis_id="h1", rationale="Less work", patch=PATCH, preservation="same sum", risks=""
    )
    verifier = FakeVerifier()

    provider = FakeProvider([finding, proposal], deny_tool=True)
    result = await run_optimization(
        spec,
        index,
        provider,
        profile=profile,
        engine=verifier,
        config=WorkflowConfig(deadline_seconds=1200),
    )
    assert result.status == "accepted"
    assert result.investigation.termination_reason == "evidence_ready"
    assert finding.termination_reason == claim
    assert result.selected_patch == PATCH
    assert verifier.calls == [(PATCH, False), (PATCH, True)]
    assert Path(result.report_artifact).exists()
    assert Path(result.attempts[0].patch_artifact).read_text() == PATCH
    assert result.final_verification_artifact == "offline-report"
    assert provider.call_limits == [(24, 4), (12, 5)]
    assert provider.call_limits[0][1] <= WorkflowConfig().model_requests - 8
    events = Path(result.report_artifact).with_name("events.jsonl").read_text()
    assert events.count('"event": "tool_denied"') == 2
    assert claim in events and '"authoritative": false' in events

    failed = FakeVerifier(final=Verdict.BASELINE_INVALID)
    result = await run_optimization(
        spec,
        index,
        FakeProvider([finding, proposal]),
        profile=profile,
        engine=failed,
    )
    assert result.status == "final_verification_failed"
    assert result.selected_patch is None


@pytest.mark.asyncio
async def test_generation_phase_denies_tools_outside_its_allowlist(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    monkeypatch.setattr(
        workflow,
        "profile_plan",
        lambda *_: {
            "queries": [],
            "exclude": set(),
            "anchors": [{"chunk": chunk, "runtime": [{"function_id": "function"}]}],
        },
    )
    searched = []

    async def search(query, retrieval, limit, exclude=None):
        searched.append(query)
        return SimpleNamespace(status="ok", actual_method="bm25", hits=[])

    index.search = search
    outputs = {}

    async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
        if schema is CandidateProposal:
            outputs["names"] = tool_names
            outputs["search"] = await tool("search_code", {"query": "paid"})
            outputs["profile"] = await tool("get_profile", {"query": ""})
            outputs["read"] = await tool("read_source", {"query": shown(prompt, "SRC")})
            outputs["source_ref"] = shown(prompt, "SRC")
        return await FakeProvider.respond(
            self, prompt, schema, tool, tool_names, max_tools, max_requests
        )

    # The offline live gate accepts the FakeProvider class name.
    provider_type = type("FakeProvider", (FakeProvider,), {"respond": respond})
    finding = InvestigationResult(
        bottleneck="b",
        observations=[],
        hypotheses=[
            Hypothesis(
                id="h1",
                observation="o",
                mechanism="m",
                risk="",
                function_ids=["function"],
                chunk_ids=["chunk"],
            )
        ],
        uncertainty="",
        termination_reason="x",
    )
    proposal = CandidateProposal(
        hypothesis_id="h1", rationale="r", patch=PATCH, preservation="p", risks=""
    )
    result = await run_optimization(
        spec, index, provider_type([finding, proposal]), profile=profile, engine=FakeVerifier()
    )
    denied = {"error": "Tool is not allowed in this phase"}
    assert outputs["names"] == ["lookup_symbol", "read_source"]
    assert outputs["search"] == denied
    assert outputs["profile"] == denied
    assert outputs["read"]["value"]["chunk_id"] == outputs["source_ref"]
    assert searched == []
    events = Path(result.report_artifact).with_name("events.jsonl").read_text()
    assert events.count("Tool is not allowed in this phase") == 2


@pytest.mark.asyncio
async def test_investigation_preserves_eight_model_requests_for_candidates(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    monkeypatch.setattr(
        workflow,
        "profile_plan",
        lambda *_: {"queries": [], "exclude": set(), "anchors": [{"chunk": chunk, "runtime": []}]},
    )
    provider = FakeProvider([])
    provider.requests = 12
    result = await run_optimization(
        spec, index, provider, profile=profile, engine=FakeVerifier()
    )
    assert result.status == "investigation_budget"
    assert provider.call_limits == []


@pytest.mark.asyncio
async def test_performance_feedback_returns_to_investigation(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    monkeypatch.setattr(
        workflow,
        "profile_plan",
        lambda *_: {
            "queries": [],
            "exclude": set(),
            "anchors": [{"chunk": chunk, "runtime": [{"function_id": "function"}]}],
        },
    )
    finding = InvestigationResult(
        bottleneck="Repeated work",
        observations=["One function"],
        hypotheses=[
            Hypothesis(
                id="h1",
                observation="Repeated work",
                mechanism="Less work",
                risk="None",
                function_ids=["function"],
                chunk_ids=["chunk"],
            )
        ],
        uncertainty="",
        termination_reason="ready",
    )
    second_patch = PATCH.replace("return sum(x for x in items)", "return sum(items, 0)")
    provider = FakeProvider(
        [
            finding,
            CandidateProposal(
                hypothesis_id="h1", rationale="x", patch=PATCH, preservation="x", risks=""
            ),
            finding,
            CandidateProposal(
                hypothesis_id="h1", rationale="y", patch=second_patch, preservation="y", risks=""
            ),
        ]
    )

    class SequencedVerifier(FakeVerifier):
        async def verify_candidate(self, spec, patch, refresh_baseline=False):
            value = await super().verify_candidate(spec, patch, refresh_baseline)
            if not refresh_baseline and len(self.calls) == 1:
                value.comparison.verdict = Verdict.PERFORMANCE_REGRESSION
                value.comparison.reasons = ["slower"]
            return value

    result = await run_optimization(
        spec, index, provider, profile=profile, engine=SequencedVerifier()
    )
    assert result.status == "accepted"
    assert [a.verdict for a in result.attempts] == ["performance_regression", "accepted"]
    assert "slower" in provider.prompts[2]
    assert result.selected_patch == second_patch


def test_patch_policy_uses_approved_snapshot(tmp_path):
    spec, index, _, _ = fixture(tmp_path)
    proposal = CandidateProposal(
        hypothesis_id="h1", rationale="x", patch=PATCH, preservation="x", risks=""
    )
    assert validate_candidate(proposal, index, spec, WorkflowConfig()) == ["src/algorithm.py"]
    index.snapshot.files[0].editable = False
    with pytest.raises(ValueError, match="outside the approved snapshot"):
        validate_candidate(proposal, index, spec, WorkflowConfig())


@pytest.mark.asyncio
async def test_invalid_diff_feedback_allows_correction(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    monkeypatch.setattr(
        workflow,
        "profile_plan",
        lambda *_: {
            "queries": [],
            "exclude": set(),
            "anchors": [{"chunk": chunk, "runtime": [{"function_id": "function"}]}],
        },
    )
    finding = InvestigationResult(
        bottleneck="Repeated work",
        observations=["One function"],
        hypotheses=[
            Hypothesis(
                id="h1",
                observation="Repeated work",
                mechanism="Less work",
                risk="None",
                function_ids=["function"],
                chunk_ids=["chunk"],
            )
        ],
        uncertainty="",
        termination_reason="ready",
    )
    invalid = PATCH.split("\n", 1)[1]
    provider = FakeProvider(
        [
            finding,
            CandidateProposal(
                hypothesis_id="h1", rationale="x", patch=invalid, preservation="x", risks=""
            ),
            CandidateProposal(
                hypothesis_id="h1", rationale="x", patch=PATCH, preservation="x", risks=""
            ),
        ]
    )
    result = await run_optimization(spec, index, provider, profile=profile, engine=FakeVerifier())
    assert result.status == "accepted"
    assert [a.verdict for a in result.attempts] == ["invalid_patch", "accepted"]
    assert "diff --git a/PATH b/PATH" in result.attempts[0].reason
    assert result.attempts[0].reason in provider.prompts[2]


@pytest.mark.asyncio
async def test_insufficient_or_unexposed_evidence_stops_before_candidate(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    monkeypatch.setattr(
        workflow,
        "profile_plan",
        lambda *_: {
            "queries": [],
            "exclude": set(),
            "anchors": [{"chunk": chunk, "runtime": [{"function_id": "function"}]}],
        },
    )
    empty = InvestigationResult(
        bottleneck="Unclear",
        observations=[],
        hypotheses=[],
        uncertainty="Need more evidence",
        termination_reason="insufficient_evidence",
    )
    provider = FakeProvider([empty])
    verifier = FakeVerifier()
    result = await run_optimization(spec, index, provider, profile=profile, engine=verifier)
    assert result.status == "insufficient_evidence"
    assert result.investigation == empty
    assert verifier.calls == []

    unexposed = SimpleNamespace(id="unexposed", definition_id="other", path="src/algorithm.py")
    index.by_id["unexposed"] = unexposed
    fabricated = empty.model_copy(
        update={
            "hypotheses": [
                Hypothesis(
                    id="h1",
                    observation="Claim",
                    mechanism="Unsupported",
                    risk="Unknown",
                    function_ids=["function"],
                    chunk_ids=["unexposed"],
                )
            ]
        }
    )
    # The unexposed chunk can never be cited; two corrections are allowed, then the run stops.
    provider = FakeProvider([fabricated, fabricated, fabricated])
    result = await run_optimization(spec, index, provider, profile=profile, engine=verifier)
    assert result.status == "insufficient_evidence"
    assert provider.requests == 3
    [hypothesis] = result.investigation.hypotheses
    assert hypothesis.chunk_ids == ["unexposed"]  # the rejected value is preserved, not repaired
    assert hypothesis.function_ids == ["function"]  # resolved references are canonical
    assert verifier.calls == []
    events = Path(result.report_artifact).with_name("events.jsonl").read_text()
    assert events.count('"event": "investigation_rejected"') == 3
    assert events.count('"event": "investigation_correction_requested"') == 2
    assert '"event": "investigation_denied"' in events and "correction_limit" in events


@pytest.mark.asyncio
async def test_exact_source_reference_and_enclosing_definition_continuation(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    long_source = SOURCE + "#" + "a" * 4500 + "\n"
    chunk.source = long_source
    chunk.definition_start = 1
    chunk.definition_end = 3
    index.snapshot.files[0].content = long_source
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    monkeypatch.setattr(
        workflow,
        "profile_plan",
        lambda *_: {
            "queries": [],
            "exclude": set(),
            "anchors": [{"chunk": chunk, "runtime": [{"function_id": "function"}]}],
        },
    )

    class SourceInspectProvider(FakeProvider):
        async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
            definition = shown(prompt, "DEF")
            first = await tool("read_source", {"query": definition})
            assert first["value"]["chunk_id"] == shown(prompt, "SRC")
            assert first["value"]["next_offset"] == 4096
            second = await tool("read_source", {"query": f"{definition}@4096"})
            assert second["value"]["next_offset"] is None
            assert first["value"]["source"] + second["value"]["source"] == long_source
            denied = await tool("read_source", {"query": "src/algorithm.py chunk"})
            assert denied["error"] == "REF_MALFORMED"
            return await super().respond(prompt, schema, tool, tool_names, max_tools, max_requests)

    empty = InvestigationResult(
        bottleneck="Unclear",
        observations=[],
        hypotheses=[],
        uncertainty="Need more evidence",
        termination_reason="insufficient_evidence",
    )
    result = await run_optimization(
        spec,
        index,
        SourceInspectProvider([empty]),
        profile=profile,
        engine=FakeVerifier(),
        live_approved=True,
    )
    assert result.status == "insufficient_evidence"
    events = Path(result.report_artifact).with_name("events.jsonl").read_text()
    assert events.count('"event": "tool"') == 2
    assert '"event": "tool_denied"' in events


FINDING = InvestigationResult(
    bottleneck="b",
    observations=[],
    hypotheses=[
        Hypothesis(
            id="h1",
            observation="o",
            mechanism="m",
            risk="",
            function_ids=["function"],
            chunk_ids=["chunk"],
        )
    ],
    uncertainty="",
    termination_reason="x",
)


def proposal_for(patch):
    return CandidateProposal(
        hypothesis_id="h1", rationale="r", patch=patch, preservation="p", risks=""
    )


def offline_plan(monkeypatch, chunk, queries=()):
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    monkeypatch.setattr(
        workflow,
        "profile_plan",
        lambda *_: {
            "queries": list(queries),
            "exclude": set(),
            "anchors": [{"chunk": chunk, "runtime": [{"function_id": "function"}]}],
        },
    )


class InitialVerdictVerifier(FakeVerifier):
    def __init__(self, initial):
        super().__init__()
        self.initial = initial

    async def verify_candidate(self, spec, patch, refresh_baseline=False):
        value = await super().verify_candidate(spec, patch, refresh_baseline)
        if not refresh_baseline:
            value.comparison.verdict = self.initial
        return value


@pytest.mark.asyncio
async def test_reinvestigation_skips_searches_that_exceed_remaining_sie_budget(
    tmp_path, monkeypatch
):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk, queries=["q1", "q2"])
    attempts = {"n": 0}
    searched = []

    async def search(query, retrieval, limit, exclude=None):
        searched.append(query)
        attempts["n"] += 2  # query encoding and reranking per logical search
        return SimpleNamespace(status="ok", actual_method="hybrid", hits=[])

    index.search = search
    index.store = SimpleNamespace(budget=lambda: {"http_attempts": attempts["n"]})
    retrieval = SimpleNamespace(max_attempts=2, approve=lambda documents, queries: None)
    provider = FakeProvider([FINDING, proposal_for(PATCH), FINDING, proposal_for(PATCH)])
    result = await run_optimization(
        spec,
        index,
        provider,
        profile=profile,
        retrieval=retrieval,
        engine=InitialVerdictVerifier(Verdict.NO_SIGNIFICANT_IMPROVEMENT),
        config=WorkflowConfig(sie_searches=6),
        live_approved=True,
    )
    assert result.status == "duplicate_candidate"
    assert result.error_type is None
    assert searched == ["q1", "q2"]
    assert attempts["n"] <= 6
    assert "skipped_budget" in provider.prompts[2]
    events = Path(result.report_artifact).with_name("events.jsonl").read_text()
    assert events.count('"event": "discovery_skipped"') == 2


@pytest.mark.asyncio
async def test_duplicate_detection_uses_post_image_across_context_variants(
    tmp_path, monkeypatch
):
    spec, index, profile, chunk = fixture(tmp_path)
    index.snapshot.files[0].content = SOURCE
    offline_plan(monkeypatch, chunk)
    variant = "diff --git a/src/algorithm.py b/src/algorithm.py\n" + "".join(
        difflib.unified_diff(
            SOURCE.splitlines(keepends=True),
            CHANGED.splitlines(keepends=True),
            fromfile="a/src/algorithm.py",
            tofile="b/src/algorithm.py",
            n=0,
        )
    )
    assert variant != PATCH
    assert workflow.post_image_digest(variant, index) == workflow.post_image_digest(PATCH, index)
    verifier = InitialVerdictVerifier(Verdict.INCONCLUSIVE)
    provider = FakeProvider([FINDING, proposal_for(PATCH), proposal_for(variant)])
    result = await run_optimization(spec, index, provider, profile=profile, engine=verifier)
    assert result.status == "duplicate_candidate"
    assert verifier.calls == [(PATCH, False)]
    assert [a.verdict for a in result.attempts] == ["inconclusive", "invalid_patch"]
    assert result.selected_patch is None


def test_post_image_digest_falls_back_when_diff_does_not_apply(tmp_path):
    _, index, _, _ = fixture(tmp_path)
    assert workflow.post_image_digest(PATCH, index) is None  # snapshot content unavailable
    index.snapshot.files[0].content = SOURCE
    assert workflow.post_image_digest(PATCH, index) is not None
    stale = PATCH.replace(" def calculate(items):", " def calculate(values):")
    assert workflow.post_image_digest(stale, index) is None
    assert workflow.post_image_digest(PATCH.rstrip("\n"), index) is None


@pytest.mark.asyncio
async def test_cancellation_writes_cancelled_result_and_propagates(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)
    started = asyncio.Event()

    class SlowVerifier(FakeVerifier):
        async def verify_candidate(self, spec, patch, refresh_baseline=False):
            started.set()
            await asyncio.sleep(30)

    task = asyncio.create_task(
        run_optimization(
            spec,
            index,
            FakeProvider([FINDING, proposal_for(PATCH)]),
            profile=profile,
            engine=SlowVerifier(),
        )
    )
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    [record] = list(tmp_path.rglob("result.json"))
    value = json.loads(record.read_text())
    assert value["status"] == "cancelled"
    assert value["selected_patch"] is None
    assert value["final_verdict"] is None
    assert [a["verdict"] for a in value["attempts"]] == ["verification_error"]
    assert '"event": "cancelled"' in record.with_name("events.jsonl").read_text()


@pytest.mark.asyncio
async def test_verifier_exception_records_validated_candidate(tmp_path, monkeypatch):
    spec, index, profile, chunk = fixture(tmp_path)
    offline_plan(monkeypatch, chunk)

    class FailingVerifier(FakeVerifier):
        async def verify_candidate(self, spec, patch, refresh_baseline=False):
            self.calls.append((patch, refresh_baseline))
            raise TimeoutError("verification stalled")

    verifier = FailingVerifier()
    result = await run_optimization(
        spec, index, FakeProvider([FINDING, proposal_for(PATCH)]), profile=profile, engine=verifier
    )
    assert result.status == "TimeoutError"
    assert result.selected_patch is None
    assert verifier.calls == [(PATCH, False)]
    [attempt] = result.attempts
    assert attempt.verdict == "verification_error"
    assert attempt.patch_digest == hashlib.sha256(PATCH.encode()).hexdigest()
    assert "verification stalled" in attempt.reason
    assert Path(attempt.patch_artifact).read_text() == PATCH


@pytest.mark.asyncio
@pytest.mark.parametrize("fresh", [False, True])
async def test_fresh_baseline_option_forces_a_new_measurement(tmp_path, monkeypatch, fresh):
    spec, index, profile, _ = fixture(tmp_path)
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    seen = []

    class Recording(FakeVerifier):
        async def establish_baseline(self, spec, **kwargs):
            seen.append(kwargs)
            return await super().establish_baseline(spec)

    await run_optimization(
        spec,
        index,
        FakeProvider([]),
        profile=profile,
        engine=Recording(),
        config=WorkflowConfig(fresh_baseline=fresh),
    )
    assert seen == ([{"force": True}] if fresh else [{}])
