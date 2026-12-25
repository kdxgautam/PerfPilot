"""M19 investigation policy: generic guidance, model-facing analyzer views, advisory review
flags and outcome-aware hypothesis selection.

Everything here is deterministic and task-independent. Nothing names a repository, a symbol
or a known change. Under ``investigation_policy="m18"`` none of it is used.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from perfpilot.profiling.opportunities import Graph, caller_chain, edge_measurement
from perfpilot.schemas.optimization import Hypothesis, HypothesisReview
from perfpilot.schemas.profiling import OpportunityReport

MAX_LEADS_BYTES = 4096
MAX_CONTEXT_EDGES = 8
UPSTREAM_DEPTH = 4
MAX_IMPLEMENTATION_RETRIES = 1

POLICY = (
    "Investigation policy. Explain why the expensive work happens before deciding how to make "
    "it faster. For a hotspot, use get_call_context to see its callers and callees with "
    "per-edge measurements, then read the callers' source to learn what result they need. "
    "Consider, in this order, whether the work can be: (1) eliminated in situations where its "
    "result is not needed; (2) performed fewer times; (3) done with a better algorithm or data "
    "structure; (4) safely reused; (5) made faster as an individual operation. A local "
    "optimization is the right answer when the cost is inherent to each call. Categories are "
    "optional; propose only hypotheses supported by evidence whose content you received. "
    "Opportunity leads are computed by the host from the aggregated profile graph: they are "
    "inferred questions, not facts about what is necessary or safe. A profile edge aggregates "
    "all calls between two functions; it is not one source-level call site, and caller chains "
    "are graph relationships, not observed execution paths. Return exactly one entry in "
    "reviews per hypothesis, with the same hypothesis_id: its category, whether it addresses a "
    "root cause or a symptom, the caller's purpose, the preconditions under which the change "
    "preserves behavior, the expected impact quoting measured numbers, and regression risks."
)

IMPLEMENTATION = {"invalid_patch", "patch_rejected", "execution_error", "verification_error"}
NOT_IMPROVING = {
    "correctness_regression",
    "performance_regression",
    "no_significant_improvement",
}
UNCERTAIN = {"inconclusive", "baseline_invalid"}


def outcome_class(verdict: str) -> str:
    """Measurement uncertainty is kept apart from demonstrated lack of improvement."""
    if verdict == "duplicate":
        return "duplicate"
    if verdict in IMPLEMENTATION:
        return "implementation"
    if verdict in NOT_IMPROVING:
        return "not_improving"
    if verdict in UNCERTAIN:
        return "uncertain"
    return "other"


def hypothesis_key(hypothesis: Hypothesis) -> str:
    """Identity of one optimization idea: its canonical cited evidence plus its mechanism text
    (case and whitespace normalized), independent of the model's id label.

    Distinct mechanisms citing identical evidence stay distinct. A reinvestigation that returns
    the same evidence and mechanism under another label is recognized; a reworded mechanism
    counts as a new idea, and duplicate detection still refuses an identical patch."""
    mechanism = " ".join(hypothesis.mechanism.lower().split())
    data = [sorted(hypothesis.function_ids), sorted(hypothesis.chunk_ids), mechanism]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def select_hypothesis(
    hypotheses: list[Hypothesis],
    history: dict[str, list[str]],
    last: tuple[str, str] | None,
) -> tuple[Hypothesis | None, str]:
    """Deterministic choice for the next candidate, with a journaled reason.

    ``history`` maps hypothesis keys to outcome classes of earlier attempts; ``last`` is the
    key and outcome class of the previous attempt.
    """
    unique: list[Hypothesis] = []
    seen: set[str] = set()
    for hypothesis in hypotheses:
        key = hypothesis_key(hypothesis)
        if key not in seen:
            seen.add(key)
            unique.append(hypothesis)
    if (
        last
        and last[1] == "implementation"
        and history.get(last[0], []).count("implementation") <= MAX_IMPLEMENTATION_RETRIES
    ):
        for hypothesis in unique:
            if hypothesis_key(hypothesis) == last[0]:
                return hypothesis, "retry_after_implementation_problem"
    eligible = [
        h
        for h in unique
        if "not_improving" not in history.get(hypothesis_key(h), [])
        and history.get(hypothesis_key(h), []).count("implementation") <= MAX_IMPLEMENTATION_RETRIES
    ]
    untried = [h for h in eligible if not history.get(hypothesis_key(h))]
    if untried:
        reason = "first_supported" if last is None else f"untried_after_{last[1]}"
        return untried[0], reason
    retry = [
        h
        for h in eligible
        if set(history.get(hypothesis_key(h), [])) <= {"uncertain", "implementation"}
    ]
    if retry:
        return retry[0], "retry_after_measurement_uncertainty"
    return None, "no_eligible_hypothesis"


def bind_reviews(
    hypotheses: list[Hypothesis],
    reviews: list[HypothesisReview],
    graph: Graph,
    corrected: set[str],
) -> tuple[dict[str, HypothesisReview], dict[str, list[str]]]:
    """Attach reviews to hypotheses by id and compute advisory flags (never rejections)."""
    ids = {h.id for h in hypotheses}
    bound: dict[str, HypothesisReview] = {}
    flags: dict[str, list[str]] = {h.id: [] for h in hypotheses}
    flags["_result"] = []
    for review in reviews:
        if review.hypothesis_id not in ids:
            flags["_result"].append(f"review_for_unknown_hypothesis:{review.hypothesis_id[:40]}")
        elif review.hypothesis_id in bound:
            flags[review.hypothesis_id].append("duplicate_review")
        else:
            bound[review.hypothesis_id] = review
    for hypothesis in hypotheses:
        found = bound.get(hypothesis.id)
        if found is None:
            flags[hypothesis.id].append("missing_review")
            continue
        review = found
        if hypothesis.id in corrected:
            flags[hypothesis.id].append("review_written_before_reference_correction")
        cited = set(hypothesis.function_ids)
        connected = any(
            e.caller_id in cited and e.callee_id in cited and e.caller_id != e.callee_id
            for e in graph.report.edges
        )
        if review.category in {"eliminate", "reduce_repetition", "reuse"} and not connected:
            flags[hypothesis.id].append("no_cited_caller_callee_edge")
        if not any(ch.isdigit() for ch in review.expected_impact):
            flags[hypothesis.id].append("impact_without_measured_numbers")
    return bound, {k: v for k, v in flags.items() if v}


def leads_view(report: OpportunityReport, expose: Callable[[str], str]) -> dict[str, Any]:
    """Model-facing analyzer output: FN references only, bounded to MAX_LEADS_BYTES."""
    leads = [
        {
            "kind": lead.kind,
            "category_hint": lead.category_hint,
            "functions": [expose(i) for i in lead.function_ids],
            "measured": lead.measured,
            "question": lead.question,
            "status": lead.status,
        }
        for lead in report.leads
    ]
    view = {
        "coverage": report.coverage.model_dump(),
        "leads": leads,
        "limitations": report.limitations,
    }
    while leads and len(json.dumps(view).encode()) > MAX_LEADS_BYTES:
        leads.pop()
    if len(json.dumps(view).encode()) > MAX_LEADS_BYTES:
        view["limitations"] = report.limitations[:1]
    return view


def edge_view(edge: Any, graph: Graph, expose: Callable[[str], str]) -> dict[str, Any]:
    value = edge_measurement(edge, graph.functions).model_dump()
    value["caller_id"] = expose(edge.caller_id)
    value["callee_id"] = expose(edge.callee_id)
    return value


def call_context_view(
    identifier: str,
    graph: Graph,
    expose: Callable[[str], str],
    function: Callable[[Any], dict[str, Any]],
) -> dict[str, Any]:
    """Separate sorted callers and callees, the self-recursive edge, bounded upstream context
    and the coverage that limits all of them."""
    callers, callees = graph.callers(identifier), graph.callees(identifier)
    recursive = [e for e in graph.incoming[identifier] if e.caller_id == identifier]
    chain = caller_chain(graph, identifier, UPSTREAM_DEPTH)
    upstream = [
        {
            **h.model_dump(),
            "caller_id": expose(h.caller_id),
            "callee_id": expose(h.callee_id),
        }
        for h in chain.hops
    ]
    report = graph.report
    return {
        "function": function(graph.functions[identifier]),
        "callers": [edge_view(e, graph, expose) for e in callers[:MAX_CONTEXT_EDGES]],
        "callees": [edge_view(e, graph, expose) for e in callees[:MAX_CONTEXT_EDGES]],
        "self_recursive_edge": edge_view(recursive[0], graph, expose) if recursive else None,
        "omitted_callers": max(0, len(callers) - MAX_CONTEXT_EDGES),
        "omitted_callees": max(0, len(callees) - MAX_CONTEXT_EDGES),
        "callers_missing_from_report": graph.missing_callers(identifier),
        "upstream": {"hops": upstream, "tied_callers": chain.tied_callers, "stop": chain.stop},
        "coverage": {
            "truncated": report.truncated,
            "retained_self_time_coverage": report.retained_self_time_coverage,
        },
        "note": "Edges aggregate all calls between two functions. Upstream hops follow the "
        "dominant caller edge one at a time; their shares cannot be multiplied.",
    }
