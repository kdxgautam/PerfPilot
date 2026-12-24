"""Unit tests for M25.3 differential gate, policy, report, and Studio integration."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from perfpilot.adapters.custom import CustomTarget, load_custom
from perfpilot.cli.codes import Refused
from perfpilot.cli.report import write_report
from perfpilot.differential.corpus import build_adversarial_table_cases
from perfpilot.differential.gate import (
    DIFFERENTIAL_ARTIFACT_NAME,
    evaluate_differential_gate,
    read_differential_artifact,
    verify_confirmed_patch_differential,
    write_differential_artifact,
)
from perfpilot.differential.runner import corpus_digest, observe_callable
from perfpilot.execution.artifacts import ArtifactManager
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
from perfpilot.schemas.differential import (
    CaseMismatch,
    DifferentialPolicy,
    DifferentialSpec,
    DifferentialVerdict,
)
from perfpilot.schemas.optimization import Attempt, WorkflowResult
from perfpilot.studio import reports as studio_reports

IMAGE = "sha256:" + "a" * 64
PATCH = (
    "diff --git a/pkg/core.py b/pkg/core.py\n--- a/pkg/core.py\n+++ b/pkg/core.py\n"
    "@@ -1 +1 @@\n-x = slow()\n+x = fast()\n"
)
PATCH_DIGEST = hashlib.sha256(PATCH.encode()).hexdigest()


def _make_config(policy_line: str = "") -> str:
    verification = f"\n[verification]\n{policy_line}\n" if policy_line else ""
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
{verification}"""


def _make_verdict(status: str) -> DifferentialVerdict:
    mismatches = (
        [
            CaseMismatch(
                case_id="adv_table_0004",
                kind="value_mismatch",
                baseline_summary="str: 'a\\nb'",
                candidate_summary="str: 'ab'",
                tags=["multiline", "maxcolwidths"],
            )
        ]
        if status == "semantic_difference"
        else []
    )
    return DifferentialVerdict(
        status=status,  # type: ignore[arg-type]
        seed=7,
        corpus_sha256="c" * 64,
        cases_total=20,
        cases_compared=20 if status in ("passed", "semantic_difference") else 0,
        mismatches_total=len(mismatches),
        mismatches_sample=mismatches,
        baseline_repeatable=status != "oracle_invalid",
        elapsed_seconds=0.12,
        limitations=["Empirical check only, not proof of equivalence."],
        reason=f"verdict={status}",
    )


@pytest.mark.parametrize(
    "status",
    [
        None,
        "passed",
        "semantic_difference",
        "oracle_invalid",
        "unsupported",
        "timed_out",
        "error",
    ],
)
@pytest.mark.parametrize("policy", ["off", "advisory", "required"])
def test_gate_matrix_all_policies_and_statuses(
    policy: DifferentialPolicy, status: str | None
) -> None:
    verdict = None if status is None else _make_verdict(status)
    decision = evaluate_differential_gate(
        host_verified=True,
        host_verdict="accepted",
        policy=policy,
        verdict=verdict,
        patch_digest=PATCH_DIGEST,
    )
    if policy == "required":
        if status == "passed":
            assert decision.export_allowed is True
            assert decision.effective_verdict == "accepted"
            assert decision.confirmation_level == "differential_confirmed"
        else:
            assert decision.export_allowed is False
            assert decision.effective_verdict == "differential_rejected"
            assert decision.confirmation_level == "not_confirmed"
    elif policy == "advisory":
        assert decision.export_allowed is True
        assert decision.effective_verdict == "accepted"
        assert decision.confirmation_level == (
            "differential_confirmed" if status == "passed" else "test_confirmed"
        )
    else:
        assert decision.export_allowed is True
        assert decision.effective_verdict == "accepted"
        assert decision.confirmation_level == (
            "differential_confirmed" if status == "passed" else "test_confirmed"
        )


def test_gate_never_confirms_unverified_host_candidate() -> None:
    decision = evaluate_differential_gate(
        host_verified=False,
        host_verdict="inconclusive",
        policy="required",
        verdict=_make_verdict("passed"),
        patch_digest=PATCH_DIGEST,
    )
    assert decision.export_allowed is False
    assert decision.effective_verdict == "inconclusive"
    assert decision.confirmation_level == "not_confirmed"


