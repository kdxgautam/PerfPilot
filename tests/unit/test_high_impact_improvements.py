"""Tests for live differential wiring, Superlinked cost reporting, and prompt calibration."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from perfpilot.adapters.custom import CustomConfigError, CustomTarget, load_custom
from perfpilot.agents.combined_budget import CombinedCeiling
from perfpilot.agents.model_contract import load_contract
from perfpilot.agents.superlinked_provider import SuperlinkedProvider
from perfpilot.cli.report import write_report
from perfpilot.differential.gate import (
    read_differential_artifact,
    run_post_confirmation_differential,
)
from perfpilot.differential.runner import observe_callable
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
from perfpilot.schemas.optimization import Attempt, WorkflowResult
from perfpilot.studio import local
from perfpilot.studio.workload_discovery import discover_workload
from perfpilot.studio.workload_generate import (
    _build_prompt,
    execute_ai_generation,
    plan_ai_generation,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
IMAGE = "sha256:" + "a" * 64
PATCH = (
    "diff --git a/pkg/core.py b/pkg/core.py\n--- a/pkg/core.py\n+++ b/pkg/core.py\n"
    "@@ -1 +1 @@\n-x = slow()\n+x = fast()\n"
)
PATCH_DIGEST = hashlib.sha256(PATCH.encode()).hexdigest()


def _config_toml(extra: str = "") -> str:
    return f"""schema_version = 1

[task]
id = "demo-diff"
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
{extra}"""


def _make_accepted_run(
    tmp_path: Path, extra_toml: str = ""
) -> tuple[CustomTarget, str, Path]:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "workload.py").write_text("def workload():\n    return 1\n")
    (cfg_dir / "perfpilot.toml").write_text(_config_toml(extra_toml))
    artifacts = tmp_path / "artifacts"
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
        ver_path = str(ver_mgr.root / vid / vid / "result.json")
        final.artifacts["report"] = ver_path
        await ver_mgr.write_json(vid, final.model_dump(mode="json"))

        run_mgr = ArtifactManager(art_dir, run_id, [])
        run_dir = run_mgr.root / run_id / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        patch_path = str(run_dir / "patch.diff")
        (run_dir / "patch.diff").write_text(PATCH)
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
                    patch_artifact=patch_path,
                    verification_artifact=ver_path,
                )
            ],
            final_verification_artifact=ver_path,
            final_verdict="accepted",
            final_speedup=2.0,
            selected_patch=PATCH,
        )
        await run_mgr.write_json(run_id, wf.model_dump(mode="json"))
        (run_dir / "events.jsonl").write_text("")
        return run_id, run_dir

    run_id, run_dir = asyncio.run(_persist())
    return target, run_id, run_dir


@pytest.mark.parametrize("bad_path", ["/etc/passwd", "../secret.json", "a\\b.json", ""])
def test_differential_section_rejects_unsafe_corpus_paths(
    tmp_path: Path, bad_path: str
) -> None:
    extra = f"""
[verification]
differential_policy = "required"

[differential]
callable_module = "mod"
callable_name = "fn"
corpus_paths = [{json.dumps(bad_path)}]
"""
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "workload.py").write_text("def workload():\n    return 1\n")
    (cfg_dir / "perfpilot.toml").write_text(_config_toml(extra))
    with pytest.raises(CustomConfigError, match="safe relative POSIX paths"):
        load_custom(cfg_dir / "perfpilot.toml", artifact_root=tmp_path / "artifacts")


def test_post_confirmation_differential_off_and_missing_section(tmp_path: Path) -> None:
    # Off + no section -> skipped completely.
    target_off, run_off, dir_off = _make_accepted_run(tmp_path / "off")
    assert run_post_confirmation_differential(target_off, run_off) is None
    assert read_differential_artifact(dir_off) is None

    # Required + no [differential] section -> fails closed and blocks report export.
    target_req, run_req, dir_req = _make_accepted_run(
        tmp_path / "req",
        extra_toml='\n[verification]\ndifferential_policy = "required"\n',
    )
    decision = run_post_confirmation_differential(target_req, run_req)
    assert decision is not None
    assert decision.export_allowed is False
    assert decision.effective_verdict == "differential_rejected"
    assert read_differential_artifact(dir_req) == decision
    report = write_report(target_req, run_req)
    assert report["independently_verified"] is False


def test_post_confirmation_differential_pass_regression_and_unsupported(tmp_path: Path) -> None:
    extra_table = """
[verification]
differential_policy = "required"

