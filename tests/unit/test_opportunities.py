"""M19 deterministic opportunity analysis. Real in-process cProfile runs on synthetic modules,
plus hand-built statistics for exact edge cases. No Docker, network or model."""

import cProfile
import json
import pstats

from test_profiling_unit import benchmark, envelope, location

from perfpilot.profiling import analysis
from perfpilot.profiling.engine import validate_report
from perfpilot.profiling.opportunities import LIMITATIONS, analyze, edge_measurement
from perfpilot.schemas.profiling import ProfileConfig

FILE = "/testbed/src/synthetic.py"


def relabel(stats):
    """Keep this module's functions, relabeled as repository source under /testbed."""

    def key(k):
        return (FILE, k[1], k[2])

    kept = {k for k in stats if k[0] == __file__}
    return {
        key(k): (*stats[k][:4], {key(c): v for c, v in stats[k][4].items() if c in kept})
        for k in kept
    }


def report_from(stats, tmp_path, config=None):
    spec = benchmark(tmp_path)
    config = config or ProfileConfig()
    locations = {
        key[0]: location("repository_source", "src/synthetic.py")
        if key[0] == FILE
        else location("builtin_native" if key[0] == "~" else "unknown_dynamic")
        for key in stats
    }
    raw = analysis.bounded_report(envelope(stats, spec, locations), config.model_dump()).decode()
    return validate_report(raw, spec, config, "/testbed")


def profiled(function, *args):
    profile = cProfile.Profile(subcalls=True, builtins=False)
    profile.enable()
    function(*args)
    profile.disable()
    return relabel(pstats.Stats(profile).stats)


def names(report, ids):
    by_id = {f.identity.id: f.identity.name for f in report.functions}
    return [by_id[i] for i in ids]


# Synthetic workloads


def element(items, i):
    total = 0
    for _ in range(20):
        total += items[i]
    return total


def scan_names(items):
    found = set()
    for i in range(len(items)):
        found.add(element(items, i))
    return found


def solve_unused(items, count):
    names = scan_names(items)  # computed even when count == 0
    return [f"p{len(names)}_{k}" for k in range(count)]


def solve_used(items):
    names = scan_names(items)  # the result is the answer: the scan is necessary
    return sorted(names)


def parse(text):
    value = 0
    for ch in text:
        value = value * 31 + ord(ch)
    return value


def total_parsed(texts):
    acc = 0
    for text in texts:
        acc += parse(text)
    return acc


def unique_local(n):
    seen = []
    for item in range(n):
        if item not in seen:
            seen.append(item)
    return seen


def test_unnecessary_upstream_call_yields_an_inferred_upstream_lead(tmp_path):
    report = report_from(profiled(solve_unused, list(range(4000)), 0), tmp_path)
    result = analyze(report, "p")
    hotspot = names(report, result.chains[0].hops[:1] and [result.chains[0].hotspot_id])
    assert hotspot == ["element"]
    upstream = [lead for lead in result.leads if lead.kind == "upstream_aggregation"]
    assert upstream, result.leads
    assert names(report, upstream[0].function_ids) == ["solve_unused", "scan_names", "element"]
    assert upstream[0].status == "inferred" and upstream[0].category_hint == "eliminate"
    assert result.chains[0].stop == "entry"
    assert [names(report, [h.caller_id])[0] for h in result.chains[0].hops] == [
        "scan_names",
        "solve_unused",
    ]


def test_necessary_work_gets_the_same_question_and_no_claim(tmp_path):
    report = report_from(profiled(solve_used, list(range(4000))), tmp_path)
    for lead in analyze(report).leads:
        assert lead.status == "inferred" and lead.question.endswith("?")
        text = lead.question.lower()
        assert "unnecessary" not in text and "safe" not in text and "remove" not in text


def test_repeated_computation_is_measured_per_caller_call(tmp_path):
    report = report_from(profiled(total_parsed, ["abcdefgh"] * 20000), tmp_path)
    leads = [lead for lead in analyze(report).leads if lead.kind == "high_repetition"]
    assert leads and names(report, leads[0].function_ids) == ["total_parsed", "parse"]
    assert leads[0].measured["calls_per_caller_call"] == 20000
    assert leads[0].category_hint == "reduce_repetition"


def test_a_purely_local_bottleneck_keeps_the_local_lead(tmp_path):
    report = report_from(profiled(unique_local, 3000), tmp_path)
    result = analyze(report)
    kinds = [lead.kind for lead in result.leads]
    assert kinds[0] == "local_hotspot" and "upstream_aggregation" not in kinds
    assert names(report, result.leads[0].function_ids) == ["unique_local"]


# Hand-built statistics: exact ties, recursion, zero denominators, truncation

A, B, C, D, LEAF, ROOT = (
    (FILE, n, name) for n, name in enumerate(["a", "b", "c", "d", "leaf", "root"], 1)
)


