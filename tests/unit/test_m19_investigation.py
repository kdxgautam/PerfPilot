"""M19 investigation policy in the workflow: tool views, prompt, inline review, outcome-aware
hypothesis selection and policy compatibility. Scripted models and fake verifiers only."""

import difflib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_agent_recovery import run
from test_opportunities import profiled, report_from, solve_unused
from test_optimization import (
    SOURCE,
    FakeProvider,
    FakeVerifier,
    cite,
    fixture,
)

import perfpilot.agents.workflow as workflow
from perfpilot.agents import investigation_policy as policy
from perfpilot.agents.provider import MAX_TOOL_RESPONSE_BYTES
from perfpilot.profiling.opportunities import Graph, analyze
from perfpilot.schemas.benchmarking import Verdict
from perfpilot.schemas.optimization import (
    CandidateProposal,
    Hypothesis,
    HypothesisReview,
    InvestigationResult,
    InvestigationResultReviewed,
    WorkflowConfig,
)

CANONICAL = re.compile(r"\b[0-9a-f]{64}\b")
M19 = WorkflowConfig(investigation_policy="m19")


def patch_for(body):
    changed = SOURCE.replace("return sum(items)", body)
    return "diff --git a/src/algorithm.py b/src/algorithm.py\n" + "".join(
        difflib.unified_diff(
            SOURCE.splitlines(keepends=True),
            changed.splitlines(keepends=True),
            fromfile="a/src/algorithm.py",
            tofile="b/src/algorithm.py",
        )
    )


PATCHES = [patch_for(f"return sum(items) + {n} - {n}") for n in range(6)]


def real_profile(tmp_path):
    report = report_from(profiled(solve_unused, list(range(3000)), 0), tmp_path)
    return SimpleNamespace(status="succeeded", profile_id="profile", report=report), report


def setup(tmp_path, monkeypatch):
    spec, index, _, chunk = fixture(tmp_path)
    profile, report = real_profile(tmp_path)
    hotspot = analyze(report).chains[0].hotspot_id
    monkeypatch.setattr(workflow, "validate_snapshot", lambda *_: None)
    monkeypatch.setattr(workflow, "validate_profile", lambda *_: None)
    monkeypatch.setattr(
        workflow,
        "profile_plan",
        lambda *_: {
            "queries": [],
            "exclude": set(),
            "anchors": [{"chunk": chunk, "runtime": [{"function_id": hotspot}]}],
        },
    )
    return spec, index, profile, report


def hypothesis(hid, mechanism="m"):
    return Hypothesis(
        id=hid,
        observation="o",
        mechanism=mechanism,
        risk="",
        function_ids=["function"],
        chunk_ids=["chunk"],
    )


def reviewed(*hids):
    hypotheses = [hypothesis(h) for h in hids]
    return InvestigationResultReviewed(
        bottleneck="b",
        observations=[],
        hypotheses=hypotheses,
        uncertainty="",
        termination_reason="x",
        reviews=[
            HypothesisReview(
                hypothesis_id=h,
                category="eliminate",
                root_cause_or_symptom="root_cause",
                caller_purpose="caller needs a name only when parameters exist",
                preconditions="count == 0",
                expected_impact="up to 90% of 2.0 s cumulative",
                regression_risks="none known",
            )
            for h in hids
        ],
    )


class Script(FakeProvider):
    """Scripted outputs; investigation outputs may be callables of the prompt."""

    def __init__(self, outputs, calls=()):
        super().__init__(outputs)
        self.calls = list(calls)
        self.results = []
        self.schemas = []

    async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
        self.schemas.append(schema)
        if issubclass(schema, InvestigationResult) and self.calls:
            for name, make in self.calls:
                self.results.append(await tool(name, {"query": make(prompt)}))
            self.calls = []
        self.requests += 1
        self.prompts.append(prompt)
        self.call_limits.append((max_tools, max_requests))
        output = next(self.outputs)
        output = output(prompt) if callable(output) else output
        return schema.model_validate(cite(output, prompt).model_dump())


