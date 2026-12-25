"""Unit tests for Robustness Phase 2: portable relative artifact refs and backward compat."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_agent_recovery import run as run_workflow
from test_m19_investigation import M19, PATCHES, Script, reviewed, setup
from test_optimization import FakeVerifier

from perfpilot.adapters.custom import load_custom
from perfpilot.cli.report import write_report
from perfpilot.evaluation import import_run
from perfpilot.execution.artifacts import (
    ArtifactManager,
    resolve_artifact_ref,
    to_relative_artifact_ref,
)
from perfpilot.schemas.benchmarking import (
    BaselineResult,
    Comparison,
    CorrectnessResult,
    Overhead,
    PerformanceResult,
    RunEvidence,
    Verdict,
    VerificationPolicy,
    VerificationResult,
)
from perfpilot.schemas.optimization import Attempt, WorkflowResult
from perfpilot.studio import reports as studio_reports

IMAGE = "sha256:" + "a" * 64
PATCH = (
    "diff --git a/pkg/core.py b/pkg/core.py\n--- a/pkg/core.py\n+++ b/pkg/core.py\n"
    "@@ -1 +1 @@\n-x = slow()\n+x = fast()\n"
)
PATCH_DIGEST = hashlib.sha256(PATCH.encode()).hexdigest()


def _config_toml() -> str:
    return f"""schema_version = 1

[task]
id = "tabulate"
repository = "example/tabulate"
revision = "{"b" * 40}"

[image]
reference = "perfpilot-custom/tabulate:1"
id = "{IMAGE}"
repository_dir = "/workspace/repo"

[workload]
file = "workload.py"

[correctness]
selections = [["test"]]

