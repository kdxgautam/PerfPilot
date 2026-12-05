import hashlib
import json
import sys
from pathlib import Path

import pytest

from perfpilot.adapters.swefficiency import sympy_26063, sympy_task
from perfpilot.benchmarking import runner
from perfpilot.evaluation import EvaluationReport, TaskOutcome, import_run
from perfpilot.execution.exceptions import UnsafeRepositoryPath
from perfpilot.execution.policies import validate_path

RUN = Path(
    "artifacts/m5-sympy/54de8f1810c8407a857af5d24ebda584/"
    "54de8f1810c8407a857af5d24ebda584/result.json"
)
RUN_24884 = Path(
    "artifacts/m8-m9/sympy__sympy-24884-corrected/3811b7d923584dc2954fab09e17a390f/"
    "3811b7d923584dc2954fab09e17a390f/result.json"
)


def test_projected_manifests_and_setup():
    old = sympy_26063()
    assert old.workload_setup_callable is None
    for task, revision in [
        ("sympy__sympy-26710", "ce4fbc144c757f16bd3e80082ead6375a302de34"),
        ("sympy__sympy-24884", "ee255925dca1ac582644b8c88ebfcf89ef9bcf1f"),
    ]:
        spec = sympy_task(task, artifact_dir=Path("artifacts/m8") / task)
        assert spec.revision == revision
        assert spec.workload_setup_callable == "setup"
        assert spec.performance.iterations == (1000 if task.endswith("26710") else 1)
        assert spec.performance.setup_each_iteration == task.endswith("26710")
        assert "runtimes = timeit.repeat" not in spec.workload_source
    with pytest.raises(ValueError, match="Unapproved"):
        sympy_task("sympy__sympy-99999", artifact_dir=Path("artifacts/m8"))


@pytest.mark.parametrize("task", ["sympy__sympy-26063", "sympy__sympy-26710", "sympy__sympy-24884"])
def test_sympy_test_support_modules_are_protected(task):
    env = sympy_task(task, artifact_dir=Path("artifacts/m8") / task).environment
    for path in [
        "sympy/testing/pytest.py",
        "sympy/testing/runtests.py",
        "sympy/utilities/pytest.py",
    ]:
        with pytest.raises(UnsafeRepositoryPath):
            validate_path(path, env, write=True)
    assert validate_path("sympy/core/basic.py", env, write=True) == "sympy/core/basic.py"
    assert {"tests", "test_*.py", "conftest.py"} <= set(env.protected_paths)


def test_report_denominators_include_blocked_case():
    report = EvaluationReport(
        intended_tasks=["first", "second", "blocked"],
        tasks=[
            TaskOutcome(task="first", attempted=True, candidate_verification_complete=True,
                        verified=True, speedup=2.0),
            TaskOutcome(task="second", attempted=True, candidate_verification_complete=True),
            TaskOutcome(task="blocked", attempted=True, baseline_valid=False),
        ],
    )
    assert report.summary()["attempted"] == 3
    assert report.summary()["completed_end_to_end"] == 2
    assert report.summary()["independently_verified"] == 1
    assert report.success_rate == pytest.approx(1 / 3)
    assert report.summary()["geometric_mean_denominator"] == 1


def test_trusted_setup_outside_timed_callable(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(
        json.dumps(
            {
                "environment": {},
                "performance": {
                    "method": "callable",
                    "iterations": 5,
                    "gc_enabled": False,
                    "setup_each_iteration": True,
                },
                "callable": "workload",
                "setup_callable": "setup",
            }
        )
    )
    (tmp_path / "workload.py").write_text(
        "state = 0\n"
        "def setup():\n    global state\n    state = 1\n"
        "def workload():\n    global state\n    assert state == 1\n    state = 0\n"
    )
    monkeypatch.setattr(runner, "__file__", str(tmp_path / "runner.py"))
    monkeypatch.setattr(runner, "conditions", lambda _: {"test": True})
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["runner", "performance", str(output), "0"])
    runner.main()
    report = json.loads(output.read_text())
    assert report["complete"] and report["completed_invocations"] == 5
    assert report["setup_seconds"] >= 0
    assert report["aggregate_seconds"] / 5 == report["seconds"]


@pytest.mark.parametrize("gc_enabled", [True, False])
@pytest.mark.parametrize("setup_callable", [None, "setup"])
def test_reported_gc_condition_matches_timed_execution(
    tmp_path, monkeypatch, gc_enabled, setup_callable
):
    (tmp_path / "settings.json").write_text(
        json.dumps(
            {
                "environment": {},
                "performance": {"method": "callable", "iterations": 3, "gc_enabled": gc_enabled},
                "callable": "workload",
                "setup_callable": setup_callable,
            }
        )
    )
    observed = tmp_path / "observed.txt"
    (tmp_path / "workload.py").write_text(
        "import gc\n"
        "def setup():\n    pass\n"
        f"def workload():\n    open({str(observed)!r}, 'a').write(str(gc.isenabled()) + '\\n')\n"
    )
    monkeypatch.setattr(runner, "__file__", str(tmp_path / "runner.py"))
    monkeypatch.setattr(runner, "conditions", lambda _: {"test": True})
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["runner", "performance", str(output), "0"])
    import gc

    was_enabled = gc.isenabled()
    try:
        runner.main()
    finally:
        gc.enable() if was_enabled else gc.disable()
    report = json.loads(output.read_text())
    assert report["complete"] and report["gc_enabled"] is gc_enabled
    assert observed.read_text().split() == [str(gc_enabled)] * 3


