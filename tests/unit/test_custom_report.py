"""M15 standalone evidence report for a completed custom-repository workflow run."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from perfpilot.adapters.custom import CustomTarget, load_custom
from perfpilot.cli.codes import Refused, UsageError
from perfpilot.cli.report import write_report
from perfpilot.execution.artifacts import ArtifactManager
from perfpilot.schemas.benchmarking import (
    BaselineResult,
    Comparison,
    CorrectnessResult,
    PerformanceResult,
    Verdict,
    VerificationPolicy,
    VerificationResult,
)
from perfpilot.schemas.optimization import (
    Attempt,
    Hypothesis,
    InvestigationResult,
    WorkflowResult,
)

IMAGE = "sha256:" + "a" * 64
CONFIG = f"""schema_version = 1

[task]
id = "demo-repo"
repository = "example/demo"
revision = "{"b" * 40}"

[image]
reference = "perfpilot-custom/demo:1"
id = "{IMAGE}"
repository_dir = "/workspace/repo"

[workload]
file = "workload.py"

[correctness]
selections = [["test"]]

[paths]
writable = ["pkg"]
"""
PATCH = (
    "diff --git a/pkg/core.py b/pkg/core.py\n--- a/pkg/core.py\n+++ b/pkg/core.py\n"
    "@@ -1 +1 @@\n-x = slow()\n+x = fast()\n"
)
SECRET = "sk-test-secret-value-1234567890"


def target(tmp_path: Path) -> CustomTarget:
    directory = tmp_path / "repo-config"
    directory.mkdir()
    (directory / "workload.py").write_text("def workload():\n    pass\n")
    (directory / "perfpilot.toml").write_text(CONFIG)
    return load_custom(directory / "perfpilot.toml", artifact_root=tmp_path / "artifacts")


def check(
    t: CustomTarget, patch: str, verdict: Verdict, speedup: float | None
) -> VerificationResult:
    perf = PerformanceResult(method="callable", median=1.0, cv=0.01, valid=True, reliable=True)
    candidate = PerformanceResult(
        method="callable",
        median=1.0 / speedup if speedup else 1.0,
        cv=0.02,
        valid=True,
        reliable=True,
    )
    return VerificationResult(
        verification_id=uuid.uuid4().hex,
        candidate_id=uuid.uuid4().hex,
        patch_digest=hashlib.sha256(patch.encode()).hexdigest(),
        baseline=BaselineResult(
            baseline_id=uuid.uuid4().hex,
            benchmark_id=t.spec.benchmark_id,
            fingerprint="f" * 64,
            created_at=datetime.now(UTC),
            valid=True,
            reasons=[],
            correctness=CorrectnessResult(passed=12, complete=True),
            performance=perf,
            identity={},
        ),
        correctness=CorrectnessResult(passed=12, complete=True),
        performance=candidate,
        comparison=Comparison(
            verdict=verdict,
            reasons=[f"measured at {t.spec.environment.artifact_dir.absolute()}"],
            speedup=speedup,
            observed_speedup_band=(speedup * 0.95, speedup * 1.05) if speedup else None,
        ),
        policy=VerificationPolicy(),
        explanation="",
        lock_wait_seconds=0,
        total_seconds=1,
    )


async def _persist(root: Path, result: VerificationResult) -> str:
    vid = result.verification_id
    manager = ArtifactManager(root, vid, [])
    path = str(manager.root / vid / vid / "result.json")
    result.artifacts["report"] = path
    await manager.write_json(vid, result.model_dump(mode="json"))
    return path


async def _run(
    t: CustomTarget, attempts: list[tuple[str, Verdict | str, float | None]], final: bool
) -> str:
    """Write a run exactly as ``run_optimization`` and ``VerificationEngine`` lay it out."""
    root = t.spec.environment.artifact_dir
    run_id = uuid.uuid4().hex
    manager = ArtifactManager(root, run_id, [])
    result = WorkflowResult(
        run_id=run_id, status="running", provider="FakeProvider", model="fake", index_id="i"
    )
    result.investigation = InvestigationResult(
        bottleneck=f"slow() dominates; key {SECRET}",
        observations=["slow() is 90% of self time"],
        hypotheses=[
            Hypothesis(
                id="h1",
                observation="hot loop",
                mechanism="replace slow with fast",
                risk="low",
                function_ids=["f"],
                chunk_ids=["c"],
            )
        ],
        uncertainty="small sample",
        termination_reason="evidence_ready",
    )
    last_patch = None
    for patch, verdict, speedup in attempts:
        patch_path = await manager.write(uuid.uuid4().hex, "patch.diff", patch)
        await manager.event("tool", tool="read_source", query="c", result={})
        report = None
        value = verdict.value if isinstance(verdict, Verdict) else verdict
        if isinstance(verdict, Verdict):
            report = await _persist(root, check(t, patch, verdict, speedup))
        result.attempts.append(
            Attempt(
                patch_digest=hashlib.sha256(patch.encode()).hexdigest(),
                hypothesis_id="h1",
                verdict=value,
                reason="ok" if report else "Invalid unified diff headers",
                speedup=speedup if report else None,
                patch_artifact=patch_path,
                verification_artifact=report,
            )
        )
        last_patch = patch
    if final and last_patch is not None:
        confirmed = check(t, last_patch, Verdict.ACCEPTED, 1.9)
        result.final_verification_artifact = await _persist(root, confirmed)
        result.final_verdict = "accepted"
        result.final_speedup = 1.9
        result.selected_patch = last_patch
        result.status = "accepted"
    else:
        result.status = "candidate_budget" if attempts else "insufficient_evidence"
    result.llm_usage = [{"input_tokens": 100, "output_tokens": 20}]
    result.report_artifact = str(manager.root / run_id / run_id / "result.json")
    await manager.write_json(run_id, result.model_dump(mode="json"))
    await manager.event("run_completed", status=result.status)
    return run_id


def make_run(
    t: CustomTarget, attempts: list[tuple[str, Verdict | str, float | None]], final: bool = False
) -> str:
    return asyncio.run(_run(t, attempts, final))


def outputs(t: CustomTarget, run_id: str) -> Path:
    return t.spec.environment.artifact_dir / "reports" / run_id


def test_accepted_run_writes_sanitized_report_evidence_and_exact_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    t = target(tmp_path)
    run_id = make_run(t, [(PATCH, Verdict.ACCEPTED, 1.8)], final=True)
    authorizations = tmp_path / "artifacts" / "authorizations"
    authorizations.mkdir()
    (authorizations / "auth1.json").write_text(
        json.dumps({"config_sha256": t.config_sha256, "spec_sha256": t.spec_sha256})
    )
    (authorizations / "auth1.outcome.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "status": "accepted",
                "report": str(tmp_path / "x"),
                "accounting": {"llm_run_increase_usd": 0.147, "note": str(tmp_path)},
            }
        )
    )

    summary = write_report(t, run_id)

    out = outputs(t, run_id)
    assert sorted(p.name for p in out.iterdir()) == [
        "candidate.patch",
        "evidence.json",
        "report.md",
    ]
    assert summary["verdict"] == "accepted" and summary["independently_verified"]
    assert summary["speedup"] == 1.9 and summary["report_dir"] == f"reports/{run_id}"
    assert (out / "candidate.patch").read_bytes() == PATCH.encode()
    report = (out / "report.md").read_text()
    evidence_text = (out / "evidence.json").read_text()
    for text in (report, evidence_text, json.dumps(summary)):
        assert str(tmp_path) not in text and SECRET not in text
    for phrase in (
        "Host verdict (authoritative)",
        "model-generated, not authoritative",
        "1.900×",
        "Independently verified: yes",
        IMAGE,
        t.config_sha256,
        t.workload_sha256,
        t.spec_sha256,
        "b" * 40,
        "operator-written",
        "One machine",
        "Single workflow run",
        "0.147",
        "[REDACTED]",
        "12 passed, 0 failed",
    ):
        assert phrase in report, phrase
    evidence = json.loads(evidence_text)
    assert evidence["host_verdict"]["verdict"] == "accepted"
    assert evidence["candidate_patch"]["selection"] == "independent_confirmation"
    sources = evidence["sources"]
    workflow = f"{run_id}/{run_id}/result.json"
    assert workflow in sources and f"{run_id}/{run_id}/events.jsonl" in sources
    assert "../../authorizations/auth1.outcome.json" in sources
    root = t.spec.environment.artifact_dir
    assert sources[workflow] == hashlib.sha256((root / workflow).read_bytes()).hexdigest()
    assert len(sources) == 6  # workflow, events, patch, initial and final reports, outcome


def test_inconclusive_run_is_reported_honestly_with_reviewable_patch(tmp_path: Path) -> None:
    t = target(tmp_path)
    run_id = make_run(t, [(PATCH, Verdict.INCONCLUSIVE, 1.02)])

    summary = write_report(t, run_id)

    assert summary["verdict"] == "inconclusive" and summary["stage"] == "initial_only"
    assert not summary["independently_verified"] and summary["speedup"] is None
    report = (outputs(t, run_id) / "report.md").read_text()
    assert "**inconclusive**" in report and "No speedup is claimed" in report
    assert "NOT accepted" in report
    assert (outputs(t, run_id) / "candidate.patch").read_bytes() == PATCH.encode()


def test_run_without_verified_candidate_omits_patch(tmp_path: Path) -> None:
    t = target(tmp_path)
    for attempts in ([], [("not a diff\n", "invalid_patch", None)]):
        run_id = make_run(t, attempts)
        summary = write_report(t, run_id)
        out = outputs(t, run_id)
        assert not summary["candidate_patch"] and not (out / "candidate.patch").exists()
        report = (out / "report.md").read_text()
        assert "none is included" in report and "No speedup is claimed" in report
        evidence = json.loads((out / "evidence.json").read_text())
        assert evidence["candidate_patch"]["file"] is None


@pytest.mark.parametrize("run_id", ["../" + "a" * 29, "A" * 32, "a" * 31, "", "a" * 32 + "/"])
def test_malformed_run_ids_are_usage_errors(tmp_path: Path, run_id: str) -> None:
    with pytest.raises(UsageError):
        write_report(target(tmp_path), run_id)


def test_unknown_run_is_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UsageError):
        write_report(target(tmp_path), "c" * 32)


def test_symlinked_or_incomplete_or_tampered_runs_are_refused(tmp_path: Path) -> None:
    t = target(tmp_path)
    root = t.spec.environment.artifact_dir
    run_id = make_run(t, [(PATCH, Verdict.ACCEPTED, 1.8)], final=True)
    link = "d" * 32
    (root / link).symlink_to(root / run_id)
    with pytest.raises(Refused):
        write_report(t, link)

    incomplete = "e" * 32
    (root / incomplete).mkdir()
    with pytest.raises(Refused):
        write_report(t, incomplete)

    patch = next(root.joinpath(run_id).glob("*/patch.diff"))
    patch.write_text(PATCH + "+tampered\n")
    with pytest.raises(Refused, match="digest"):
        write_report(t, run_id)
    assert not (root / "reports" / run_id).exists()


def test_existing_report_is_never_overwritten(tmp_path: Path) -> None:
    t = target(tmp_path)
    run_id = make_run(t, [(PATCH, Verdict.ACCEPTED, 1.8)], final=True)
    write_report(t, run_id)
    before = (outputs(t, run_id) / "report.md").read_bytes()
    with pytest.raises(Refused, match="already exists"):
        write_report(t, run_id)
    assert (outputs(t, run_id) / "report.md").read_bytes() == before


def test_run_authorized_for_a_different_config_is_refused(tmp_path: Path) -> None:
    t = target(tmp_path)
    run_id = make_run(t, [(PATCH, Verdict.ACCEPTED, 1.8)], final=True)
    authorizations = tmp_path / "artifacts" / "authorizations"
    authorizations.mkdir()
    (authorizations / "auth1.json").write_text(
        json.dumps({"config_sha256": "0" * 64, "spec_sha256": t.spec_sha256})
    )
    (authorizations / "auth1.outcome.json").write_text(
        json.dumps({"run_id": run_id, "status": "accepted"})
    )
    with pytest.raises(Refused, match="different configuration: config_sha256"):
        write_report(t, run_id)
    assert not outputs(t, run_id).exists()


def test_summary_claims_no_speedup_without_independent_confirmation(tmp_path: Path) -> None:
    t = target(tmp_path)
    run_id = make_run(t, [(PATCH, Verdict.INCONCLUSIVE, 1.06)])
    summary = write_report(t, run_id)
    assert summary["verdict"] == "inconclusive" and summary["speedup"] is None
