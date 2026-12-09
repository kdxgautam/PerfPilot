"""M19 deterministic opportunity analysis over an existing cProfile report.

The input is the aggregated call graph that the profiler already records: per-function
primitive and total calls, self and cumulative seconds, and per-edge (caller → callee) calls
and seconds. The analysis reads it; nothing is re-measured and no model is involved.

Rules:

- Ordering is deterministic: every sort ends with the function's ``(runtime_filename, line,
  name)`` key.
- Self, cumulative and per-edge times are kept apart. Cumulative times of different functions
  overlap and are never added together. Profile-wide shares divide self time by the total self
  time only.
- An edge aggregates every call from one function to another. It is a graph relationship, not
  an observed execution trace, and not one source-level call site.
- A caller chain follows the dominant caller edge one hop at a time. Its per-hop shares cannot
  be multiplied into a path share, because cProfile records no path-level data.
- Recursion: self-edges are never walked, cycles stop the walk, and ratios that recursion makes
  meaningless are withheld with a note instead of being reported.
- Every lead is an inference (``status="inferred"``) phrased as a question. A lead never states
  that work is unnecessary or that a change is safe.
"""

from __future__ import annotations

import math
from typing import Any

from perfpilot.schemas.profiling import (
    CallerChain,
    EdgeMeasurement,
    FunctionProfile,
    OpportunityLead,
    OpportunityReport,
    ProfileCoverage,
    ProfileReport,
)

REPOSITORY_KINDS = {"repository_source", "repository_protected"}
MAX_DEPTH = 6
MAX_CHAINS = 3
MAX_LEADS = 6
TOP = 8
LOCAL_SELF_FRACTION = 0.2  # a function holding at least 20% of all self time
WEAK_ATTRIBUTION = 0.2  # the dominant caller edge carries < 20% of the callee's cumulative
REPETITION_RATIO = 100.0  # callee calls per primitive caller call
REPETITION_SHARE = 0.05  # edge cumulative at least 5% of total self time
UPSTREAM_SHARE = 0.5  # ancestor cumulative at least half of the hotspot's cumulative
UPSTREAM_CALL_RATIO = 0.01  # ancestor called at most 1% as often as the hotspot
DEPENDENCY_SHARE = 0.1
EPSILON = 1e-9
LIMITATIONS = [
    "Edges aggregate all calls between two functions; they are graph relationships, not "
    "observed execution paths or individual source-level call sites.",
    "Cumulative times of different functions overlap; they are never summed.",
    "Caller-chain shares are per hop; cProfile has no path-level data, so they cannot be "
    "multiplied into the share of time spent along a whole chain.",
    "calls_per_caller_call divides edge total calls by the caller's primitive calls; "
    "share_of_callee_cumulative divides edge cumulative seconds by the callee's cumulative "
    "seconds. Either is withheld when its denominator is zero or recursion makes it invalid.",
    "Leads are inferred questions for investigation. Profiling cannot show that work is "
    "unnecessary or that a change preserves behavior; only verification decides.",
]


def _key(function: FunctionProfile) -> tuple[str, int, str]:
    i = function.identity
    return i.runtime_filename, i.line, i.name


def _round(value: float) -> float:
    return float(f"{value:.6g}") if math.isfinite(value) else 0.0


def edge_measurement(edge: Any, functions: dict[str, FunctionProfile]) -> EdgeMeasurement:
    caller, callee = functions[edge.caller_id], functions[edge.callee_id]
    notes: list[Any] = []
    per_call = None
    if caller.primitive_calls == 0:
        notes.append("zero_denominator")
    elif edge.caller_id == edge.callee_id and edge.total_calls > caller.total_calls:
        notes.append("recursive_edge_exceeds_caller_calls")
    else:
        per_call = _round(edge.total_calls / caller.primitive_calls)
    share = None
    if callee.cumulative_seconds <= 0:
        if "zero_denominator" not in notes:
            notes.append("zero_denominator")
    elif edge.cumulative_seconds > callee.cumulative_seconds + EPSILON:
        # pstats counts recursive re-entry on edges; the share would exceed one.
        notes.append("recursive_edge_exceeds_callee_cumulative")
    else:
        share = _round(edge.cumulative_seconds / callee.cumulative_seconds)
    return EdgeMeasurement(
        caller_id=edge.caller_id,
        callee_id=edge.callee_id,
        edge_total_calls=edge.total_calls,
        edge_primitive_calls=edge.primitive_calls,
        edge_self_seconds=_round(edge.self_seconds),
        edge_cumulative_seconds=_round(edge.cumulative_seconds),
        calls_per_caller_call=per_call,
        share_of_callee_cumulative=share,
        ratio_notes=notes,
    )


