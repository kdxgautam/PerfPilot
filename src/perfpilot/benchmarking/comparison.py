"""Pure, conservative evidence validation and comparisons."""

from __future__ import annotations

import math
import statistics
from typing import Any

from perfpilot.schemas.benchmarking import (
    PROTOCOL,
    Comparison,
    CorrectnessResult,
    Outcome,
    PerformanceConfig,
    PerformanceResult,
    RunEvidence,
    TestResult,
    Verdict,
    VerificationPolicy,
)


def correctness(runs: list[RunEvidence], historical: list[str]) -> CorrectnessResult:
    result = CorrectnessResult(
        runs=runs, duration_seconds=sum(r.overhead.total_seconds for r in runs)
    )
    seen: set[str] = set()
    for run in runs:
        report = run.report or {}
        required = {
            "protocol",
            "mode",
            "complete",
            "exit_code",
            "collected",
            "events",
            "collection_errors",
            "deselected",
            "conditions",
        }
        if not required <= report.keys():
            result.reasons.append("Missing required report fields")
        if not isinstance(report.get("collection_errors"), list) or not isinstance(
            report.get("deselected"), list
        ):
            result.reasons.append("Malformed collection evidence")
        if isinstance(report.get("exit_code"), bool):
            result.reasons.append("Malformed pytest exit code")
        if (
            run.error
            or not run.execution
            or run.execution.timed_out
            or run.execution.status.value != "succeeded"
            or not run.overhead.cleanup_confirmed
        ):
            result.reasons.append(run.error or "Execution or cleanup incomplete")
        if (
            report.get("protocol") != PROTOCOL
            or report.get("mode") != "correctness"
            or report.get("complete") is not True
            or report.get("exit_code") not in (0, 1)
            or report.get("collection_errors")
            or report.get("deselected")
            or report.get("error")
        ):
            result.reasons.append("Incomplete pytest session, collection error or deselection")
        ids, events = report.get("collected"), report.get("events")
        if (
            not isinstance(ids, list)
            or not ids
            or not all(isinstance(x, str) for x in ids)
            or not isinstance(events, list)
        ):
            result.reasons.append("Missing collection or phase evidence")
            continue
        grouped: dict[str, dict[str, dict[str, Any]]] = {node: {} for node in ids}
        for event in events:
            if not isinstance(event, dict):
                result.reasons.append("Malformed phase")
                continue
            node, phase = event.get("node_id"), event.get("phase")
            if (
                not isinstance(node, str)
                or not isinstance(phase, str)
                or node not in grouped
                or phase not in {"setup", "call", "teardown"}
            ):
                result.reasons.append("Unexpected test phase or identity")
                continue
            if phase in grouped[node]:
                result.reasons.append("Duplicate phase evidence")
            allowed = {"pass", "fail", "error", "skip", "xfail", "xpass"}
            if not isinstance(event.get("outcome"), str) or event.get("outcome") not in allowed:
                result.reasons.append("Unknown phase outcome")
                continue
            if phase == "teardown" and event.get("outcome") != "pass":
                result.reasons.append("Teardown did not pass")
            grouped[node][phase] = event
        for node in ids:
            if node in seen:
                result.reasons.append("Duplicate collected identity: " + node)
                continue
            seen.add(node)
            phases = grouped[node]
            setup, call, teardown = (phases.get(p) for p in ("setup", "call", "teardown"))
            if not setup or not teardown or (setup.get("outcome") == "pass" and not call):
                result.reasons.append("Incomplete phases: " + node)
                continue
            if setup.get("outcome") != "pass" and call:
                result.reasons.append("Conflicting phases: " + node)
            chosen = call or setup
            for phase in (setup, teardown):
                if phase.get("outcome") in {"error", "fail"}:
                    chosen = {**phase, "outcome": "error"}
            try:
                outcome = Outcome(chosen["outcome"])
                fingerprint = chosen.get("fingerprint")
                if outcome == Outcome.FAIL and (
                    not isinstance(fingerprint, str) or len(fingerprint) != 64
                ):
                    raise ValueError("Missing failure fingerprint")
                result.tests.append(
                    TestResult(
                        node_id=node,
                        outcome=outcome,
                        fingerprint=fingerprint,
                        detail=chosen.get("detail", ""),
                    )
                )
            except (ValueError, KeyError, TypeError):
                result.reasons.append("Invalid outcome: " + node)
        result.collected.extend(ids)
        if run.execution and run.execution.exit_code != 0:
            result.reasons.append("Trusted runner failed")
    counts = {outcome: sum(t.outcome == outcome for t in result.tests) for outcome in Outcome}
    result.passed, result.failed, result.errors = (
        counts[Outcome.PASS],
        counts[Outcome.FAIL],
        counts[Outcome.ERROR],
    )
    result.skipped, result.xfailed, result.xpassed = (
        counts[Outcome.SKIP],
        counts[Outcome.XFAIL],
        counts[Outcome.XPASS],
    )
    actual = {t.node_id: t.outcome.value for t in result.tests}
    expanded: dict[str, list[str]] = {}
    for identity in historical:
        if "::" in identity:
            expanded[identity] = [identity] if identity in seen else []
        else:
            expanded[identity] = sorted(
                node for node in seen if node.split("::")[-1] == identity
            )
    required = {node for nodes in expanded.values() for node in nodes}
    result.reconciliation = {
        "historical_count": len(historical),
        "collected_count": len(result.collected),
        "missing_historical": sorted(identity for identity, nodes in expanded.items() if not nodes),
        "additional_collected": sorted(seen - required) if historical else [],
        "historical_expansion": expanded,
        "ambiguous_historical": sorted(
            identity for identity, nodes in expanded.items() if len(nodes) > 1
        ),
        "historical_outcomes": {node: actual.get(node, "missing") for node in required},
    }
    if result.reconciliation["missing_historical"]:
        result.reasons.append("Historical PASS_TO_PASS identities missing")
    result.complete = (
        bool(runs) and not result.reasons and len(result.tests) == len(result.collected)
    )
    result.execution_status = "complete" if result.complete else "incomplete"
    return result