class Verdicts(FakeVerifier):
    def __init__(self, verdicts):
        super().__init__()
        self.verdicts = list(verdicts)

    async def verify_candidate(self, spec, patch, refresh_baseline=False):
        value = await super().verify_candidate(spec, patch, refresh_baseline)
        if not refresh_baseline:
            value.comparison.verdict = self.verdicts.pop(0)
        return value


def events(result):
    path = Path(result.report_artifact).with_name("events.jsonl")
    return [json.loads(line) for line in path.read_text().splitlines()]


def selections(result):
    return [
        (e["hypothesis"], e["reason"])
        for e in events(result)
        if e["event"] == "hypothesis_selected"
    ]


def proposal(hid, n):
    return CandidateProposal(
        hypothesis_id=hid, rationale="r", patch=PATCHES[n], preservation="p", risks=""
    )


def first_fn(prompt):
    return re.search(r"FN-[0-9a-f]{6}-\d{3}", prompt)[0]


# Tool views and prompt


async def test_m19_prompt_tools_and_schema(tmp_path, monkeypatch):
    spec, index, profile, report = setup(tmp_path, monkeypatch)
    provider = Script(
        [reviewed("H1"), proposal("H1", 0)],
        calls=[("get_profile", lambda p: ""), ("get_call_context", first_fn)],
    )
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=M19)
    assert result.status == "accepted"
    assert provider.schemas[0] is InvestigationResultReviewed
    prompt = provider.prompts[0]
    assert policy.POLICY in prompt and "Opportunity leads" in prompt
    assert "upstream_aggregation" in prompt and '"status": "inferred"' in prompt
    assert not CANONICAL.search(prompt)  # canonical runtime identifiers never reach the model
    top, context = provider.results
    assert set(top["value"]) == {"top_self_time", "top_repository_cumulative", "coverage", "note"}
    view = context["value"]
    assert set(view) >= {"callers", "callees", "upstream", "coverage", "self_recursive_edge"}
    costs = [e["edge_cumulative_seconds"] for e in view["callers"]]
    assert costs == sorted(costs, reverse=True)
    assert all(e["callee_id"].startswith("FN-") for e in view["callers"])
    assert not CANONICAL.search(json.dumps(provider.results))
    kinds = [e["event"] for e in events(result)]
    assert "opportunities" in kinds and "hypothesis_reviews" in kinds


async def test_m18_policy_keeps_m18_prompts_tools_and_schemas(tmp_path, monkeypatch):
    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    finding = reviewed("H1").canonical()
    provider = Script(
        [finding, proposal("H1", 0)],
        calls=[("get_profile", lambda p: ""), ("get_call_context", first_fn)],
    )
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier())
    assert result.status == "accepted"
    assert provider.schemas == [InvestigationResult, CandidateProposal]
    assert (
        policy.POLICY not in provider.prompts[0] and "Opportunity leads" not in provider.prompts[0]
    )
    assert "Inline review" not in provider.prompts[1]
    top, context = provider.results
    assert isinstance(top["value"], list) and isinstance(context["value"], list)
    kinds = {e["event"] for e in events(result)}
    assert not kinds & {"opportunities", "hypothesis_reviews", "hypothesis_selected"}
    assert "investigation_policy" not in json.dumps(events(result)[0])


async def test_reviews_stay_bound_through_reference_correction(tmp_path, monkeypatch):
    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    bad = reviewed("H1")
    bad = bad.model_copy(
        update={"hypotheses": [bad.hypotheses[0].model_copy(update={"function_ids": ["FN-x"]})]}
    )
    fixed = reviewed("H1").canonical()
    provider = Script([bad, fixed, proposal("H1", 0)])
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=M19)
    assert result.status == "accepted"
    assert provider.schemas[1] is InvestigationResult  # correction keeps the canonical schema
    record = next(e for e in events(result) if e["event"] == "hypothesis_reviews")
    assert record["reviewed"] == ["H1"] and record["advisory"] is True
    assert "review_written_before_reference_correction" in record["flags"]["H1"]
    assert "Inline review of this hypothesis" in provider.prompts[2]