class Graph:
    """Indexed view of one report; every list is sorted deterministically."""

    def __init__(self, report: ProfileReport) -> None:
        self.report = report
        self.functions = {f.identity.id: f for f in report.functions}
        self.incoming: dict[str, list[Any]] = {i: [] for i in self.functions}
        self.outgoing: dict[str, list[Any]] = {i: [] for i in self.functions}
        for edge in report.edges:
            if edge.caller_id in self.functions and edge.callee_id in self.functions:
                self.incoming[edge.callee_id].append(edge)
                self.outgoing[edge.caller_id].append(edge)
        for edges in (*self.incoming.values(), *self.outgoing.values()):
            edges.sort(key=self.edge_order)

    def edge_order(self, edge: Any) -> tuple[Any, ...]:
        return (
            -edge.cumulative_seconds,
            -edge.total_calls,
            _key(self.functions[edge.caller_id]),
            _key(self.functions[edge.callee_id]),
        )

    def callers(self, identifier: str) -> list[Any]:
        return [e for e in self.incoming[identifier] if e.caller_id != identifier]

    def callees(self, identifier: str) -> list[Any]:
        return [e for e in self.outgoing[identifier] if e.callee_id != identifier]

    def missing_callers(self, identifier: str) -> int:
        """Caller edges recorded by the profiler but not retained in this report."""
        return max(0, self.functions[identifier].caller_count - len(self.incoming[identifier]))

    def repository(self, identifier: str) -> bool:
        return self.functions[identifier].identity.source_kind in REPOSITORY_KINDS


def top_self(graph: Graph, limit: int = TOP) -> list[str]:
    ranked = sorted(graph.functions.values(), key=lambda f: (-f.self_seconds, _key(f)))
    return [f.identity.id for f in ranked[:limit]]


def top_repository_cumulative(graph: Graph, limit: int = TOP) -> list[str]:
    ranked = sorted(
        (f for f in graph.functions.values() if graph.repository(f.identity.id)),
        key=lambda f: (-f.cumulative_seconds, _key(f)),
    )
    return [f.identity.id for f in ranked[:limit]]


def caller_chain(graph: Graph, hotspot: str, max_depth: int = MAX_DEPTH) -> CallerChain:
    hops: list[EdgeMeasurement] = []
    tied: list[int] = []
    visited = {hotspot}
    current = hotspot
    stop = "max_depth"
    for _ in range(max_depth):
        callers = graph.callers(current)
        if not callers:
            # A caller the profiler recorded but the bounded report dropped is not an entry.
            stop = "missing_edges" if graph.missing_callers(current) else "entry"
            break
        best = callers[0]
        tied.append(
            sum(
                1
                for e in callers[1:]
                if abs(e.cumulative_seconds - best.cumulative_seconds) <= EPSILON
                and e.total_calls == best.total_calls
            )
        )
        hop = edge_measurement(best, graph.functions)
        hops.append(hop)
        if best.caller_id in visited:
            stop = "cycle"
            break
        if hop.share_of_callee_cumulative is not None and (
            hop.share_of_callee_cumulative < WEAK_ATTRIBUTION
        ):
            stop = "weak_attribution"
            break
        visited.add(best.caller_id)
        current = best.caller_id
    return CallerChain(hotspot_id=hotspot, hops=hops, tied_callers=tied, stop=stop)  # type: ignore[arg-type]


def _self_fraction(graph: Graph, function: FunctionProfile) -> float:
    total = graph.report.total_profile_seconds
    return function.self_seconds / total if total > 0 else 0.0