def baseline_errors(result: CorrectnessResult, policy: VerificationPolicy) -> list[str]:
    reasons = list(result.reasons)
    if not result.complete:
        reasons.append("Baseline correctness evidence incomplete")
    for test in result.tests:
        if test.outcome == Outcome.ERROR:
            reasons.append(f"Baseline {test.outcome}: {test.node_id}")
        if test.outcome == Outcome.XPASS and test.node_id not in policy.allowed_baseline_xpasses:
            reasons.append(f"Baseline {test.outcome}: {test.node_id}")
        if test.outcome == Outcome.FAIL and test.node_id not in policy.allowed_baseline_failures:
            reasons.append("Unapproved baseline failure: " + test.node_id)
    unused = policy.allowed_baseline_failures - {
        t.node_id for t in result.tests if t.outcome == Outcome.FAIL
    }
    if unused:
        reasons.append(
            "Baseline failure policy does not match actual failures: " + ", ".join(sorted(unused))
        )
    unused_xpass = policy.allowed_baseline_xpasses - {
        t.node_id for t in result.tests if t.outcome == Outcome.XPASS
    }
    if unused_xpass:
        reasons.append(
            "Baseline xpass policy does not match actual xpasses: "
            + ", ".join(sorted(unused_xpass))
        )
    return reasons


def compare_correctness(
    baseline: CorrectnessResult, candidate: CorrectnessResult
) -> Comparison | None:
    if not candidate.complete:
        return Comparison(
            verdict=Verdict.INCONCLUSIVE,
            reasons=candidate.reasons or ["Incomplete correctness report"],
        )
    old, new = ({t.node_id: t for t in r.tests} for r in (baseline, candidate))
    regressions, improvements, preexisting = [], [], []
    for node, test in old.items():
        current = new.get(node)
        if current is None or (test.outcome == Outcome.PASS and current.outcome != Outcome.PASS):
            regressions.append(node)
        elif test.outcome == Outcome.FAIL:
            if current.outcome == Outcome.PASS:
                improvements.append(node)
            elif current.outcome != Outcome.FAIL or current.fingerprint != test.fingerprint:
                regressions.append(node)
            else:
                preexisting.append(node)
        elif current.outcome in {Outcome.FAIL, Outcome.ERROR}:
            regressions.append(node)
    regressions += [
        node
        for node in new.keys() - old.keys()
        if new[node].outcome in {Outcome.FAIL, Outcome.ERROR}
    ]
    if regressions:
        return Comparison(
            verdict=Verdict.CORRECTNESS_REGRESSION,
            reasons=["Test outcomes regressed"],
            regressions=regressions,
            improvements=improvements,
            preexisting_failures=preexisting,
        )
    if (
        old.keys() != new.keys()
        or any(
            t.outcome == Outcome.XPASS
            and (node not in old or old[node].outcome != Outcome.XPASS)
            for node, t in new.items()
        )
        or any(
            new[node].outcome != test.outcome and new[node].outcome != Outcome.PASS
            for node, test in old.items()
        )
    ):
        return Comparison(
            verdict=Verdict.INCONCLUSIVE, reasons=["Coverage or expected-failure outcomes changed"]
        )
    return None