def test_verify_confirmed_patch_differential_pass_and_regression() -> None:
    cases = build_adversarial_table_cases(seed=0, count=8)
    spec = DifferentialSpec(
        callable_module="tabulate",
        callable_name="tabulate",
        cases=cases,
    )

    def _orig(rows: object, **_kw: object) -> str:
        return json.dumps(rows, sort_keys=True, ensure_ascii=False)

    def _buggy(rows: object, **_kw: object) -> str:
        text = json.dumps(rows, sort_keys=True, ensure_ascii=False)
        return text.replace("\\n", " ")

    passed = verify_confirmed_patch_differential(
        spec=spec,
        patch_digest=PATCH_DIGEST,
        baseline_runner=lambda s: observe_callable(_orig, s.cases),
        candidate_runner=lambda s: observe_callable(_orig, s.cases),
        policy="required",
    )
    assert passed.export_allowed is True
    assert passed.confirmation_level == "differential_confirmed"
    assert passed.differential is not None
    assert passed.differential.corpus_sha256 == corpus_digest(spec)

    rejected = verify_confirmed_patch_differential(
        spec=spec,
        patch_digest=PATCH_DIGEST,
        baseline_runner=lambda s: observe_callable(_orig, s.cases),
        candidate_runner=lambda s: observe_callable(_buggy, s.cases),
        policy="required",
    )
    assert rejected.export_allowed is False
    assert rejected.effective_verdict == "differential_rejected"
    assert rejected.confirmation_level == "not_confirmed"
    assert rejected.differential is not None
    assert rejected.differential.status == "semantic_difference"
    assert rejected.differential.mismatches_total > 0


def test_differential_policy_default_off_and_preserves_spec_digest(tmp_path: Path) -> None:
    base_dir = tmp_path / "cfg_off"
    base_dir.mkdir()
    (base_dir / "workload.py").write_text("def workload():\n    return 1\n")
    (base_dir / "perfpilot.toml").write_text(_make_config())
    target_off = load_custom(base_dir / "perfpilot.toml", artifact_root=tmp_path / "artifacts")
    assert target_off.config.verification.differential_policy == "off"

    req_dir = tmp_path / "cfg_req"
    req_dir.mkdir()
    (req_dir / "workload.py").write_text("def workload():\n    return 1\n")
    (req_dir / "perfpilot.toml").write_text(_make_config('differential_policy = "required"'))
    target_req = load_custom(req_dir / "perfpilot.toml", artifact_root=tmp_path / "artifacts")
    assert target_req.config.verification.differential_policy == "required"
    # TOML bytes differ so config_sha256 (embedded in provenance) differs; the engine spec
    # and VerificationPolicy remain byte-identical so existing configs keep identical digests.
    assert target_req.config_sha256 != target_off.config_sha256
    assert target_req.spec.model_dump(exclude={"provenance"}) == target_off.spec.model_dump(
        exclude={"provenance"}
    )
    assert target_req.retrieval == target_off.retrieval


