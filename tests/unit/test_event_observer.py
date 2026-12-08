import asyncio
import difflib
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_optimization import cite, shown

import perfpilot.agents.workflow as workflow
from perfpilot.agents.workflow import run_optimization
from perfpilot.execution.artifacts import ArtifactManager, observe_events
from perfpilot.schemas.benchmarking import BenchmarkSpec, Verdict
from perfpilot.schemas.execution import EnvironmentConfig
from perfpilot.schemas.optimization import CandidateProposal, Hypothesis, InvestigationResult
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
PROPOSAL = CandidateProposal(
    hypothesis_id="h1", rationale="r", patch=PATCH, preservation="p", risks=""
)
ID = "a" * 32


class FakeProvider:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.requests = 0
        self.usage = []

    async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
        self.requests += 1
        await tool("read_source", {"query": shown(prompt, "SRC")})
        self.usage.append({"input": 11, "output": 7})
        return schema.model_validate(cite(next(self.outputs), prompt))


class FakeVerifier:
    def __init__(self, delay=0.0):
        self.delay = delay

    async def establish_baseline(self, spec):
        return SimpleNamespace(
            valid=True,
            baseline_id="b",
            cache_hit=False,
            correctness=SimpleNamespace(passed=5),
            performance=SimpleNamespace(median=0.25, cv=0.01),
        )

    async def verify_candidate(self, spec, patch, refresh_baseline=False):
        await asyncio.sleep(self.delay)
        return SimpleNamespace(
            patch_digest=hashlib.sha256(patch.encode()).hexdigest(),
            comparison=SimpleNamespace(
                verdict=Verdict.ACCEPTED,
                reasons=["ok"],
                speedup=1.5,
                observed_speedup_band=(1.4, 1.6),
            ),
            correctness=SimpleNamespace(passed=5, failed=0),
            artifacts={"report": "/host/path/report.json"},
        )


def setup(tmp_path, monkeypatch):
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
    function = SimpleNamespace(identity=SimpleNamespace(id="function", name="calculate"))
    profile = SimpleNamespace(
        status="succeeded", profile_id="profile", report=SimpleNamespace(functions=[function])
    )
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
    return spec, index, profile


async def test_observer_sees_persisted_records_in_order(tmp_path):
    seen = []
    manager = ArtifactManager(tmp_path, ID, [])
    with observe_events(lambda journal, record: seen.append((journal, record))):
        await manager.event("first", value=1)
        await manager.event("second", value=2)
    await manager.event("after_observer")
    lines = [json.loads(x) for x in (tmp_path / ID / ID / "events.jsonl").read_text().splitlines()]
    assert [r for _, r in seen] == lines[:2]
    assert {j for j, _ in seen} == {ID}
    assert len(lines) == 3


async def test_observer_receives_redacted_copy(tmp_path):
    seen = []
    manager = ArtifactManager(tmp_path, ID, ["secret-value"])
    with observe_events(lambda _, record: seen.append(record)):
        await manager.event("x", detail="token secret-value")
    assert seen[0]["detail"] == "token [REDACTED]"
    seen[0]["detail"] = "mutated"
    assert "mutated" not in (tmp_path / ID / ID / "events.jsonl").read_text()


async def test_raising_observer_cannot_change_persistence(tmp_path):
    def broken(journal, record):
        raise RuntimeError("renderer failed")

    manager = ArtifactManager(tmp_path, ID, [])
    with observe_events(broken):
        await manager.event("kept")
    assert '"event": "kept"' in (tmp_path / ID / ID / "events.jsonl").read_text()


async def test_observer_is_scoped_to_its_task(tmp_path):
    seen = []

    async def observed():
        with observe_events(lambda _, record: seen.append(record["event"])):
            await ArtifactManager(tmp_path, "b" * 32, []).event("inside")
            await asyncio.sleep(0.01)

    async def other():
        await asyncio.sleep(0.005)
        await ArtifactManager(tmp_path, "c" * 32, []).event("outside")

    await asyncio.gather(observed(), other())
    assert seen == ["inside"]