# Outcome-aware selection through the workflow


async def test_inconclusive_then_untried_then_uncertain_retry(tmp_path, monkeypatch):
    spec, index, profile, report = setup(tmp_path, monkeypatch)

    def investigation(prompt):
        value = reviewed("H1", "H2")
        fns = re.findall(r"FN-[0-9a-f]{6}-\d{3}", prompt)
        h1, h2 = value.hypotheses
        value = value.model_copy(
            update={"hypotheses": [h1, h2.model_copy(update={"function_ids": [fns[0], fns[-1]]})]}
        )
        return value

    provider = Script([investigation, proposal("H1", 0), proposal("H2", 1), proposal("H1", 2)])
    verifier = Verdicts([Verdict.INCONCLUSIVE, Verdict.INCONCLUSIVE, Verdict.INCONCLUSIVE])
    result = await run(spec, index, provider, profile=profile, engine=verifier, config=M19)
    assert selections(result) == [
        ("H1", "first_supported"),
        ("H2", "untried_after_uncertain"),
        ("H1", "retry_after_measurement_uncertainty"),
    ]
    assert len(result.attempts) == 3  # the candidate cap is unchanged
    assert result.status == "candidate_budget"


async def test_no_improvement_prefers_untried_then_terminates_without_alternatives(
    tmp_path, monkeypatch
):
    spec, index, profile, _ = setup(tmp_path, monkeypatch)

    def two(prompt):
        value = reviewed("H1", "H2")
        fns = re.findall(r"FN-[0-9a-f]{6}-\d{3}", prompt)
        h1, h2 = value.hypotheses
        return value.model_copy(
            update={"hypotheses": [h1, h2.model_copy(update={"function_ids": [fns[0], fns[-1]]})]}
        )

    # After both fail to improve, reinvestigation returns the same evidence under new ids.
    def same_again(prompt):
        value = two(prompt)
        return value.model_copy(
            update={
                "hypotheses": [h.model_copy(update={"id": f"R{h.id}"}) for h in value.hypotheses],
                "reviews": [
                    r.model_copy(update={"hypothesis_id": f"R{r.hypothesis_id}"})
                    for r in value.reviews
                ],
            }
        )

    provider = Script([two, proposal("H1", 0), proposal("H2", 1), same_again])
    verifier = Verdicts([Verdict.NO_SIGNIFICANT_IMPROVEMENT, Verdict.PERFORMANCE_REGRESSION])
    result = await run(spec, index, provider, profile=profile, engine=verifier, config=M19)
    picked = selections(result)
    assert picked[:2] == [("H1", "first_supported"), ("H2", "untried_after_not_improving")]
    assert picked[2] == (None, "no_eligible_hypothesis")  # stable identity across reinvestigation
    assert result.status == "no_eligible_hypothesis"
    stages = [e.get("stage") for e in events(result) if e["event"] == "stage_started"]
    assert stages.count("investigate") == 2


async def test_invalid_patch_retries_the_same_hypothesis(tmp_path, monkeypatch):
    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    broken = CandidateProposal(
        hypothesis_id="H1", rationale="r", patch="not a diff\n", preservation="p", risks=""
    )
    provider = Script([reviewed("H1"), broken, proposal("H1", 0)])
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=M19)
    assert selections(result)[1] == ("H1", "retry_after_implementation_problem")
    assert result.status == "accepted"