def test_artifact_write_read_and_symlink_refusal(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    assert read_differential_artifact(run_dir) is None

    decision = evaluate_differential_gate(
        host_verified=True,
        host_verdict="accepted",
        policy="required",
        verdict=_make_verdict("passed"),
        patch_digest=PATCH_DIGEST,
    )
    out = write_differential_artifact(run_dir, decision)
    assert out.name == DIFFERENTIAL_ARTIFACT_NAME
    loaded = read_differential_artifact(run_dir)
    assert loaded == decision

    # Symlink target must be refused for both read and write.
    sym_dir = tmp_path / "sym_run"
    sym_dir.mkdir()
    os.symlink(out, sym_dir / DIFFERENTIAL_ARTIFACT_NAME)
    with pytest.raises(ValueError, match="symlink"):
        read_differential_artifact(sym_dir)
    with pytest.raises(ValueError, match="symlink"):
        write_differential_artifact(sym_dir, decision)


def _create_studio_run(
    root: Path, *, policy_line: str = ""
) -> tuple[CustomTarget, Path, str, Path]:
    cfg_dir = root / "examples" / "custom" / "tabulate"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "workload.py").write_text("def workload():\n    pass\n")
    (cfg_dir / "perfpilot.toml").write_text(_make_config(policy_line))
    artifacts = root / "artifacts"
    target = load_custom(cfg_dir / "perfpilot.toml", artifact_root=artifacts)

    def _run_ev() -> RunEvidence:
        return RunEvidence(overhead=Overhead(cleanup_confirmed=True))

    def _check() -> VerificationResult:
        return VerificationResult(
            verification_id=uuid.uuid4().hex,
            candidate_id=uuid.uuid4().hex,
            patch_digest=PATCH_DIGEST,
            baseline=BaselineResult(
                baseline_id=uuid.uuid4().hex,
                benchmark_id=target.spec.benchmark_id,
                fingerprint="f" * 64,
                created_at=datetime.now(UTC),
                valid=True,
                reasons=[],
                correctness=CorrectnessResult(passed=12, complete=True, runs=[_run_ev()]),
                performance=PerformanceResult(
                    method="callable",
                    samples=[1.0, 1.0],
                    median=1.0,
                    cv=0.01,
                    valid=True,
                    reliable=True,
                    runs=[_run_ev()],
                ),
                identity={},
            ),
            correctness=CorrectnessResult(passed=12, complete=True, runs=[_run_ev()]),
            performance=PerformanceResult(
                method="callable",
                samples=[0.8, 0.8],
                median=0.8,
                cv=0.01,
                valid=True,
                reliable=True,
                runs=[_run_ev()],
            ),
            comparison=Comparison(
                verdict=Verdict.ACCEPTED,
                reasons=["faster"],
                speedup=1.25,
                observed_speedup_band=(1.20, 1.30),
            ),
            policy=VerificationPolicy(),
            explanation="",
            lock_wait_seconds=0,
            total_seconds=1,
        )

    async def _build() -> tuple[str, Path]:
        art_dir = target.spec.environment.artifact_dir
        run_id = uuid.uuid4().hex
        final = _check()
        vid = final.verification_id
        ver_mgr = ArtifactManager(art_dir, vid, [])
        ver_path = str(ver_mgr.root / vid / vid / "result.json")
        final.artifacts["report"] = ver_path
        await ver_mgr.write_json(vid, final.model_dump(mode="json"))

        run_mgr = ArtifactManager(art_dir, run_id, [])
        patch_path = str(run_mgr.root / run_id / run_id / "patch.diff")
        patch_file = run_mgr.root / run_id / run_id / "patch.diff"
        patch_file.parent.mkdir(parents=True, exist_ok=True)
        patch_file.write_text(PATCH)
        wf = WorkflowResult(
            run_id=run_id,
            status="succeeded",
            provider="fake",
            model="fake-model",
            total_seconds=10.0,
            attempts=[
                Attempt(
                    hypothesis_id="h1",
                    patch_digest=PATCH_DIGEST,
                    verdict="accepted",
                    reason="faster",
                    speedup=1.25,
                    patch_artifact=patch_path,
                    verification_artifact=ver_path,
                )
            ],
            final_verification_artifact=ver_path,
            final_verdict="accepted",
            final_speedup=1.25,
            selected_patch=PATCH,
        )
        await run_mgr.write_json(run_id, wf.model_dump(mode="json"))
        (run_mgr.root / run_id / run_id / "events.jsonl").write_text("")
        return run_id, run_mgr.root / run_id / run_id

    run_id, run_dir = asyncio.run(_build())
    return target, artifacts, run_id, run_dir


def test_report_and_studio_integration_off_mode_backward_compatible(tmp_path: Path) -> None:
    target, artifacts, run_id, _ = _create_studio_run(tmp_path)
    summary = write_report(target, run_id)
    assert summary["independently_verified"] is True
    assert summary["verdict"] == "accepted"

    evidence = json.loads(
        (target.spec.environment.artifact_dir / "reports" / run_id / "evidence.json").read_text()
    )
    assert evidence["host_verdict"]["confirmation_level"] == "test_confirmed"
    assert evidence["differential"] is None

    studio_data = studio_reports.build(tmp_path, artifacts, "tabulate", run_id)
    assert studio_data["summary"]["confirmation_level"] == "test_confirmed"
    assert studio_data["differential"] is None
    assert studio_data["accepted_patch_available"] is True
    _, verified = studio_reports.patch_bytes(tmp_path, artifacts, "tabulate", run_id, PATCH_DIGEST)
    assert verified is True


