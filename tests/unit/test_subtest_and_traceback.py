"""Unit tests for unittest.subTest folding and container traceback surfacing."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from perfpilot.benchmarking.comparison import correctness
from perfpilot.benchmarking.runner import PROTOCOL, Reporter
from perfpilot.schemas.benchmarking import Overhead, RunEvidence
from perfpilot.schemas.execution import ExecutionResult, ExecutionStatus
from perfpilot.studio.workload_validate import _extract_run_errors, static_check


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