async def test_duplicate_moves_to_an_alternative_or_stops(tmp_path, monkeypatch):
    spec, index, profile, _ = setup(tmp_path, monkeypatch)

    def three(prompt):
        value = reviewed("H1", "H2", "H3")
        fns = list(dict.fromkeys(re.findall(r"FN-[0-9a-f]{6}-\d{3}", prompt)))
        assert len(fns) >= 2
        evidence = [[fns[0]], [fns[0], fns[1]], [fns[1]]]
        return value.model_copy(
            update={
                "hypotheses": [
                    hyp.model_copy(update={"function_ids": ids})
                    for hyp, ids in zip(value.hypotheses, evidence, strict=True)
                ]
            }
        )

    provider = Script([three, proposal("H1", 0), proposal("H2", 0), proposal("H3", 1)])
    verifier = Verdicts([Verdict.INCONCLUSIVE, Verdict.INCONCLUSIVE])
    result = await run(spec, index, provider, profile=profile, engine=verifier, config=M19)
    assert selections(result) == [
        ("H1", "first_supported"),
        ("H2", "untried_after_uncertain"),
        ("H3", "untried_after_duplicate"),
    ]
    assert [a.verdict for a in result.attempts] == ["inconclusive", "invalid_patch", "inconclusive"]
    assert result.attempts[1].reason == "Duplicate candidate patch"

    # Without an eligible alternative a duplicate still ends the run, exactly as before.
    def two(prompt):
        value = three(prompt)
        return value.model_copy(
            update={"hypotheses": value.hypotheses[:2], "reviews": value.reviews[:2]}
        )

    provider = Script([two, proposal("H1", 0), proposal("H2", 0)])
    result = await run(
        spec,
        index,
        provider,
        profile=profile,
        engine=Verdicts([Verdict.NO_SIGNIFICANT_IMPROVEMENT]),
        config=M19,
    )
    assert result.status == "duplicate_candidate"


# Pure helpers


def h(hid, fns, chunks=("c",)):
    return Hypothesis(
        id=hid,
        observation="o",
        mechanism="m",
        risk="",
        function_ids=list(fns),
        chunk_ids=list(chunks),
    )


def test_selection_is_deterministic_and_identity_is_evidence_based():
    a, b = h("H1", ["f1"]), h("H2", ["f2"])
    renamed = h("X9", ["f1"])
    assert policy.hypothesis_key(a) == policy.hypothesis_key(renamed)
    assert policy.hypothesis_key(a) != policy.hypothesis_key(h("H1", ["f2"]))
    ka, kb = policy.hypothesis_key(a), policy.hypothesis_key(b)
    assert policy.select_hypothesis([a, b], {}, None) == (a, "first_supported")
    assert policy.select_hypothesis([a, b], {ka: ["implementation"]}, (ka, "implementation")) == (
        a,
        "retry_after_implementation_problem",
    )
    assert (
        policy.select_hypothesis([renamed, b], {ka: ["not_improving"]}, (ka, "not_improving"))[0]
        == b
    )
    history = {ka: ["not_improving"], kb: ["duplicate"]}
    assert policy.select_hypothesis([a, b], history, (kb, "duplicate")) == (
        None,
        "no_eligible_hypothesis",
    )
    assert policy.select_hypothesis([], {}, None) == (None, "no_eligible_hypothesis")
    for verdict, expected in [
        ("inconclusive", "uncertain"),
        ("baseline_invalid", "uncertain"),
        ("no_significant_improvement", "not_improving"),
        ("correctness_regression", "not_improving"),
        ("patch_rejected", "implementation"),
        ("duplicate", "duplicate"),
    ]:
        assert policy.outcome_class(verdict) == expected


def test_review_flags_are_advisory_and_bound_by_id(tmp_path):
    _, report = real_profile(tmp_path)
    graph = Graph(report)
    edge = next(e for e in report.edges if e.caller_id != e.callee_id)
    hypotheses = [h("H1", [edge.caller_id, edge.callee_id]), h("H2", [edge.callee_id])]
    base = reviewed("H1").reviews[0]
    reviews = [
        base,
        base.model_copy(update={"hypothesis_id": "H2", "expected_impact": "large"}),
        base.model_copy(update={"hypothesis_id": "H9"}),
        base,
    ]
    bound, flags = policy.bind_reviews(hypotheses, reviews, graph, {"H2"})
    assert set(bound) == {"H1", "H2"}
    assert flags["H1"] == ["duplicate_review"]
    assert set(flags["H2"]) == {
        "review_written_before_reference_correction",
        "no_cited_caller_callee_edge",
        "impact_without_measured_numbers",
    }
    assert flags["_result"] == ["review_for_unknown_hypothesis:H9"]
    _, missing = policy.bind_reviews(hypotheses, [], graph, set())
    assert missing == {"H1": ["missing_review"], "H2": ["missing_review"]}