[differential]
callable_module = "tabulate"
callable_name = "tabulate"
adversarial = "table"
max_cases = 20
"""

    def _orig(rows: object, **_kw: object) -> str:
        return json.dumps(rows, sort_keys=True, ensure_ascii=False)

    def _buggy(rows: object, **_kw: object) -> str:
        return json.dumps(rows, sort_keys=True, ensure_ascii=False).replace("\\n", " ")

    # Passing
    t_ok, r_ok, d_ok = _make_accepted_run(tmp_path / "ok", extra_toml=extra_table)
    dec_ok = run_post_confirmation_differential(
        t_ok,
        r_ok,
        runner_factory=lambda _env, _patch: lambda s: observe_callable(_orig, s.cases),
    )
    assert dec_ok is not None
    assert dec_ok.export_allowed is True
    assert dec_ok.confirmation_level == "differential_confirmed"
    assert read_differential_artifact(d_ok) == dec_ok
    assert write_report(t_ok, r_ok)["independently_verified"] is True

    # Regression
    t_bad, r_bad, _ = _make_accepted_run(tmp_path / "bad", extra_toml=extra_table)
    dec_bad = run_post_confirmation_differential(
        t_bad,
        r_bad,
        runner_factory=lambda _env, patch: lambda s: observe_callable(
            _buggy if patch else _orig, s.cases
        ),
    )
    assert dec_bad is not None
    assert dec_bad.export_allowed is False
    assert dec_bad.effective_verdict == "differential_rejected"
    assert write_report(t_bad, r_bad)["independently_verified"] is False

    # Empty corpus / adversarial="none" -> unsupported, fails closed under required
    extra_empty = """
[verification]
differential_policy = "required"

[differential]
callable_module = "mod"
callable_name = "fn"
corpus_paths = ["missing.json"]
adversarial = "none"
"""
    t_emp, r_emp, _ = _make_accepted_run(tmp_path / "empty", extra_toml=extra_empty)
    dec_emp = run_post_confirmation_differential(t_emp, r_emp)
    assert dec_emp is not None
    assert dec_emp.export_allowed is False
    assert dec_emp.differential is not None
    assert dec_emp.differential.status == "unsupported"


def test_superlinked_provider_tracks_last_cost_usd(tmp_path: Path) -> None:
    contract_path = REPO_ROOT / "examples" / "models" / "deepseek-v4.1-flash-high.json"
    if not contract_path.is_file():
        pytest.skip("DeepSeek contract not present")
    contract = load_contract(contract_path)
    ledger = tmp_path / "llm-ledger.sqlite"
    sie = tmp_path / "index.sqlite"
    combined = CombinedCeiling(sie_store=sie, llm_ledger=ledger, ceiling_usd=20.0)
    provider = SuperlinkedProvider(
        "test-key",
        contract,
        combined=combined,
        ledger=ledger,
        client=object(),
    )
    assert provider.last_cost_usd is None
    provider.db.execute(
        "INSERT INTO attempts (id, run, reserved, settled, provider, model) VALUES (?,?,?,?,?,?)",
        ("a1", "r1", 0.05, None, "superlinked", contract.model),
    )
    provider.db.commit()
    rec: dict[str, Any] = {}
    provider._settle("a1", 0.00402, rec, "credits_header")
    assert provider.last_cost_usd == 0.00402
    assert rec["charge_usd"] == 0.00402
    provider.db.close()


def test_build_prompt_and_ai_generation_surface_cost_and_repetitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repositories" / "tiny"
    (repo / "tiny").mkdir(parents=True)
    (repo / "tiny" / "__init__.py").write_text("def compute(x):\n    return x * 2\n")
    (repo / "README.rst").write_text("tiny lib\n")
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@e.invalid"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    disc = discover_workload(repo, repo_id="local-tiny-000001", revision=rev)
    prompt = _build_prompt("local-tiny-000001", disc, "=== FILE: README.rst ===\ntiny")
    assert "REPETITIONS" in prompt

    repo_id = "local-tiny-000001"
    monkeypatch.setattr(local, "source_for", lambda _root, _id: repo)
    artifacts = tmp_path / "artifacts"
    plan = plan_ai_generation(
        tmp_path,
        artifacts,
        repo_id,
        provider="openai",
        max_usd=0.10,
    )

    class _FakeProvider:
        last_cost_usd = 0.00402

        async def respond(
            self, _prompt: str, schema: Any, *_args: Any
        ) -> Any:
            return schema.model_validate(
                {
                    "workload_source": (
                        "from tiny import compute\n"
                        "REPETITIONS = 10\n"
                        "def setup():\n    pass\n"
                        "def workload():\n    return [compute(i) for i in range(REPETITIONS)]\n"
                    ),
                    "selected_apis": ["tiny.compute"],
                    "input_provenance": "synthetic",
                    "expected_behavior": "returns doubled ints",
                    "rationale": "covers compute",
                    "coverage_gaps": [],
                }
            )

    draft = execute_ai_generation(
        tmp_path,
        artifacts,
        repo_id,
        plan_id=plan.plan_id,
        plan_sha256=plan.plan_sha256,
        confirm=plan.confirmation_phrase,
        provider_factory=lambda _plan: _FakeProvider(),
    )
    assert draft.cost_usd == 0.00402
