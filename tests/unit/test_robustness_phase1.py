"""Unit tests for Robustness Phase 1: pre-verification patch check and hypothesis diversity."""

from __future__ import annotations

import re
from types import SimpleNamespace

from test_agent_recovery import run
from test_m19_investigation import M19, PATCHES, Script, events, reviewed, selections, setup
from test_optimization import SOURCE, FakeVerifier

from perfpilot.agents import investigation_policy as policy
from perfpilot.agents.workflow import check_patch_applies
from perfpilot.schemas.optimization import CandidateProposal, Hypothesis


def _mock_index(path: str, content: str | None) -> SimpleNamespace:
    file_entry = SimpleNamespace(path=path, content=content)
    return SimpleNamespace(snapshot=SimpleNamespace(files=[file_entry]))


def _make_proposal(hid: str, patch: str) -> CandidateProposal:
    return CandidateProposal(
        hypothesis_id=hid,
        rationale="test rationale",
        patch=patch,
        preservation="preserves behavior",
        risks="low",
    )


def _h(hid: str, fns: tuple[str, ...]) -> Hypothesis:
    return Hypothesis(
        id=hid,
        observation="o",
        mechanism=f"mech-{hid}",
        risk="",
        function_ids=list(fns),
        chunk_ids=["c"],
    )


def test_check_patch_applies_accepts_clean_diff() -> None:
    index = _mock_index("src/algorithm.py", SOURCE)
    assert check_patch_applies(PATCHES[0], index) is None  # type: ignore[arg-type]


def test_check_patch_applies_reports_actionable_line_mismatch() -> None:
    index = _mock_index("src/algorithm.py", SOURCE)
    bad = (
        "diff --git a/src/algorithm.py b/src/algorithm.py\n"
        "--- a/src/algorithm.py\n"
        "+++ b/src/algorithm.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def calculate(items):\n"
        "-    return sum(wrong_var)\n"
        "+    return sum(items)\n"
    )
    error = check_patch_applies(bad, index)  # type: ignore[arg-type]
    assert error is not None
    assert "src/algorithm.py" in error
    assert "line 2" in error
    assert "@@ -1,2 +1,2 @@" in error
    assert "wrong_var" in error
    assert "sum(items)" in error
    assert "read_source" in error


def test_check_patch_applies_handles_bounds_counts_newline_and_missing_content() -> None:
    index = _mock_index("src/algorithm.py", SOURCE)
    # Missing trailing newline
    no_nl = PATCHES[0].rstrip("\n")
    err_nl = check_patch_applies(no_nl, index)  # type: ignore[arg-type]
    assert err_nl is not None and "trailing newline" in err_nl

    # Out-of-bounds hunk range
    oob = (
        "diff --git a/src/algorithm.py b/src/algorithm.py\n"
        "--- a/src/algorithm.py\n"
        "+++ b/src/algorithm.py\n"
        "@@ -1,10 +1,10 @@\n"
        " def calculate(items):\n"
    )
    err_oob = check_patch_applies(oob, index)  # type: ignore[arg-type]
    assert err_oob is not None and "exceeds snapshot length" in err_oob

    # Hunk line count mismatch
    bad_count = (
        "diff --git a/src/algorithm.py b/src/algorithm.py\n"
        "--- a/src/algorithm.py\n"
        "+++ b/src/algorithm.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def calculate(items):\n"
    )
    err_cnt = check_patch_applies(bad_count, index)  # type: ignore[arg-type]
    assert err_cnt is not None and "line counts do not match" in err_cnt

    # No valid file diff section
    err_empty = check_patch_applies("not a diff\n", index)  # type: ignore[arg-type]
    assert err_empty is not None and "unexpected line before file header" in err_empty

    # Snapshot without in-memory content is skipped (never falsely rejected)
    no_content = _mock_index("src/algorithm.py", None)
    assert check_patch_applies(PATCHES[0], no_content) is None  # type: ignore[arg-type]


async def test_m19_precheck_rejects_misaligned_hunk_before_verifier(tmp_path, monkeypatch) -> None:
    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    index.snapshot.files[0].content = SOURCE
    bad_patch = (
        "diff --git a/src/algorithm.py b/src/algorithm.py\n"
        "--- a/src/algorithm.py\n"
        "+++ b/src/algorithm.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def calculate(items):\n"
        "-    return sum(nonexistent)\n"
        "+    return sum(items)\n"
    )
    calls: list[str] = []

    class _CountingVerifier(FakeVerifier):
        async def verify_candidate(self, spec_arg, patch_arg, refresh_baseline=False):
            calls.append(patch_arg)
            return await super().verify_candidate(spec_arg, patch_arg, refresh_baseline)

    provider = Script(
        [
            reviewed("H1"),
            _make_proposal("H1", bad_patch),
            _make_proposal("H1", PATCHES[0]),
        ]
    )
    result = await run(
        spec, index, provider, profile=profile, engine=_CountingVerifier(), config=M19
    )
    assert result.status == "accepted"
    assert calls == [PATCHES[0], PATCHES[0]]  # initial + final verify only; broken patch skipped
    assert result.attempts[0].verdict == "invalid_patch"
    assert "line 2" in result.attempts[0].reason
    assert "nonexistent" in result.attempts[0].reason
    # The retry prompt includes the exact actionable feedback.
    assert "nonexistent" in provider.prompts[2]
    assert selections(result) == [
        ("H1", "first_supported"),
        ("H1", "retry_after_implementation_problem"),
    ]