async def test_workflow_events_reach_observer_through_langgraph(tmp_path, monkeypatch):
    spec, index, profile = setup(tmp_path, monkeypatch)
    seen = []
    with observe_events(lambda _, record: seen.append(record)):
        result = await run_optimization(
            spec, index, FakeProvider([FINDING, PROPOSAL]), profile=profile, engine=FakeVerifier()
        )
    assert result.status == "accepted"
    kinds = [r["event"] for r in seen]
    journal = Path(result.report_artifact).with_name("events.jsonl").read_text().splitlines()
    assert [json.loads(line) for line in journal] == seen
    assert kinds[0] == "prepare" and kinds[-1] == "run_completed"
    starts = [r["stage"] for r in seen if r["event"] == "stage_started"]
    assert starts == ["baseline", "profile", "investigate", "generate", "verify", "final_verify"]
    baseline = next(r for r in seen if r["event"] == "baseline")
    assert baseline["tests_passed"] == 5 and baseline["median_seconds"] == 0.25
    verification = next(r for r in seen if r["event"] == "verification")
    assert verification["speedup"] == 1.5 and verification["observed_speedup_band"] == [1.4, 1.6]
    assert verification["tests_passed"] == 5
    tool = next(r for r in seen if r["event"] == "tool")
    assert tool["result"] == {"path": "src/algorithm.py", "line": 1, "characters": len(SOURCE)}
    responses = [r for r in seen if r["event"] == "model_response"]
    assert [r["phase"] for r in responses] == ["investigation", "generation"]
    assert set(responses[0]) == {
        "event",
        "at",
        "phase",
        "response_type",
        "requests",
        "elapsed_seconds",
        "tokens",
    }
    assert responses[0]["tokens"] == {"input": 11, "output": 7}
    completed = seen[-1]
    assert completed["status"] == "accepted" and completed["final_verdict"] == "accepted"


async def test_raising_observer_leaves_workflow_outcome_unchanged(tmp_path, monkeypatch):
    spec, index, profile = setup(tmp_path, monkeypatch)

    def broken(journal, record):
        raise RuntimeError("renderer failed")

    with observe_events(broken):
        observed = await run_optimization(
            spec, index, FakeProvider([FINDING, PROPOSAL]), profile=profile, engine=FakeVerifier()
        )
    plain = await run_optimization(
        spec, index, FakeProvider([FINDING, PROPOSAL]), profile=profile, engine=FakeVerifier()
    )
    assert observed.status == plain.status == "accepted"
    assert observed.final_speedup == plain.final_speedup
    lines = Path(observed.report_artifact).with_name("events.jsonl").read_text().splitlines()
    assert json.loads(lines[-1])["event"] == "run_completed"


async def test_deadline_exit_records_stage_skipped(tmp_path, monkeypatch):
    spec, index, profile = setup(tmp_path, monkeypatch)
    from perfpilot.schemas.optimization import WorkflowConfig

    result = await run_optimization(
        spec,
        index,
        FakeProvider([]),
        profile=profile,
        engine=FakeVerifier(),
        config=WorkflowConfig(deadline_seconds=100, final_reserve_seconds=50),
    )
    assert result.status == "deadline_before_baseline"
    events = Path(result.report_artifact).with_name("events.jsonl").read_text()
    assert '"event": "stage_skipped"' in events and '"stage": "baseline"' in events
    assert '"event": "stage_started"' not in events


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("get_profile", [{"identity": {"name": "f"}}], {"functions": 1, "top": "f"}),
        ("get_call_context", [{}, {}], {"edges": 2}),
        ("lookup_symbol", [], {"matches": 0}),
        (
            "search_code",
            {"status": "ok", "method": "bm25", "hits": [{"path": "src/a.py"}]},
            {"status": "ok", "method": "bm25", "hits": 1, "top_path": "src/a.py"},
        ),
        ("read_source", {"bad": 1}, {}),
    ],
)
def test_tool_summary_contains_counts_not_source(name, value, expected):
    assert workflow.tool_summary(name, value) == expected
