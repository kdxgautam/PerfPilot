"""Unit tests for unittest.subTest folding and container traceback surfacing."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from perfpilot.benchmarking.comparison import correctness
from perfpilot.benchmarking.runner import PROTOCOL, Reporter
from perfpilot.schemas.benchmarking import Overhead, RunEvidence
from perfpilot.schemas.execution import ExecutionResult, ExecutionStatus
from perfpilot.schemas.workload_discovery import ContainerSmokeResult
from perfpilot.studio import local
from perfpilot.studio.workload_validate import (
    _extract_dynamic_timestamp_tests,
    _extract_run_errors,
    static_check,
    validate_workload,
)


def _run_pytest_with_reporter(test_file: Path) -> tuple[Reporter, int]:
    reporter = Reporter(pytest)
    code = int(
        pytest.main(
            ["-q", "-p", "no:cacheprovider", "-o", "addopts=", str(test_file)],
            plugins=[reporter],
        )
    )
    return reporter, code


def test_reporter_folds_passing_subtests_without_duplicate_phase_error(tmp_path: Path) -> None:
    test_file = tmp_path / "test_sub_pass.py"
    test_file.write_text(
        "import unittest\n"
        "class Sample(unittest.TestCase):\n"
        "    def test_all_pass(self):\n"
        "        for i in range(4):\n"
        "            with self.subTest(i=i):\n"
        "                self.assertEqual(i, i)\n",
        encoding="utf-8",
    )
    reporter, code = _run_pytest_with_reporter(test_file)
    assert code == 0
    call_events = [e for e in reporter.events if e["phase"] == "call"]
    assert len(call_events) == 1
    assert call_events[0]["outcome"] == "pass"

    now = __import__("datetime").datetime.now(__import__("datetime").UTC)
    run_ev = RunEvidence(
        execution=ExecutionResult(
            execution_id="a" * 32,
            args=["pytest"],
            status=ExecutionStatus.SUCCEEDED,
            exit_code=0,
            stdout="",
            stderr="",
            started_at=now,
            completed_at=now,
            duration_seconds=0.1,
        ),
        report={
            "protocol": PROTOCOL,
            "mode": "correctness",
            "complete": True,
            "exit_code": 0,
            "collected": reporter.collected,
            "events": reporter.events,
            "collection_errors": reporter.collection_errors,
            "deselected": reporter.deselected,
            "conditions": {},
        },
        overhead=Overhead(cleanup_confirmed=True, total_seconds=0.1),
    )
    checked = correctness([run_ev], [])
    assert checked.complete is True
    assert checked.passed == 1
    assert checked.failed == 0
    assert checked.errors == 0
    assert "Duplicate phase evidence" not in checked.reasons


def test_reporter_preserves_failing_subtest_over_subsequent_passes(tmp_path: Path) -> None:
    test_file = tmp_path / "test_sub_fail.py"
    test_file.write_text(
        "import unittest\n"
        "class Sample(unittest.TestCase):\n"
        "    def test_one_fails(self):\n"
        "        for i in range(3):\n"
        "            with self.subTest(i=i):\n"
        "                self.assertNotEqual(i, 1)\n",
        encoding="utf-8",
    )
    reporter, code = _run_pytest_with_reporter(test_file)
    assert code == 1
    call_events = [e for e in reporter.events if e["phase"] == "call"]
    assert len(call_events) == 1
    assert call_events[0]["outcome"] == "fail"
    assert isinstance(call_events[0]["fingerprint"], str)
    assert len(call_events[0]["fingerprint"]) == 64


def test_extract_run_errors_surfaces_tail_and_deduplicates() -> None:
    tb = (
        "Traceback (most recent call last):\n"
        '  File "/opt/perfpilot-verification/runner.py", line 163, in main\n'
        "    setup()\n"
        '  File "/opt/perfpilot-verification/workload.py", line 33, in setup\n'
        "    humanize.naturalday(dt.date(2020, 1, 1), when=dt.date(2020, 1, 1))\n"
        "TypeError: naturalday() got an unexpected keyword argument 'when'\n"
    )
    baseline = SimpleNamespace(
        performance=SimpleNamespace(
            runs=[
                SimpleNamespace(report={"error": tb}),
                SimpleNamespace(report={"error": tb}),
                SimpleNamespace(report={"error": "line1\nline2\n" + "x" * 400}),
                SimpleNamespace(report={"error": "ignored third error"}),
            ]
        ),
        correctness=SimpleNamespace(runs=[]),
    )
    errors = _extract_run_errors(baseline)
    assert len(errors) == 2
    assert "TypeError: naturalday() got an unexpected keyword argument 'when'" in errors[0]
    assert errors[0].startswith("container error: ")
    assert len(errors[1]) <= len("container error: ") + 300

    empty = SimpleNamespace(
        performance=SimpleNamespace(runs=[SimpleNamespace(report={"seconds": 1.0})]),
        correctness=SimpleNamespace(runs=[]),
    )
    assert _extract_run_errors(empty) == []


def test_static_check_rejects_required_args_on_setup_and_workload() -> None:
    res = static_check("def setup():\n    pass\n\ndef workload(state):\n    return state\n")
    assert res.valid is False
    assert "workload() must accept zero required arguments" in res.problems[0]

    res_kw = static_check("def setup(*, cfg):\n    pass\n\ndef workload():\n    return 1\n")
    assert res_kw.valid is False
    assert "setup() must accept zero required arguments" in res_kw.problems[0]


def test_static_check_allows_optional_default_args() -> None:
    res = static_check("def setup(seed=42):\n    pass\n\ndef workload(reps=10):\n    return reps\n")
    assert res.valid is True
    assert res.problems == []


def test_local_inspect_and_propose_supports_pep735_dependency_groups(tmp_path: Path) -> None:
    import subprocess

    repo = tmp_path / "repositories" / "demo"
    (repo / "src" / "demo").mkdir(parents=True)
    (repo / "src" / "demo" / "__init__.py").write_text("def run():\n    return 1\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_demo.py").write_text("def test_ok():\n    assert True\n")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n\n'
        "[dependency-groups]\n"
        'tests = ["pytest", "simplejson", "bad; rm -rf /"]\n'
        'dev = [{ include-group = "tests" }, "mypy"]\n'
    )
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"],
        check=True,
        env=env,
    )
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i"],
        check=True,
        env=env,
    )
    report = local.inspect(repo)
    assert report["test_group_deps"] == ["simplejson"]
    proposal = local.propose(local.local_id("demo"), "demo", report, local.git_state(repo))
    assert "RUN pip install --no-cache-dir simplejson" in proposal["dockerfile"]
    assert local.dockerfile_problems(proposal["dockerfile"]) == []


def test_validate_workload_does_not_claim_setup_failed_when_baseline_tests_abort_early(
    tmp_path: Path,
) -> None:
    import subprocess

    repo = tmp_path / "repositories" / "widget"
    (repo / "widget").mkdir(parents=True)
    (repo / "widget" / "__init__.py").write_text("def work():\n    return 1\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_widget.py").write_text("def test_ok():\n    assert True\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "widget"\n')
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"],
        check=True,
        env=env,
    )
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i"],
        check=True,
        env=env,
    )
    rid = local.local_id("widget")
    prop = local.analyze(tmp_path, rid)["proposal"]
    local.save(
        tmp_path,
        rid,
        {
            "dockerfile": prop["dockerfile"],
            "workload": "def setup():\n    pass\n\ndef workload():\n    return 1\n",
            "config": prop["config"],
        },
    )
    local.set_image_id(tmp_path, rid, "sha256:" + "a" * 64)
    artifacts = tmp_path / "artifacts" / "cli"
    artifacts.mkdir(parents=True)

    def _fake_smoke(_target: object, _src: str) -> ContainerSmokeResult:
        return ContainerSmokeResult(
            executed=True,
            setup_ok=False,
            workload_ok=False,
            repeatable=False,
            output_digest=None,
            sample_seconds=[],
            median_seconds=None,
            cv=None,
            stable=False,
            profile_signal_ok=False,
            baseline_tests_ok=False,
            problems=["Baseline correctness evidence incomplete"],
        )

    record = validate_workload(tmp_path, artifacts, rid, smoke_runner=_fake_smoke)
    assert record.valid is False
    assert "performance smoke skipped because baseline correctness did not pass" in record.problems
    assert "setup() failed in isolated container" not in record.problems
    assert "baseline timing CV exceeds 5% threshold" not in record.problems


def test_validate_candidate_allows_comment_mentions_but_blocks_code_and_harness_tokens() -> None:
    from perfpilot.agents.workflow import validate_candidate
    from perfpilot.schemas.optimization import CandidateProposal, WorkflowConfig

    env = SimpleNamespace(
        model_dump=lambda: {
            "writable_paths": ["src"],
            "protected_paths": [],
            "inaccessible_paths": [],
            "max_patch_bytes": 262144,
        }
    )
    spec = SimpleNamespace(environment=env)
    index = SimpleNamespace(
        snapshot=SimpleNamespace(files=[SimpleNamespace(path="src/mod.py", editable=True)])
    )
    cfg = WorkflowConfig()

    def _proposal(added: str) -> CandidateProposal:
        patch = (
            "diff --git a/src/mod.py b/src/mod.py\n"
            "--- a/src/mod.py\n"
            "+++ b/src/mod.py\n"
            "@@ -1,1 +1,2 @@\n"
            " x = 1\n"
            f"+{added}\n"
        )
        return CandidateProposal(
            hypothesis_id="H1", rationale="r", patch=patch, preservation="p", risks="r"
        )

    assert validate_candidate(_proposal("# checked with pytest"), index, spec, cfg) == [  # type: ignore[arg-type]
        "src/mod.py"
    ]
    with pytest.raises(ValueError, match="prohibited verification or timing manipulation"):
        validate_candidate(_proposal("t = time.perf_counter()"), index, spec, cfg)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="prohibited verification or timing manipulation"):
        validate_candidate(_proposal("# /opt/perfpilot"), index, spec, cfg)  # type: ignore[arg-type]


def test_catalog_spend_reads_settled_plus_reserved_from_both_ledgers(tmp_path: Path) -> None:
    import sqlite3

    from perfpilot.studio import catalog

    artifacts = tmp_path / "artifacts" / "cli"
    artifacts.mkdir(parents=True)
    llm_db = sqlite3.connect(tmp_path / "artifacts" / "llm-ledger.sqlite")
    llm_db.execute(
        "CREATE TABLE attempts (id TEXT, run TEXT, reserved REAL, settled REAL, "
        "provider TEXT, model TEXT)"
    )
    llm_db.execute("INSERT INTO attempts VALUES ('1', 'r', 0.5, 0.25, 'superlinked', 'm')")
    llm_db.commit()
    llm_db.close()

    ret_dir = tmp_path / "artifacts" / "retrieval"
    ret_dir.mkdir(parents=True)
    sie_db = sqlite3.connect(ret_dir / "index.sqlite")
    sie_db.execute(
        "CREATE TABLE requests (id TEXT, reserved REAL, settled REAL, tokens INTEGER)"
    )
    sie_db.execute("INSERT INTO requests VALUES ('1', 1.0, 0.75, 100)")
    sie_db.commit()
    sie_db.close()

    data = catalog.catalog(tmp_path, {}, artifacts=artifacts)
    assert data["spend"]["llm_exposure_usd"] == 0.25
    assert data["spend"]["sie_exposure_usd"] == 0.75
    assert data["spend"]["combined_exposure_usd"] == 1.0


def test_cumulative_budget_ceiling_env_override_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from perfpilot.agents.combined_budget import CombinedCeiling
    from perfpilot.evaluation.authorization import cumulative_budget_ceiling

    monkeypatch.delenv("PERFPILOT_CUMULATIVE_BUDGET_USD", raising=False)
    assert cumulative_budget_ceiling() == 20.0

    monkeypatch.setenv("PERFPILOT_CUMULATIVE_BUDGET_USD", "50")
    assert cumulative_budget_ceiling() == 50.0
    ce = CombinedCeiling(
        sie_store=tmp_path / "index.sqlite",
        llm_ledger=tmp_path / "llm.sqlite",
        ceiling_usd=50.0,
    )
    assert ce.ceiling_usd == 50.0

    for bad in ("0.5", "abc", "500"):
        monkeypatch.setenv("PERFPILOT_CUMULATIVE_BUDGET_USD", bad)
        with pytest.raises(ValueError, match="PERFPILOT_CUMULATIVE_BUDGET_USD"):
            cumulative_budget_ceiling()


async def test_m19_patch_apply_repair_retries_without_consuming_candidate_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_agent_recovery import run
    from test_m19_investigation import PATCHES, Script, events, reviewed, setup
    from test_optimization import SOURCE, FakeVerifier

    from perfpilot.schemas.optimization import CandidateProposal, WorkflowConfig

    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    index.snapshot.files[0].content = SOURCE
    bad_patch = (
        "diff --git a/src/algorithm.py b/src/algorithm.py\n"
        "--- a/src/algorithm.py\n"
        "+++ b/src/algorithm.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def calculate(items):\n"
        "-    return sum(wrong_line)\n"
        "+    return sum(items)\n"
    )
    provider = Script(
        [
            reviewed("H1"),
            CandidateProposal(
                hypothesis_id="H1",
                rationale="bad hunk",
                patch=bad_patch,
                preservation="p",
                risks="r",
            ),
            CandidateProposal(
                hypothesis_id="H1", rationale="fixed", patch=PATCHES[0], preservation="p", risks="r"
            ),
        ]
    )
    cfg = WorkflowConfig(
        investigation_policy="m19",
        candidates=1,
        patch_apply_repairs=1,
    )
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=cfg)
    assert result.status == "accepted"
    assert len(result.attempts) == 1
    assert any(e["event"] == "candidate_patch_repair" for e in events(result))


def test_extract_dynamic_timestamp_tests_flags_wall_clock_parametrize_ids() -> None:
    from datetime import UTC, datetime

    today = datetime.now(UTC)
    ymd = today.strftime("%Y-%m-%d")
    mdy = today.strftime("%m-%d-%Y")
    baseline = SimpleNamespace(
        correctness=SimpleNamespace(
            tests=[
                SimpleNamespace(node_id="tests/test_a.py::test_ok[123]"),
                SimpleNamespace(
                    node_id=(
                        "tests/test_serialization.py::"
                        "test_datetime_field_rfc822[value0-Sun, 10 Nov 2013 01:23:45 -0000-rfc822]"
                    )
                ),
                SimpleNamespace(
                    node_id=(
                        "tests/test_deserialization.py::"
                        f"test_invalid_datetime_deserialization[05:23:51 {ymd}]"
                    )
                ),
                SimpleNamespace(
                    node_id=(
                        "tests/test_deserialization.py::"
                        f"test_invalid_datetime_deserialization[{mdy} 05:23:51]"
                    )
                ),
                SimpleNamespace(
                    node_id=(
                        "tests/test_deserialization.py::"
                        f"test_invalid_datetime_deserialization[{ymd} 05:23:51]"
                    )
                ),
            ]
        )
    )
    flagged = _extract_dynamic_timestamp_tests(baseline)
    assert len(flagged) == 2
    assert all("2013" not in m for m in flagged)
    assert all("dynamic timestamp in parametrized test node_id" in m for m in flagged)
    assert all("narrow [correctness] selections" in m for m in flagged)

    clean = SimpleNamespace(
        correctness=SimpleNamespace(tests=[SimpleNamespace(node_id="tests/test_a.py::test_ok[42]")])
    )
    assert _extract_dynamic_timestamp_tests(clean) == []