def strict(schema, defs=None):
    defs = defs if defs is not None else schema.get("$defs", {})
    if "$ref" in schema:
        return strict(defs[schema["$ref"].split("/")[-1]], defs)
    if schema.get("type") == "object":
        assert schema.get("additionalProperties") is False, schema.get("title")
        assert set(schema.get("required", [])) == set(schema["properties"]), schema.get("title")
        for value in schema["properties"].values():
            strict(value, defs)
    if schema.get("type") == "array":
        strict(schema["items"], defs)
    for option in schema.get("anyOf", []):
        strict(option, defs)
    return True


def test_wire_schema_is_strict_and_canonical_schema_is_unchanged():
    assert strict(InvestigationResultReviewed.model_json_schema())
    assert set(InvestigationResult.model_fields) == {
        "bottleneck",
        "observations",
        "hypotheses",
        "uncertainty",
        "termination_reason",
    }
    wire = reviewed("H1")
    assert isinstance(wire.canonical(), InvestigationResult)
    assert type(wire.canonical()) is InvestigationResult


def test_views_are_bounded_for_large_profiles(tmp_path):
    # A wide synthetic graph: one hotspot with 60 callers and 60 callees.
    from test_opportunities import FILE

    root, leaf = (FILE, 1, "root"), (FILE, 2, "hot")
    rows = {root: (1, 1, 0.0, 9.0, {})}
    callers = {}
    for n in range(60):
        key = (FILE, 100 + n, f"caller_with_a_long_descriptive_name_{n}")
        rows[key] = (1, 1, 0.0, 0.1, {root: (1, 1, 0.0, 0.1)})
        callers[key] = (10, 10, 0.05, 0.05)
    rows[leaf] = (600, 600, 3.0, 6.0, callers)
    for n in range(60):
        rows[(FILE, 300 + n, f"callee_{n}")] = (
            600,
            600,
            0.05,
            0.05,
            {leaf: (600, 600, 0.05, 0.05)},
        )
    report = report_from(rows, tmp_path)
    graph = Graph(report)
    hot = next(f.identity.id for f in report.functions if f.identity.name == "hot")
    counter = iter(range(1, 10**6))
    refs = {}

    def expose(i):
        return refs.setdefault(i, f"FN-abcdef-{next(counter):03d}")

    view = policy.call_context_view(hot, graph, expose, lambda f: {"name": f.identity.name})
    size = len(json.dumps({"value": view}).encode())
    assert size <= MAX_TOOL_RESPONSE_BYTES and view["omitted_callers"] == 52
    leads = policy.leads_view(analyze(report), expose)
    assert len(json.dumps(leads).encode()) <= policy.MAX_LEADS_BYTES


def test_policy_text_is_task_independent():
    text = policy.POLICY.lower()
    for word in ("sympy", "sqlparse", "matrix", "symbol", "solve", "tau", "gauss"):
        assert word not in text


# Focused checks before the M19 commit


def test_distinct_mechanisms_on_identical_evidence_are_not_conflated():
    first = h("H1", ["f1"]).model_copy(update={"mechanism": "Skip the scan when unused"})
    second = h("H2", ["f1"]).model_copy(update={"mechanism": "Cache the scan result"})
    reworded_case = h("X1", ["f1"]).model_copy(update={"mechanism": "skip  the SCAN when unused"})
    assert policy.hypothesis_key(first) != policy.hypothesis_key(second)
    assert policy.hypothesis_key(first) == policy.hypothesis_key(reworded_case)
    key = policy.hypothesis_key(first)
    chosen, reason = policy.select_hypothesis(
        [first, second], {key: ["not_improving"]}, (key, "not_improving")
    )
    assert (chosen, reason) == (second, "untried_after_not_improving")