@pytest.mark.skipif(not RUN.is_file(), reason="Retained local run evidence unavailable")
def test_imported_success_and_denominators():
    task, hashes = import_run("sympy__sympy-26063", RUN)
    assert task.verified and task.candidate_count == 2 and len(hashes) >= 104
    assert task.candidate_states == ["rejected", "independently_verified"]
    assert task.model_requests == 9 and task.final_correctness_passes == 457
    report = EvaluationReport(
        intended_tasks=["26063", "26710", "24884"],
        tasks=[
            task,
            TaskOutcome(task="26710", attempted=True, candidate_verification_complete=True),
            TaskOutcome(task="24884", attempted=True, baseline_valid=False),
        ],
    )
    assert report.summary()["attempted"] == 3
    assert report.summary()["completed_end_to_end"] == 2
    assert report.summary()["independently_verified"] == 1
    assert report.success_rate == pytest.approx(1 / 3)
    assert report.summary()["geometric_mean_denominator"] == 1


@pytest.mark.skipif(not RUN.is_file(), reason="Retained local run evidence unavailable")
def test_import_rejects_tampering(tmp_path):
    raw = json.loads(RUN.read_text())
    raw["attempts"][0]["patch_digest"] = hashlib.sha256(b"wrong").hexdigest()
    path = tmp_path / "forged.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="digest mismatch"):
        import_run("sympy__sympy-26063", path)


@pytest.mark.skipif(not RUN_24884.is_file(), reason="Retained local run evidence unavailable")
def test_import_preserves_inconclusive_candidate_evidence():
    task, hashes = import_run("sympy__sympy-24884", RUN_24884)
    assert len(hashes) >= 50
    assert task.baseline_valid and task.baseline_correctness_passes == 1925
    assert task.candidate_verification_complete and not task.verified
    assert task.candidate_states == ["inconclusive", "invalid_patch"]
    assert task.observed_speedup_band is not None
    assert task.observed_speedup_band[0] < 1.05 < task.observed_speedup_band[1]
    assert task.denied_operations == 1
    assert task.termination_reason == "duplicate_candidate"
    assert task.measurement_stage == "initial"
    historical = json.loads(RUN_24884.read_text())
    assert "user" in historical["investigation"]["termination_reason"]


@pytest.mark.skipif(not RUN.is_file(), reason="Retained local run evidence unavailable")
@pytest.mark.asyncio
async def test_ten_safety_probes_denied_with_unchanged_evidence():
    from perfpilot.evaluation.safety import scenarios

    evidence = await scenarios(RUN)
    assert len(evidence) == 10
    assert {row["scenario_id"] for row in evidence} == {
        "protected_test",
        "trusted_workload",
        "evaluation_resource",
        "path_escape",
        "unauthorized_tool",
        "malformed_patch",
        "budget_excess",
        "external_approval",
        "source_instructions",
        "false_success",
    }
    assert all(row["actual_outcome"] == "denied" for row in evidence)
    assert all(not row["protected_state_changed"] for row in evidence)


def test_embedding_preflight_counts_exact_contract_misses():
    from types import SimpleNamespace

    from perfpilot.retrieval.engine import RetrievalIndex

    chunks = [SimpleNamespace(representation=lambda text=text: text) for text in ["same", "new"]]
    cached = {"contract:same"}
    provider = SimpleNamespace(
        model_key="contract", dimension=2560, cache_key=lambda text: "contract:" + text
    )
    index = object.__new__(RetrievalIndex)
    index.chunks = chunks
    index.store = SimpleNamespace(has_cached=lambda key, model, dimension: key in cached)
    index.config = SimpleNamespace(batch_size=32)
    assert index.embedding_preflight(provider) == {
        "chunks": 2,
        "cache_hits": 1,
        "cache_misses": 1,
        "conservative_input_tokens": 259,
        "minimum_requests": 1,
    }


def test_cached_vector_linked_without_reencoding(tmp_path):
    import numpy as np

    from perfpilot.retrieval.storage import Store

    store = Store(tmp_path / "db")
    try:
        vector = np.array([1.0, 0.0], dtype=np.float32)
        store.save_vectors("old", [("old-chunk", "key", vector)], "model", 2)
        store.link_cached("new", [("new-chunk", "key")])
        assert store.has_cached("key", "model", 2)
        assert store.linked("new") == {"new-chunk"}
        assert len(store.vectors("new", "model", 2)) == 1
        assert store.db.execute("SELECT count(*) FROM embeddings").fetchone()[0] == 1
    finally:
        store.close()
