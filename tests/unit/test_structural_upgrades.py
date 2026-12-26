"""Unit tests for the 3 structural workflow upgrades:
1. Host-built search/replace edit blocks (patch_edits.py + patch_mode="edits").
2. Local AST + BM25 retrieval mode (retrieval_mode="local" + SIE 120s timeout).
3. Baseline-relative allowed_baseline_xpasses.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from test_agent_recovery import run
from test_m19_investigation import Script, events, reviewed, setup
from test_optimization import SOURCE, FakeVerifier

from perfpilot.adapters.custom import load_custom
from perfpilot.agents.patch_edits import (
    CandidateProposalEdits,
    FileEdit,
    PatchEditsError,
    build_patch_from_edits,
)
from perfpilot.agents.workflow import check_patch_applies
from perfpilot.benchmarking.comparison import baseline_errors, compare_correctness
from perfpilot.schemas.benchmarking import (
    CorrectnessResult,
    Outcome,
    TestResult,
    VerificationPolicy,
)
from perfpilot.schemas.optimization import WorkflowConfig


def test_patch_edits_builds_exact_unified_diff_and_rejects_ambiguous_or_missing() -> None:
    snap: dict[str, tuple[str | None, bool]] = {
        "src/algorithm.py": (SOURCE, True),
        "src/second.py": ("def foo():\n    x = 1\n    x = 1\n    return x\n", True),
    }
    patch = build_patch_from_edits(
        [
            FileEdit(
                path="src/algorithm.py",
                search=SOURCE.rstrip("\n"),
                replace="def calculate(items):\n    return sum(x for x in items)",
            ),
            FileEdit(
                path="src/second.py",
                search="def foo():\n    x = 1\n    x = 1\n    return x",
                replace="def foo():\n    return 1",
            ),
        ],
        snap,
    )
    assert "diff --git a/src/algorithm.py b/src/algorithm.py" in patch
    assert "diff --git a/src/second.py b/src/second.py" in patch
    index = SimpleNamespace(
        snapshot=SimpleNamespace(
            files=[
                SimpleNamespace(path="src/algorithm.py", content=SOURCE),
                SimpleNamespace(
                    path="src/second.py", content="def foo():\n    x = 1\n    x = 1\n    return x\n"
                ),
            ]
        )
    )
    assert check_patch_applies(patch, index) is None  # type: ignore[arg-type]

    with pytest.raises(PatchEditsError, match="search block not found"):
        build_patch_from_edits(
            [FileEdit(path="src/algorithm.py", search="nonexistent_snippet", replace="x")],
            snap,
        )

    with pytest.raises(PatchEditsError, match="matched 2 times"):
        build_patch_from_edits(
            [FileEdit(path="src/second.py", search="x = 1", replace="x = 2")],
            snap,
        )


async def test_m19_edits_mode_end_to_end_and_free_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    index.snapshot.files[0].content = SOURCE

    bad_wire = CandidateProposalEdits(
        hypothesis_id="H1",
        rationale="missing snippet",
        edits=[FileEdit(path="src/algorithm.py", search="not in source", replace="pass")],
        preservation="p",
        risks="r",
    )
    good_wire = CandidateProposalEdits(
        hypothesis_id="H1",
        rationale="replace loop with sum",
        edits=[
            FileEdit(
                path="src/algorithm.py",
                search=SOURCE.rstrip("\n"),
                replace="def calculate(items):\n    return sum(x for x in items)",
            )
        ],
        preservation="preserves return value",
        risks="low",
    )
    provider = Script([reviewed("H1"), bad_wire, good_wire])
    cfg = WorkflowConfig(
        investigation_policy="m19",
        patch_mode="edits",
        candidates=1,
        patch_apply_repairs=1,
    )
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=cfg)
    assert result.status == "accepted"
    assert len(result.attempts) == 1
    assert any(e["event"] == "candidate_patch_repair" for e in events(result))


def test_custom_config_parses_local_retrieval_mode_and_xpasses(tmp_path: Path) -> None:
    (tmp_path / "workload.py").write_text(
        "def setup():\n    pass\n\ndef workload():\n    return 1\n"
    )
    base_toml = (
        "schema_version = 1\n\n"
        "[task]\n"
        'id = "demo-repo"\n'
        'repository = "acme/demo"\n'
        'revision = "' + "a" * 40 + '"\n'
        'description = "demo"\n\n'
        "[image]\n"
        'reference = "demo:latest"\n'
        'id = "sha256:' + "1" * 64 + '"\n'
        'repository_dir = "/workspace/repo"\n'
        'python = "/usr/local/bin/python"\n\n'
        "[workload]\n"
        'file = "workload.py"\n'
        'callable = "workload"\n'
        'setup = "setup"\n\n'
        "[correctness]\n"
        'selections = [["tests"]]\n'
        'allowed_baseline_xpasses = ["tests/test_r.py::test_xp"]\n\n'
        "[paths]\n"
        'writable = ["src"]\n\n'
        "[retrieval]\n"
        'mode = "local"\n'
    )
    cfg_path = tmp_path / "perfpilot.toml"
    cfg_path.write_text(base_toml)
    target = load_custom(cfg_path, artifact_root=tmp_path / "art")
    assert target.retrieval_mode == "local"
    assert target.spec.policy.allowed_baseline_xpasses == {"tests/test_r.py::test_xp"}


def test_allowed_baseline_xpasses_and_baseline_relative_comparison() -> None:
    xp_test = TestResult(node_id="tests/test_r.py::test_xp", outcome=Outcome.XPASS)
    ok_test = TestResult(node_id="tests/test_r.py::test_ok", outcome=Outcome.PASS)
    base = CorrectnessResult(complete=True, passed=1, xpassed=1, tests=[ok_test, xp_test])

    # Unapproved xpass rejected
    assert any("Baseline xpass" in r for r in baseline_errors(base, VerificationPolicy()))
    # Approved xpass accepted
    pol = VerificationPolicy(allowed_baseline_xpasses={"tests/test_r.py::test_xp"})
    assert baseline_errors(base, pol) == []
    # Unused xpass policy rejected
    unused_pol = VerificationPolicy(allowed_baseline_xpasses={"tests/test_r.py::test_missing"})
    assert any(
        "xpass policy does not match" in r for r in baseline_errors(base, unused_pol)
    )

    # Identical baseline xpass in candidate -> no regression
    cand_same = CorrectnessResult(complete=True, passed=1, xpassed=1, tests=[ok_test, xp_test])
    assert compare_correctness(base, cand_same) is None

    # New xpass in candidate not present in baseline -> inconclusive
    base_clean = CorrectnessResult(
        complete=True,
        passed=1,
        xfailed=1,
        tests=[ok_test, TestResult(node_id="tests/test_r.py::test_xp", outcome=Outcome.XFAIL)],
    )
    cmp_new = compare_correctness(base_clean, cand_same)
    assert cmp_new is not None and cmp_new.verdict.value == "inconclusive"