def test_select_hypothesis_retires_after_max_implementation_retries() -> None:
    a, b = _h("H1", ("f1",)), _h("H2", ("f2",))
    ka = policy.hypothesis_key(a)
    # 1 implementation failure -> retry once
    assert policy.select_hypothesis([a, b], {ka: ["implementation"]}, (ka, "implementation")) == (
        a,
        "retry_after_implementation_problem",
    )
    # 2 implementation failures -> retire H1 and move to H2
    assert policy.select_hypothesis(
        [a, b], {ka: ["implementation", "implementation"]}, (ka, "implementation")
    ) == (b, "untried_after_implementation")
    # Without alternatives -> no eligible hypothesis
    assert policy.select_hypothesis(
        [a], {ka: ["implementation", "implementation"]}, (ka, "implementation")
    ) == (None, "no_eligible_hypothesis")


async def test_m19_switches_to_second_hypothesis_after_two_bad_patches(
    tmp_path, monkeypatch
) -> None:
    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    index.snapshot.files[0].content = SOURCE

    def two_hypotheses(prompt: str):
        value = reviewed("H1", "H2")
        fns = list(dict.fromkeys(re.findall(r"FN-[0-9a-f]{6}-\d{3}", prompt)))
        h1, h2 = value.hypotheses
        return value.model_copy(
            update={"hypotheses": [h1, h2.model_copy(update={"function_ids": [fns[0], fns[-1]]})]}
        )

    bad_1 = (
        "diff --git a/src/algorithm.py b/src/algorithm.py\n"
        "--- a/src/algorithm.py\n"
        "+++ b/src/algorithm.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def calculate(items):\n"
        "-    return sum(wrong_one)\n"
        "+    return sum(items)\n"
    )
    bad_2 = (
        "diff --git a/src/algorithm.py b/src/algorithm.py\n"
        "--- a/src/algorithm.py\n"
        "+++ b/src/algorithm.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def calculate(items):\n"
        "-    return sum(wrong_two)\n"
        "+    return sum(items)\n"
    )
    provider = Script(
        [
            two_hypotheses,
            _make_proposal("H1", bad_1),
            _make_proposal("H1", bad_2),
            _make_proposal("H2", PATCHES[0]),
        ]
    )
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=M19)
    assert result.status == "accepted"
    assert selections(result) == [
        ("H1", "first_supported"),
        ("H1", "retry_after_implementation_problem"),
        ("H2", "untried_after_implementation"),
    ]


async def test_m19_reinvestigates_when_single_hypothesis_exhausts_impl_retries(
    tmp_path, monkeypatch
) -> None:
    spec, index, profile, _ = setup(tmp_path, monkeypatch)
    index.snapshot.files[0].content = SOURCE
    bad_1 = (
        "diff --git a/src/algorithm.py b/src/algorithm.py\n"
        "--- a/src/algorithm.py\n"
        "+++ b/src/algorithm.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def calculate(items):\n"
        "-    return sum(wrong_one)\n"
        "+    return sum(items)\n"
    )
    bad_2 = (
        "diff --git a/src/algorithm.py b/src/algorithm.py\n"
        "--- a/src/algorithm.py\n"
        "+++ b/src/algorithm.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def calculate(items):\n"
        "-    return sum(wrong_two)\n"
        "+    return sum(items)\n"
    )

    def fresh_h2(prompt: str):
        value = reviewed("H2")
        h2 = value.hypotheses[0].model_copy(update={"mechanism": "fresh distinct mechanism"})
        r2 = value.reviews[0].model_copy(update={"hypothesis_id": "H2"})
        return value.model_copy(update={"hypotheses": [h2], "reviews": [r2]})

    provider = Script(
        [
            reviewed("H1"),
            _make_proposal("H1", bad_1),
            _make_proposal("H1", bad_2),
            fresh_h2,
            _make_proposal("H2", PATCHES[0]),
        ]
    )
    result = await run(spec, index, provider, profile=profile, engine=FakeVerifier(), config=M19)
    assert result.status == "accepted"
    stages = [e.get("stage") for e in events(result) if e["event"] == "stage_started"]
    assert stages.count("investigate") == 2
    assert selections(result) == [
        ("H1", "first_supported"),
        ("H1", "retry_after_implementation_problem"),
        ("H2", "untried_after_implementation"),
    ]