def leads(graph: Graph, chains: list[CallerChain], limit: int = MAX_LEADS) -> list[OpportunityLead]:
    found: list[tuple[tuple[Any, ...], OpportunityLead]] = []
    total = graph.report.total_profile_seconds
    for rank, chain in enumerate(chains):
        hotspot = graph.functions[chain.hotspot_id]
        fraction = _self_fraction(graph, hotspot)
        if fraction >= LOCAL_SELF_FRACTION:
            found.append(
                (
                    (0, rank, _key(hotspot)),
                    OpportunityLead(
                        kind="local_hotspot",
                        category_hint="local",
                        function_ids=[chain.hotspot_id],
                        measured={
                            "self_seconds": _round(hotspot.self_seconds),
                            "self_time_fraction": _round(fraction),
                            "total_calls": hotspot.total_calls,
                        },
                        question="Is the cost inherent to each call of this function, so that "
                        "a faster implementation of the operation itself is the right change?",
                    ),
                )
            )
        # The nearest repository ancestor on the chain whose cumulative time is comparable to
        # the hotspot's while it runs far less often. Overlap, not containment, is measured.
        for position, hop in enumerate(chain.hops):
            ancestor = graph.functions[hop.caller_id]
            above = chain.hops[position + 1].caller_id if position + 1 < len(chain.hops) else None
            if (
                hop.caller_id != chain.hotspot_id
                and graph.repository(hop.caller_id)
                and hotspot.cumulative_seconds > 0
                and ancestor.cumulative_seconds >= UPSTREAM_SHARE * hotspot.cumulative_seconds
                and ancestor.primitive_calls <= max(1, UPSTREAM_CALL_RATIO * hotspot.total_calls)
            ):
                found.append(
                    (
                        (1, rank, _key(ancestor)),
                        OpportunityLead(
                            kind="upstream_aggregation",
                            category_hint="eliminate",
                            function_ids=[
                                *([above] if above and above != chain.hotspot_id else []),
                                hop.caller_id,
                                chain.hotspot_id,
                            ],
                            measured={
                                "ancestor_cumulative_seconds": _round(ancestor.cumulative_seconds),
                                "ancestor_primitive_calls": ancestor.primitive_calls,
                                "hotspot_cumulative_seconds": _round(hotspot.cumulative_seconds),
                                "hotspot_total_calls": hotspot.total_calls,
                                "chain_hops": len(chain.hops),
                            },
                            question="This rarely called ancestor lies on the hotspot's dominant "
                            "caller chain (listed after its own caller, when known). What result "
                            "does that caller need from it, and is all of the work beneath it "
                            "required to produce that result?",
                        ),
                    )
                )
                break
    seen_edges = set()
    for edge in graph.report.edges:
        if edge.caller_id == edge.callee_id or edge.caller_id not in graph.functions:
            continue
        if edge.callee_id not in graph.functions or (edge.caller_id, edge.callee_id) in seen_edges:
            continue
        seen_edges.add((edge.caller_id, edge.callee_id))
        m = edge_measurement(edge, graph.functions)
        share = edge.cumulative_seconds / total if total > 0 else 0.0
        if (
            m.calls_per_caller_call is not None
            and m.calls_per_caller_call >= REPETITION_RATIO
            and share >= REPETITION_SHARE
        ):
            found.append(
                (
                    (2, -edge.cumulative_seconds, graph.edge_order(edge)),
                    OpportunityLead(
                        kind="high_repetition",
                        category_hint="reduce_repetition",
                        function_ids=[edge.caller_id, edge.callee_id],
                        measured={
                            "calls_per_caller_call": m.calls_per_caller_call,
                            "edge_total_calls": edge.total_calls,
                            "edge_cumulative_seconds": _round(edge.cumulative_seconds),
                        },
                        question="The callee runs many times per call of this caller. Do the "
                        "repeated calls compute results that differ, or could one result be "
                        "reused without changing behavior?",
                    ),
                )
            )
        if (
            graph.repository(edge.caller_id)
            and not graph.repository(edge.callee_id)
            and share >= DEPENDENCY_SHARE
        ):
            found.append(
                (
                    (3, -edge.cumulative_seconds, graph.edge_order(edge)),
                    OpportunityLead(
                        kind="dependency_entry",
                        category_hint="algorithm",
                        function_ids=[edge.caller_id, edge.callee_id],
                        measured={
                            "edge_total_calls": edge.total_calls,
                            "edge_cumulative_seconds": _round(edge.cumulative_seconds),
                        },
                        question="Repository code enters expensive library or native work "
                        "here. Is the amount of work requested proportional to what the caller "
                        "needs?",
                    ),
                )
            )
    found.sort(key=lambda item: item[0])
    unique: list[OpportunityLead] = []
    for _, lead in found:
        # A lead whose functions are all covered by an earlier lead of the same kind adds nothing.
        if all(
            lead.kind != u.kind or not set(lead.function_ids) <= set(u.function_ids) for u in unique
        ):
            unique.append(lead)
    return unique[:limit]


def analyze(report: ProfileReport, profile_id: str = "") -> OpportunityReport:
    graph = Graph(report)
    hotspots = top_self(graph, MAX_CHAINS)
    chains = [caller_chain(graph, h) for h in hotspots]
    missing = any(graph.missing_callers(i) for i in graph.functions)
    return OpportunityReport(
        profile_id=profile_id,
        coverage=ProfileCoverage(
            truncated=report.truncated,
            truncation_reasons=list(report.truncation_reasons),
            omitted_functions=report.omitted_functions,
            omitted_edges=report.omitted_edges,
            retained_self_time_coverage=report.retained_self_time_coverage,
            ranking_scope=report.ranking_scope,
            partial=report.truncated or missing,
        ),
        top_self_time=top_self(graph),
        top_repository_cumulative=top_repository_cumulative(graph),
        chains=chains,
        leads=leads(graph, chains),
        limitations=LIMITATIONS,
    )
