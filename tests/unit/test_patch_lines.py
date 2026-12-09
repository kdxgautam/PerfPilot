"""M18 line-array patch transport: exact host reconstruction, no repair, every existing patch
rule still applied, and compatibility with every historical patch in the repository."""

import json
import subprocess
from pathlib import Path

import pytest
from test_superlinked_provider import Raw, completion, provider

from perfpilot.agents.patch_lines import (
    CandidateProposalLines,
    PatchLinesInvalid,
    canonical_proposal,
    lines_from_patch,
    patch_from_lines,
)
from perfpilot.evaluation.smoke import SYNTHETIC_PATH, SYNTHETIC_SOURCE, validate_patch
from perfpilot.execution.container_helper import patch_paths
from perfpilot.schemas.execution import EnvironmentConfig
from perfpilot.schemas.optimization import CandidateProposal

ROOT = Path(__file__).resolve().parents[2]
P = SYNTHETIC_PATH
GOOD = [
    f"diff --git a/{P} b/{P}",
    f"--- a/{P}",
    f"+++ b/{P}",
    "@@ -4,7 +4,3 @@",
    " def dedupe_sorted(values):",
    '     """Return the distinct values in ascending order."""',
    "-    result = []",
    "-    for value in sorted(values):",
    "-        if value not in result:",
    "-            result.append(value)",
    "-    return result",
    "+    return sorted(set(values))",
]
CONFIG = EnvironmentConfig(
    image="synthetic", repository_dir="/synthetic", writable_paths=["synthetic"]
).model_dump()


def wire(lines):
    return {
        "hypothesis_id": "H1",
        "rationale": "set",
        "patch_lines": lines,
        "preservation": "same",
        "risks": "",
    }


def test_multiline_patch_is_rebuilt_exactly_and_applies():
    patch = patch_from_lines(GOOD)
    assert patch == "\n".join(GOOD) + "\n" and patch.count("\n") == len(GOOD)
    assert lines_from_patch(patch) == GOOD
    assert validate_patch(patch) == []  # validate_candidate, exact application, git apply
    assert patch_paths(patch, CONFIG) == [P]


def test_patch_application_produces_the_expected_file(tmp_path):
    target = tmp_path / P
    target.parent.mkdir(parents=True)
    target.write_text(SYNTHETIC_SOURCE)
    result = subprocess.run(
        ["git", "apply", "--whitespace=nowarn", "-"],
        cwd=tmp_path,
        input=patch_from_lines(GOOD),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert target.read_text().endswith("    return sorted(set(values))\n")
    assert "value not in result" not in target.read_text()


def test_whitespace_and_blank_lines_are_preserved_byte_for_byte():
    lines = [
        "diff --git a/x.py b/x.py",
        "--- a/x.py",
        "+++ b/x.py",
        "@@ -1,4 +1,4 @@",
        "    indented context",
        " ",  # blank context line as a single space
        "",  # empty element kept as an empty line, not changed to a space
        "-\told\t",
        "+\tnew  ",
        "\\ No newline at end of file",
        "+crlf-line\r",
    ]
    patch = patch_from_lines(lines)
    assert lines_from_patch(patch) == lines
    assert "\n \n\n-\told\t\n+\tnew  \n" in patch and patch.endswith("+crlf-line\r\n")


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([], "empty"),
        ([f"diff --git a/{P} b/{P}\n--- a/{P}"], "contains a newline"),  # never split
        (GOOD[:4] + ["x" * 5000], "too long"),
    ],
)
def test_malformed_line_arrays_are_rejected_not_repaired(lines, message):
    with pytest.raises(PatchLinesInvalid, match=message):
        patch_from_lines(lines)


def test_wire_schema_rejects_non_string_lines_and_extra_fields():
    with pytest.raises(ValueError):
        CandidateProposalLines.model_validate(wire(["ok", 7]))
    with pytest.raises(ValueError):
        CandidateProposalLines.model_validate({**wire(GOOD), "patch": "diff"})


def test_structurally_broken_lines_fail_the_existing_rules():
    missing_prefix = GOOD[:6] + ["    result = []"] + GOOD[7:]  # context without its space
    assert validate_patch(patch_from_lines(missing_prefix))
    with pytest.raises(ValueError, match="Malformed patch hunk"):
        patch_paths(patch_from_lines(GOOD[:-1] + ["*    return sorted(set(values))"]), CONFIG)
    missing_header = [line for line in GOOD if not line.startswith("diff --git")]
    assert "Invalid unified diff headers" in validate_patch(patch_from_lines(missing_header))[0]
    outside = [line.replace(P, "src/perfpilot/cli/app.py") for line in GOOD]
    assert validate_patch(patch_from_lines(outside))
    timing = GOOD[:-1] + ["+    import time; time.perf_counter()", GOOD[-1]]
    assert any("prohibited" in p for p in validate_patch(patch_from_lines(timing)))


def test_canonical_proposal_keeps_the_internal_schema():
    proposal = canonical_proposal(CandidateProposalLines.model_validate(wire(GOOD)))
    assert isinstance(proposal, CandidateProposal) and proposal.patch == patch_from_lines(GOOD)
    assert set(CandidateProposal.model_fields) == {
        "hypothesis_id",
        "rationale",
        "patch",
        "preservation",
        "risks",
    }


async def test_provider_rejects_an_embedded_newline_without_splitting(tmp_path):
    broken = wire(["diff --git a/x b/x\n--- a/x"])
    model, _ = provider(
        tmp_path, [Raw(completion(content=json.dumps(broken)), {"X-SIE-Credits-Debited": "10"})]
    )
    with pytest.raises(PatchLinesInvalid, match="newline"):
        await model.respond("p", CandidateProposal, None, [], 0, 2)
    assert model.billing[0]["settlement"] == "credits_header"  # still accounted
    await model.close()


async def test_other_schemas_are_not_converted(tmp_path):
    from perfpilot.schemas.optimization import InvestigationResult

    result = {
        "bottleneck": "b",
        "observations": [],
        "hypotheses": [],
        "uncertainty": "",
        "termination_reason": "insufficient_evidence",
    }
    model, client = provider(tmp_path, [Raw(completion(content=json.dumps(result)))])
    parsed = await model.respond("p", InvestigationResult, None, [], 0, 2)
    assert isinstance(parsed, InvestigationResult)
    schema = client.calls[0]["response_format"]["json_schema"]["schema"]
    assert schema == json.loads(json.dumps(InvestigationResult.model_json_schema()))
    assert "patch_lines" not in client.calls[0]["messages"][-1]["content"]
    await model.close()


def historical_patches():
    found = {}
    for path in sorted(ROOT.glob("docs/milestones/*-evidence/**/candidate.patch")):
        found[str(path.relative_to(ROOT))] = path.read_text()

    def walk(value, where):
        if isinstance(value, str) and value.startswith("diff --git "):
            found.setdefault(where, value)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item, where)
        elif isinstance(value, list):
            for item in value:
                walk(item, where)

    for path in sorted(ROOT.glob("demo/evidence/runs/*.json")):
        walk(json.loads(path.read_text()), str(path.relative_to(ROOT)))
    return found


def test_every_historical_patch_round_trips_through_the_line_form():
    patches = historical_patches()
    assert len(patches) >= 7
    for where, patch in patches.items():
        assert patch_from_lines(lines_from_patch(patch)) == patch, where
        CandidateProposal(hypothesis_id="h", rationale="r", patch=patch, preservation="p", risks="")