[paths]
writable = ["pkg"]
"""


def test_to_relative_and_resolve_artifact_ref(tmp_path: Path) -> None:
    base = tmp_path / "artifacts"
    rid = "a" * 32
    aid = "b" * 32
    abs_ref = str(base / rid / aid / "patch.diff")
    rel = f"{rid}/{aid}/patch.diff"

    assert to_relative_artifact_ref(abs_ref, base) == rel
    assert to_relative_artifact_ref(rel, base) == rel
    assert to_relative_artifact_ref("offline-report", base) == "offline-report"
    assert to_relative_artifact_ref("/outside/path/patch.diff", base) == "/outside/path/patch.diff"

    assert str(resolve_artifact_ref(rel, base)) == rel
    assert str(resolve_artifact_ref(abs_ref, base)) == rel

    for bad in (
        f"../{rid}/{aid}/patch.diff",
        f"{rid}\\{aid}\\patch.diff",
        f"{rid}/{aid}/secret.env",
        f"{rid}/{aid}/result.json\x00",
        "/outside/path/patch.diff",
        "",
    ):
        with pytest.raises(ValueError):
            resolve_artifact_ref(bad, base)


def _write_run(root: Path, *, relative: bool) -> tuple[str, Path]:
    cfg_dir = root / "examples" / "custom" / "tabulate"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "workload.py").write_text("def workload():\n    pass\n")
    (cfg_dir / "perfpilot.toml").write_text(_config_toml())
    artifacts = root / "artifacts"
    target = load_custom(cfg_dir / "perfpilot.toml", artifact_root=artifacts)

    def _ev() -> RunEvidence:
        return RunEvidence(overhead=Overhead(cleanup_confirmed=True))

    async def _persist() -> tuple[str, Path]:
        art_dir = target.spec.environment.artifact_dir
        run_id = uuid.uuid4().hex
        vid = uuid.uuid4().hex
        final = VerificationResult(
            verification_id=vid,
            candidate_id=uuid.uuid4().hex,
            patch_digest=PATCH_DIGEST,
            baseline=BaselineResult(
                baseline_id=uuid.uuid4().hex,
                benchmark_id=target.spec.benchmark_id,
                fingerprint="f" * 64,
                created_at=datetime.now(UTC),
                valid=True,
                reasons=[],
                correctness=CorrectnessResult(passed=4, complete=True, runs=[_ev()]),
                performance=PerformanceResult(
                    method="callable",
                    samples=[1.0, 1.0],
                    median=1.0,
                    cv=0.01,
                    valid=True,
                    reliable=True,
                    runs=[_ev()],
                ),
                identity={},
            ),
            correctness=CorrectnessResult(passed=4, complete=True, runs=[_ev()]),
            performance=PerformanceResult(
                method="callable",
                samples=[0.5, 0.5],
                median=0.5,
                cv=0.01,
                valid=True,
                reliable=True,
                runs=[_ev()],
            ),
            comparison=Comparison(
                verdict=Verdict.ACCEPTED,
                reasons=["faster"],
                speedup=2.0,
                observed_speedup_band=(1.9, 2.1),
            ),
            policy=VerificationPolicy(),
            explanation="",
            lock_wait_seconds=0,
            total_seconds=1,
        )
        ver_mgr = ArtifactManager(art_dir, vid, [])
        ver_abs = str(ver_mgr.root / vid / vid / "result.json")
        ver_ref = to_relative_artifact_ref(ver_abs, art_dir) if relative else ver_abs
        final.artifacts["report"] = ver_ref
        await ver_mgr.write_json(vid, final.model_dump(mode="json"))

        run_mgr = ArtifactManager(art_dir, run_id, [])
        run_dir = run_mgr.root / run_id / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        patch_abs = str(run_dir / "patch.diff")
        patch_ref = to_relative_artifact_ref(patch_abs, art_dir) if relative else patch_abs
        (run_dir / "patch.diff").write_text(PATCH)
        report_abs = str(run_dir / "result.json")
        report_ref = to_relative_artifact_ref(report_abs, art_dir) if relative else report_abs
        wf = WorkflowResult(
            run_id=run_id,
            status="succeeded",
            provider="fake",
            model="fake",
            total_seconds=1.0,
            attempts=[
                Attempt(
                    hypothesis_id="h1",
                    patch_digest=PATCH_DIGEST,
                    verdict="accepted",
                    reason="faster",
                    speedup=2.0,
                    patch_artifact=patch_ref,
                    verification_artifact=ver_ref,
                )
            ],
            final_verification_artifact=ver_ref,
            final_verdict="accepted",
            final_speedup=2.0,
            selected_patch=PATCH,
            report_artifact=report_ref,
        )
        await run_mgr.write_json(run_id, wf.model_dump(mode="json"))
        (run_dir / "events.jsonl").write_text("")
        return run_id, run_dir / "result.json"

    return asyncio.run(_persist())


def test_moved_checkout_with_relative_refs_still_loads_everywhere(tmp_path: Path) -> None:
    orig_root = tmp_path / "orig_checkout"
    moved_root = tmp_path / "moved_checkout"
    run_id, _ = _write_run(orig_root, relative=True)

    # Move the entire checkout to a completely different directory.
    shutil.move(str(orig_root), str(moved_root))
    moved_artifacts = moved_root / "artifacts"
    moved_target = load_custom(
        moved_root / "examples" / "custom" / "tabulate" / "perfpilot.toml",
        artifact_root=moved_artifacts,
    )

    summary = write_report(moved_target, run_id)
    assert summary["independently_verified"] is True

    data = studio_reports.build(moved_root, moved_artifacts, "tabulate", run_id)
    assert data["summary"]["independently_verified"] is True
    _, verified = studio_reports.patch_bytes(
        moved_root, moved_artifacts, "tabulate", run_id, PATCH_DIGEST
    )
    assert verified is True

    wf_path = moved_target.spec.environment.artifact_dir / run_id / run_id / "result.json"
    outcome, hashes = import_run("tabulate", wf_path)
    assert outcome.verified is True
    assert len(hashes) >= 3


def test_legacy_absolute_refs_remain_backward_compatible(tmp_path: Path) -> None:
    root = tmp_path / "legacy"
    run_id, wf_path = _write_run(root, relative=False)
    artifacts = root / "artifacts"
    target = load_custom(
        root / "examples" / "custom" / "tabulate" / "perfpilot.toml",
        artifact_root=artifacts,
    )
    assert write_report(target, run_id)["independently_verified"] is True
    assert studio_reports.build(root, artifacts, "tabulate", run_id)["summary"][
        "independently_verified"
    ] is True
    outcome, _ = import_run("tabulate", wf_path)
    assert outcome.verified is True


async def test_workflow_persists_relative_refs_on_disk_and_keeps_memory_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from perfpilot.schemas.optimization import CandidateProposal

    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    provider = Script(
        [
            reviewed("H1"),
            CandidateProposal(
                hypothesis_id="H1", rationale="r", patch=PATCHES[0], preservation="p", risks=""
            ),
        ]
    )
    result = await run_workflow(
        spec, index, provider, profile=profile, engine=FakeVerifier(), config=M19
    )
    assert result.status == "accepted"
    assert result.report_artifact is not None
    report_path = Path(result.report_artifact)
    assert report_path.is_absolute() and report_path.is_file()

    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    assert not Path(persisted["report_artifact"]).is_absolute()
    assert not Path(persisted["attempts"][0]["patch_artifact"]).is_absolute()
    assert persisted["report_artifact"].endswith("/result.json")
    assert persisted["attempts"][0]["patch_artifact"].endswith("/patch.diff")