def summarize(samples: list[float], config: PerformanceConfig) -> PerformanceResult:
    result = PerformanceResult(
        method=config.method, samples=samples, completed_measurements=len(samples)
    )
    if not samples or any(isinstance(x, bool) or not math.isfinite(x) or x <= 0 for x in samples):
        result.reasons = ["Invalid timing evidence"]
        return result
    result.mean, result.median = statistics.mean(samples), statistics.median(samples)
    result.stdev = statistics.stdev(samples) if len(samples) > 1 else 0
    result.minimum, result.maximum = min(samples), max(samples)
    result.cv = result.stdev / result.mean
    result.valid = config.min_samples <= len(samples) <= config.max_samples
    result.reliable = result.valid and result.cv <= config.max_cv
    if not result.valid:
        result.reasons.append("Insufficient or excessive samples")
    if result.cv > config.max_cv:
        result.reasons.append("Coefficient of variation exceeds configured maximum")
    return result


def compare_performance(
    baseline: PerformanceResult,
    candidate: PerformanceResult,
    policy: VerificationPolicy,
    config: PerformanceConfig | None = None,
) -> Comparison:
    if not baseline.valid or not candidate.valid or not baseline.reliable or not candidate.reliable:
        return Comparison(
            verdict=Verdict.INCONCLUSIVE,
            reasons=[*baseline.reasons, *candidate.reasons] or ["Invalid timing evidence"],
        )
    # Recheck sample counts and variability instead of trusting cached summary fields.
    config = config or PerformanceConfig()
    if (
        baseline.method != candidate.method
        or baseline.method != config.method
        or not summarize(baseline.samples, config).reliable
        or not summarize(candidate.samples, config).reliable
    ):
        return Comparison(verdict=Verdict.INCONCLUSIVE, reasons=["Invalid timing evidence"])
    lower, upper = (
        min(baseline.samples) / max(candidate.samples),
        max(baseline.samples) / min(candidate.samples),
    )
    speedup = statistics.median(baseline.samples) / statistics.median(candidate.samples)
    if lower >= policy.minimum_speedup:
        verdict, reason = Verdict.ACCEPTED, "Observed speedup band clears the configured minimum"
    elif upper < 1:
        verdict, reason = Verdict.PERFORMANCE_REGRESSION, "Entire observed band is slower"
    elif upper < policy.minimum_speedup:
        verdict, reason = (
            Verdict.NO_SIGNIFICANT_IMPROVEMENT,
            "Observed band does not reach minimum speedup",
        )
    else:
        verdict, reason = Verdict.INCONCLUSIVE, "Observed band crosses the acceptance threshold"
    return Comparison(
        verdict=verdict,
        reasons=[reason],
        speedup=speedup,
        runtime_reduction_percent=(1 - 1 / speedup) * 100,
        observed_speedup_band=(lower, upper),
    )


def compare_performance_paired(
    baseline: PerformanceResult,
    candidate: PerformanceResult,
    policy: VerificationPolicy,
    config: PerformanceConfig | None = None,
) -> Comparison:
    """Compare alternating A/B sample pairs while keeping every M2 reliability guard."""
    if not baseline.valid or not candidate.valid or not baseline.reliable or not candidate.reliable:
        return Comparison(
            verdict=Verdict.INCONCLUSIVE,
            reasons=[*baseline.reasons, *candidate.reasons] or ["Invalid timing evidence"],
        )
    if len(baseline.samples) != len(candidate.samples):
        return Comparison(
            verdict=Verdict.INCONCLUSIVE,
            reasons=["Paired interleaved sample counts do not match"],
        )
    config = config or PerformanceConfig()
    if (
        baseline.method != candidate.method
        or baseline.method != config.method
        or not summarize(baseline.samples, config).reliable
        or not summarize(candidate.samples, config).reliable
    ):
        return Comparison(verdict=Verdict.INCONCLUSIVE, reasons=["Invalid timing evidence"])
    ratios = [b / c for b, c in zip(baseline.samples, candidate.samples, strict=True)]
    lower, upper = min(ratios), max(ratios)
    speedup = statistics.median(ratios)
    if lower >= policy.minimum_speedup:
        verdict, reason = (
            Verdict.ACCEPTED,
            "Paired interleaved speedup band clears the configured minimum",
        )
    elif upper < 1:
        verdict, reason = Verdict.PERFORMANCE_REGRESSION, "Entire paired interleaved band is slower"
    elif upper < policy.minimum_speedup:
        verdict, reason = (
            Verdict.NO_SIGNIFICANT_IMPROVEMENT,
            "Paired interleaved band does not reach minimum speedup",
        )
    else:
        verdict, reason = (
            Verdict.INCONCLUSIVE,
            "Paired interleaved band crosses the acceptance threshold",
        )
    return Comparison(
        verdict=verdict,
        reasons=[reason],
        speedup=speedup,
        runtime_reduction_percent=(1 - 1 / speedup) * 100,
        observed_speedup_band=(lower, upper),
    )