async def test_workflow_rotates_between_mechanisms_sharing_evidence(tmp_path, monkeypatch):
    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    finding = reviewed("H1", "H2")
    finding = finding.model_copy(
        update={
            "hypotheses": [
                finding.hypotheses[0].model_copy(update={"mechanism": "eliminate the call"}),
                finding.hypotheses[1].model_copy(update={"mechanism": "reuse the result"}),
            ]
        }
    )
    provider = Script([finding, proposal("H1", 0), proposal("H2", 1)])
    verifier = Verdicts([Verdict.NO_SIGNIFICANT_IMPROVEMENT, Verdict.INCONCLUSIVE])
    result = await run(spec, index, provider, profile=profile, engine=verifier, config=M19)
    assert selections(result)[:2] == [
        ("H1", "first_supported"),
        ("H2", "untried_after_not_improving"),
    ]
    tools = [e for e in events(result) if e["event"] == "tool"]
    assert all("response_bytes" not in e for e in tools)  # this script made no tool calls


async def test_m19_tool_events_record_response_bytes(tmp_path, monkeypatch):
    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    provider = Script(
        [reviewed("H1"), proposal("H1", 0)],
        calls=[("get_profile", lambda p: ""), ("get_call_context", first_fn)],
    )
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=M19)
    sizes = [e["response_bytes"] for e in events(result) if e["event"] == "tool"]
    assert sizes == [len(json.dumps(r, ensure_ascii=True)) for r in provider.results]


async def test_tool_history_exhaustion_is_explicit_and_bounded_under_m19_schema(tmp_path):
    from test_superlinked_provider import Raw, completion, provider, tool_call

    from perfpilot.agents.provider import EXHAUSTED_TOOLS_INSTRUCTION, MAX_TOOL_HISTORY_BYTES

    big = {"value": {"rows": ["x" * 1000] * 15}}  # about 15 KiB, under the per-response limit
    calls = [tool_call(f"c{n}", "get_profile", '{"runtime_id":""}') for n in range(5)]
    wire = reviewed("H1").model_dump()
    wire["hypotheses"][0]["function_ids"] = ["FN-abcdef-001"]
    wire["hypotheses"][0]["chunk_ids"] = ["SRC-abcdef-001"]
    model, client = provider(
        tmp_path,
        [
            Raw(completion(calls=calls, finish="tool_calls"), {"X-SIE-Credits-Debited": "10"}),
            Raw(completion(content=json.dumps(wire)), {"X-SIE-Credits-Debited": "10"}),
        ],
    )
    denied, served = [], []

    async def tool(name, args):
        served.append(name)
        return big

    async def on_denied(name, argument, reason):
        denied.append(reason)

    model.on_tool_denied = on_denied
    answer = await model.respond("p", InvestigationResultReviewed, tool, ["get_profile"], 24, 4)
    assert isinstance(answer, InvestigationResultReviewed)
    outputs = [m for m in client.calls[1]["messages"] if m["role"] == "tool"]
    kept = sum(len(m["content"].encode()) for m in outputs)
    assert denied == ["tool_response_budget_exhausted", "tool_budget_exhausted"]
    assert kept <= MAX_TOOL_HISTORY_BYTES + 200  # three results plus a small error record
    assert json.loads(outputs[3]["content"])["error"] == "tool_response_budget_exhausted"
    assert json.loads(outputs[4]["content"])["error"] == "tool_budget_exhausted"
    # The fourth tool ran (its result exceeded the history limit and was withheld); the fifth
    # was never executed. Each counted against the tool budget.
    assert len(served) == 4
    assert EXHAUSTED_TOOLS_INSTRUCTION in client.calls[1]["messages"][-1]["content"]
    assert len(client.calls) == 2  # no further tool round after exhaustion
    await model.close()