def stats(**rows):
    """rows: name=(primitive, total, self, cumulative, {caller: (nc, pc, tt, ct)})"""
    return rows


def build(rows, tmp_path, config=None):
    return report_from(rows, tmp_path, config)


def test_equally_expensive_callers_are_tied_and_ordered_deterministically(tmp_path):
    rows = {
        ROOT: (1, 1, 0.0, 2.0, {}),
        A: (1, 1, 0.0, 1.0, {ROOT: (1, 1, 0.0, 1.0)}),
        B: (1, 1, 0.0, 1.0, {ROOT: (1, 1, 0.0, 1.0)}),
        LEAF: (200, 200, 2.0, 2.0, {A: (100, 100, 1.0, 1.0), B: (100, 100, 1.0, 1.0)}),
    }
    first = analyze(build(rows, tmp_path))
    second = analyze(build(dict(reversed(list(rows.items()))), tmp_path))
    assert first.model_dump() == second.model_dump()
    chain = first.chains[0]
    assert chain.tied_callers[0] == 1  # one equally ranked alternative caller
    assert chain.hops[0].share_of_callee_cumulative == 0.5  # per edge, never summed


def test_self_and_mutual_recursion_stop_and_withhold_invalid_ratios(tmp_path):
    rows = {
        ROOT: (1, 1, 0.0, 3.0, {}),
        # Self-recursion: the recursive edge reports more cumulative than the callee.
        A: (1, 7, 1.0, 1.0, {ROOT: (1, 1, 0.0, 1.0), A: (6, 0, 0.9, 1.5)}),
        # Mutual recursion c <-> d.
        C: (1, 4, 1.0, 2.0, {ROOT: (1, 1, 0.0, 0.5), D: (3, 0, 0.8, 1.9)}),
        D: (0, 3, 0.9, 1.9, {C: (3, 0, 0.9, 1.9)}),
    }
    report = build(rows, tmp_path)
    by = {f.identity.name: f.identity.id for f in report.functions}
    functions = {f.identity.id: f for f in report.functions}
    edges = {(e.caller_id, e.callee_id): e for e in report.edges}
    self_edge = edge_measurement(edges[by["a"], by["a"]], functions)
    assert self_edge.share_of_callee_cumulative is None
    assert "recursive_edge_exceeds_callee_cumulative" in self_edge.ratio_notes
    zero = edge_measurement(edges[by["d"], by["c"]], functions)  # d has 0 primitive calls
    assert zero.calls_per_caller_call is None and "zero_denominator" in zero.ratio_notes
    result = analyze(report)
    chains = {names(report, [c.hotspot_id])[0]: c for c in result.chains}
    assert all(h.caller_id != h.callee_id for c in result.chains for h in c.hops)
    assert chains["d"].stop == "cycle"


def test_shared_descendants_report_each_edge_without_reallocation(tmp_path):
    rows = {
        ROOT: (1, 1, 0.0, 4.0, {}),
        A: (1, 1, 0.0, 3.0, {ROOT: (1, 1, 0.0, 3.0)}),
        B: (1, 1, 0.0, 1.0, {ROOT: (1, 1, 0.0, 1.0)}),
        LEAF: (400, 400, 4.0, 4.0, {A: (300, 300, 3.0, 3.0), B: (100, 100, 1.0, 1.0)}),
    }
    report = build(rows, tmp_path)
    chain = analyze(report).chains[0]
    assert names(report, [chain.hops[0].caller_id]) == ["a"]
    assert chain.hops[0].share_of_callee_cumulative == 0.75
    data = json.dumps(analyze(report).model_dump())
    assert "8.0" not in data and "5.0" not in data  # no cumulative sums anywhere


def test_missing_edges_and_truncation_are_reported_as_partial(tmp_path):
    rows = {
        ROOT: (1, 1, 0.0, 3.0, {}),
        A: (1, 1, 0.5, 3.0, {ROOT: (1, 1, 0.0, 3.0)}),
        LEAF: (100, 100, 2.5, 2.5, {A: (100, 100, 2.5, 2.5)}),
    }
    config = ProfileConfig(max_functions=2, max_edges=1)
    report = build(rows, tmp_path, config)
    result = analyze(report)
    assert result.coverage.truncated and result.coverage.partial
    assert result.coverage.omitted_functions == 1
    assert result.chains[0].stop == "missing_edges"
    assert result.limitations == LIMITATIONS


def test_zero_time_profile_is_handled(tmp_path):
    rows = {ROOT: (1, 1, 0.0, 0.0, {}), A: (1, 1, 0.0, 0.0, {ROOT: (1, 1, 0.0, 0.0)})}
    result = analyze(build(rows, tmp_path))
    assert result.leads == []
    assert result.chains[0].hops[0].share_of_callee_cumulative is None
