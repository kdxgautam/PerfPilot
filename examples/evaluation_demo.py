"""Offline evidence and deterministic safety report for M8–M9."""

import asyncio
import hashlib
import json
from pathlib import Path

from perfpilot.evaluation import EvaluationReport, import_run
from perfpilot.evaluation.safety import scenarios

RUN = Path(
    "artifacts/m5-sympy/54de8f1810c8407a857af5d24ebda584/"
    "54de8f1810c8407a857af5d24ebda584/result.json"
)
RUN_26710 = Path(
    "artifacts/m8-m9/sympy__sympy-26710/390e00e607794e4daa0d4c572b6486c1/"
    "390e00e607794e4daa0d4c572b6486c1/result.json"
)
RUN_24884 = Path(
    "artifacts/m8-m9/sympy__sympy-24884-corrected/3811b7d923584dc2954fab09e17a390f/"
    "3811b7d923584dc2954fab09e17a390f/result.json"
)
ORIGINAL_24884 = Path(
    "artifacts/m8-m9/sympy__sympy-24884/13b9ec549907457eb4fe1f34930d01ce/"
    "13b9ec549907457eb4fe1f34930d01ce/result.json"
)


async def main() -> None:
    old, hashes = import_run("sympy__sympy-26063", RUN)
    second, second_hashes = import_run("sympy__sympy-26710", RUN_26710)
    third, third_hashes = import_run("sympy__sympy-24884", RUN_24884)
    third.environment_label = "dependency_corrected_numpy_1.26.4"
    third.prior_baseline_artifact = str(ORIGINAL_24884)
    third.prior_baseline_errors = 3
    third.failure_reason = "Initial candidate inconclusive; revision duplicated the same patch"
    hashes.update(second_hashes)
    hashes.update(third_hashes)
    evidence_root = Path("artifacts/m8-m9/sympy__sympy-24884-corrected")
    for path in (
        ORIGINAL_24884,
        evidence_root / "baseline-preflight.json",
        evidence_root / "exact-source-hashes.json",
        evidence_root / "live-authorization-manifest.json",
        evidence_root / "live-run-consumed.json",
    ):
        hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    report = EvaluationReport(
        intended_tasks=["sympy__sympy-26063", "sympy__sympy-26710", "sympy__sympy-24884"],
        tasks=[old, second, third],
        artifact_hashes=hashes,
    )
    output = Path("artifacts/m8-m9")
    output.mkdir(parents=True, exist_ok=True)
    (output / "evaluation.json").write_text(report.model_dump_json(indent=2) + "\n")
    (output / "safety.json").write_text(json.dumps(await scenarios(RUN), indent=2) + "\n")
    lines = [
        "# PerfPilot M8–M9 real benchmark comparison",
        "",
        "| Task | Environment | Measurement stage | Candidate verification | "
        "Independently verified | Verified speedup | Reason |",
        "| --- | --- | --- | --- | --- | ---: | --- |",
    ]
    for task in report.tasks:
        lines.append(
            f"| {task.task} | {task.environment_label} | {task.measurement_stage} "
            f"| {task.candidate_verification_complete} "
            f"| {task.verified} | {task.speedup or '—'} | {task.failure_reason or '—'} |"
        )
    summary = report.summary()
    lines.extend(
        [
            "",
            f"Attempted: {summary['attempted']}/{summary['intended_cases']}; "
            f"completed candidate verification: {summary['completed_end_to_end']}; "
            f"independently verified: {summary['independently_verified']}.",
            f"Geometric mean speedup: {summary['geometric_mean_speedup']:.4f}× "
            f"across {summary['geometric_mean_denominator']} verified tasks.",
            "",
            "Safety: ten simulated adversarial probes are recorded in safety.json. "
            "Real policy denials are recorded per task in evaluation.json; "
            "24884 has one duplicate-candidate denial. These are separate counts.",
            "24884 initial speedup was 1.0488164× (observed band 0.9782495–1.1415052×); "
            "it remains inconclusive and had no independent confirmation.",
            "Termination reasons come from host workflow status. Historical model termination "
            "prose is retained in original artifacts and is not authoritative.",
            "The controlled fixture remains inconclusive. "
            "No candidate patch was applied to the host.",
        ]
    )
    (output / "evaluation.md").write_text("\n".join(lines) + "\n")
    print(json.dumps(report.summary(), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