class WireClient:
    """Fake Superlinked client: two tool rounds, then an M19 reviewed investigation answer."""

    def __init__(self, review=True):
        self.calls, self.review, self.closed = [], review, False
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(with_raw_response=SimpleNamespace(create=self.create))
        )

    async def create(self, **kwargs):
        from test_superlinked_provider import Raw, completion, tool_call

        self.calls.append(kwargs)
        text = json.dumps(kwargs["messages"])
        headers = {"X-SIE-Credits-Debited": "20"}
        fn = re.search(r"FN-[0-9a-f]{6}-\d{3}", text)[0]
        if "response_format" in kwargs:
            assert kwargs["response_format"]["json_schema"]["name"] == "investigationresultreviewed"
            src = re.search(r"SRC-[0-9a-f]{6}-\d{3}", text)[0]
            wire = reviewed("H1").model_dump()
            wire["hypotheses"][0].update(function_ids=[fn], chunk_ids=[src])
            if not self.review:
                wire["reviews"] = []
            return Raw(completion(content=json.dumps(wire)), headers)
        rounds = sum(1 for m in kwargs["messages"] if m["role"] == "tool")
        if rounds == 0:
            call = tool_call("c1", "get_profile", json.dumps({"runtime_id": fn}))
        elif rounds == 1:
            src = re.search(r"SRC-[0-9a-f]{6}-\d{3}", text)[0]
            call = tool_call("c2", "read_source", json.dumps({"source_ref": src}))
        else:
            return Raw(completion(content="done"), headers)
        return Raw(completion(calls=[call], finish="tool_calls"), headers)

    async def close(self):
        self.closed = True


@pytest.mark.parametrize("review", [True, False])
def test_m19_investigation_smoke_uses_the_wire_schema(tmp_path, capsys, review):
    from test_model_smoke import Smoke
    from test_model_smoke import approve as approve_smoke

    from perfpilot.agents.combined_budget import CombinedCeiling
    from perfpilot.agents.superlinked_provider import SuperlinkedProvider
    from perfpilot.cli.codes import ExitCode
    from perfpilot.evaluation.smoke import SmokeAuthorization, scenario_sha256

    smoke = Smoke(tmp_path)
    clients = []

    def make_provider(paths, auth):
        def make(contract, run_usd):
            clients.append(WireClient(review))
            return SuperlinkedProvider(
                "offline",
                contract,
                combined=CombinedCeiling(paths.retrieval / "index.sqlite", paths.ledger, 20.0),
                ledger=paths.ledger,
                run_limit=run_usd,
                cumulative_limit=auth.llm_cumulative_usd,
                client=clients[-1],
            )

        return make

    smoke.rt.make_provider = make_provider
    code, out = smoke.main(
        capsys, "--m19-investigation", "--model-contract", str(smoke.contract_files[0])
    )
    assert code == ExitCode.REFUSED
    manifest = Path(out["approval_request"]["manifest"])
    auth = SmokeAuthorization.model_validate_json(manifest.read_text())
    assert auth.mode == "m19_investigation" and auth.scenario_sha256 == scenario_sha256(auth.mode)
    assert auth.scenario_sha256 != scenario_sha256("full") and auth.total_usd <= 0.25
    code, result = smoke.main(capsys, "--approval", str(approve_smoke(manifest)))
    record = json.loads(Path(result["evidence"]).read_text())["models"][0]
    phase = record["phases"]["investigation"]
    assert (
        list(record["phases"]) == ["investigation"]
        and phase["schema"] == "InvestigationResultReviewed"
    )
    assert policy.POLICY in clients[0].calls[0]["messages"][0]["content"]
    if review:
        assert code == ExitCode.OK and phase["reviews_bound"] == ["H1"]
        assert phase["reference_problems"] == [] and result["summary"][0]["investigation_valid"]
    else:
        assert code == ExitCode.INCONCLUSIVE and not result["summary"][0]["investigation_valid"]
        assert phase["review_flags"] == {"H1": ["missing_review"]}