def test_report_and_studio_required_missing_blocks_export(tmp_path: Path) -> None:
    target, artifacts, run_id, _ = _create_studio_run(
        tmp_path, policy_line='differential_policy = "required"'
    )
    summary = write_report(target, run_id)
    assert summary["independently_verified"] is False
    assert summary["verdict"] == "differential_rejected"
    assert summary["speedup"] is None

    md = (target.spec.environment.artifact_dir / "reports" / run_id / "report.md").read_text()
    assert "## Differential verification" in md
    assert "not_confirmed" in md

    studio_data = studio_reports.build(tmp_path, artifacts, "tabulate", run_id)
    assert studio_data["summary"]["confirmation_level"] == "not_confirmed"
    assert studio_data["accepted_patch_available"] is False
    _, verified = studio_reports.patch_bytes(tmp_path, artifacts, "tabulate", run_id, PATCH_DIGEST)
    assert verified is False


def test_report_and_studio_required_passed_and_regression(tmp_path: Path) -> None:
    # Passing required differential check
    root_ok = tmp_path / "ok"
    target_ok, art_ok, run_ok, dir_ok = _create_studio_run(
        root_ok, policy_line='differential_policy = "required"'
    )
    write_differential_artifact(
        dir_ok,
        evaluate_differential_gate(
            host_verified=True,
            host_verdict="accepted",
            policy="required",
            verdict=_make_verdict("passed"),
            patch_digest=PATCH_DIGEST,
        ),
    )
    res_ok = write_report(target_ok, run_ok)
    assert res_ok["independently_verified"] is True
    md_ok = (target_ok.spec.environment.artifact_dir / "reports" / run_ok / "report.md").read_text()
    assert "## Differential verification" in md_ok
    assert "c" * 64 in md_ok
    assert "Seed: `7`" in md_ok
    assert "Empirical check only" in md_ok
    data_ok = studio_reports.build(root_ok, art_ok, "tabulate", run_ok)
    assert data_ok["summary"]["confirmation_level"] == "differential_confirmed"
    assert data_ok["accepted_patch_available"] is True
    _, verified_ok = studio_reports.patch_bytes(root_ok, art_ok, "tabulate", run_ok, PATCH_DIGEST)
    assert verified_ok is True

    # Semantic difference under required policy (marked as post-hoc audit)
    root_bad = tmp_path / "bad"
    target_bad, art_bad, run_bad, dir_bad = _create_studio_run(
        root_bad, policy_line='differential_policy = "required"'
    )
    write_differential_artifact(
        dir_bad,
        evaluate_differential_gate(
            host_verified=True,
            host_verdict="accepted",
            policy="required",
            verdict=_make_verdict("semantic_difference"),
            patch_digest=PATCH_DIGEST,
            is_post_hoc_audit=True,
        ),
    )
    res_bad = write_report(target_bad, run_bad)
    assert res_bad["independently_verified"] is False
    assert res_bad["verdict"] == "differential_rejected"
    md_bad = (
        target_bad.spec.environment.artifact_dir / "reports" / run_bad / "report.md"
    ).read_text()
    assert "post-hoc audit (separate from historical host verdict)" in md_bad
    assert "adv_table_0004" in md_bad
    assert "multiline, maxcolwidths" in md_bad
    data_bad = studio_reports.build(root_bad, art_bad, "tabulate", run_bad)
    assert data_bad["differential"]["host_verdict"] == "accepted"
    assert data_bad["differential"]["effective_verdict"] == "differential_rejected"
    assert data_bad["accepted_patch_available"] is False
    _, verified_bad = studio_reports.patch_bytes(
        root_bad, art_bad, "tabulate", run_bad, PATCH_DIGEST
    )
    assert verified_bad is False


def test_report_refuses_mismatched_differential_patch_digest(tmp_path: Path) -> None:
    target, artifacts, run_id, run_dir = _create_studio_run(
        tmp_path, policy_line='differential_policy = "required"'
    )
    write_differential_artifact(
        run_dir,
        evaluate_differential_gate(
            host_verified=True,
            host_verdict="accepted",
            policy="required",
            verdict=_make_verdict("passed"),
            patch_digest="0" * 64,
        ),
    )
    with pytest.raises(Refused, match="patch digest"):
        write_report(target, run_id)
    with pytest.raises(studio_reports.ReportError) as exc_info:
        studio_reports.build(tmp_path, artifacts, "tabulate", run_id)
    assert exc_info.value.status == 409
