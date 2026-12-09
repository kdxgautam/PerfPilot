"""Line-array patch transport for providers whose strict JSON output loses newlines.

Superlinked models receive a wire schema where the patch is an ordered array of diff lines
(``patch_lines``) instead of one multi-line string. The host rebuilds the canonical unified
diff deterministically, ``"\\n".join(lines) + "\\n"``, and returns the canonical
``CandidateProposal``. Each element is kept byte for byte: leading spaces, empty strings, diff
headers and hunk headers are not changed, and nothing is guessed or repaired. A line that
contains a newline is rejected, never split. Every existing patch validation and safety rule
then runs on the rebuilt patch unchanged.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from perfpilot.schemas.execution import Model
from perfpilot.schemas.optimization import CandidateProposal

MAX_PATCH_LINES = 8192
MAX_PATCH_LINE_CHARS = 4096
LINES_INSTRUCTION = (
    " Return the patch in patch_lines: the unified diff as an ordered array with exactly one "
    "element per diff line, without newline characters. Keep every line exactly, including "
    "its leading ' ', '+' or '-' and the 'diff --git', '---', '+++' and '@@' header lines; a "
    "blank context line is a single space."
)


class CandidateProposalLines(Model):
    """Wire form of ``CandidateProposal`` with the patch as an ordered array of lines."""

    hypothesis_id: str
    rationale: str = Field(min_length=1, max_length=2000)
    patch_lines: list[str] = Field(
        min_length=1,
        max_length=MAX_PATCH_LINES,
        description="Unified diff, one element per line, without newline characters",
    )
    preservation: str = Field(min_length=1, max_length=2000)
    risks: str = Field(max_length=2000)


class PatchLinesInvalid(ValueError):
    """The patch line array is malformed; it is rejected, never repaired."""


def patch_from_lines(lines: list[str]) -> str:
    """The canonical unified diff for an ordered line array; raises on malformed lines."""
    if not lines:
        raise PatchLinesInvalid("patch_lines is empty")
    for number, line in enumerate(lines):
        if not isinstance(line, str):
            raise PatchLinesInvalid(f"patch_lines[{number}] is not a string")
        if "\n" in line:
            raise PatchLinesInvalid(f"patch_lines[{number}] contains a newline")
        if len(line) > MAX_PATCH_LINE_CHARS:
            raise PatchLinesInvalid(f"patch_lines[{number}] is too long")
    return "\n".join(lines) + "\n"


def lines_from_patch(patch: str) -> list[str]:
    """Inverse of ``patch_from_lines`` for a canonical patch (one ending in a newline)."""
    if not patch.endswith("\n"):
        raise PatchLinesInvalid("A canonical patch ends with a newline")
    return patch.split("\n")[:-1]


def canonical_proposal(wire: CandidateProposalLines) -> CandidateProposal:
    data: dict[str, Any] = wire.model_dump()
    data["patch"] = patch_from_lines(data.pop("patch_lines"))
    return CandidateProposal.model_validate(data)
