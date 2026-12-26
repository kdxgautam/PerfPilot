"""Structured search/replace edit-block transport for reliable host-built diffs.

Instead of asking a model to emit raw unified diffs with fragile ``@@`` line counts, the host
accepts verbatim ``search``/``replace`` edit blocks against the approved source snapshot, checks
each block matches exactly once, and synthesizes the canonical unified diff with
``difflib.unified_diff``. Every existing patch validation, applicability, and M2 verification
rule then runs on the resulting ``CandidateProposal.patch`` unchanged.
"""

from __future__ import annotations

import difflib
from typing import Any

from pydantic import Field

from perfpilot.schemas.execution import Model
from perfpilot.schemas.optimization import CandidateProposal

MAX_EDIT_BLOCKS = 16
MAX_EDIT_CHARS = 32 * 1024


class FileEdit(Model):
    """One exact verbatim search/replace block inside an approved editable file."""

    path: str = Field(min_length=1, max_length=512)
    search: str = Field(
        min_length=1,
        max_length=MAX_EDIT_CHARS,
        description="Exact verbatim existing snippet (unique in the file)",
    )
    replace: str = Field(
        max_length=MAX_EDIT_CHARS,
        description="Replacement snippet preserving indentation",
    )


class CandidateProposalEdits(Model):
    """Wire form of ``CandidateProposal`` using host-assembled search/replace edits."""

    hypothesis_id: str
    rationale: str = Field(min_length=1, max_length=2000)
    edits: list[FileEdit] = Field(
        min_length=1,
        max_length=MAX_EDIT_BLOCKS,
        description="Ordered search/replace blocks applied sequentially per file",
    )
    preservation: str = Field(min_length=1, max_length=2000)
    risks: str = Field(max_length=2000)


class PatchEditsError(ValueError):
    """A search/replace edit block failed exact matching; never guessed or repaired."""


def build_patch_from_edits(
    edits: list[FileEdit],
    snapshot_files: dict[str, tuple[str | None, bool]],
) -> str:
    """Apply exact edit blocks in memory and return a canonical unified diff."""
    if not edits:
        raise PatchEditsError("edits is empty")
    originals: dict[str, str] = {}
    working: dict[str, str] = {}
    order: list[str] = []

    for idx, edit in enumerate(edits):
        if edit.path not in snapshot_files:
            raise PatchEditsError(
                f"edits[{idx}]: path {edit.path!r} is outside the approved snapshot"
            )
        content, editable = snapshot_files[edit.path]
        if not editable:
            raise PatchEditsError(f"edits[{idx}]: path {edit.path!r} is not editable")
        if not isinstance(content, str):
            raise PatchEditsError(
                f"edits[{idx}]: snapshot content unavailable for {edit.path!r}"
            )
        if edit.path not in working:
            originals[edit.path] = content
            working[edit.path] = content
            order.append(edit.path)
        current = working[edit.path]
        count = current.count(edit.search)
        if count == 0:
            raise PatchEditsError(
                f"edits[{idx}]: search block not found in {edit.path}; "
                "re-read the exact lines with read_source"
            )
        if count > 1:
            raise PatchEditsError(
                f"edits[{idx}]: search block matched {count} times in {edit.path}; "
                "include more surrounding context lines to make it unique"
            )
        working[edit.path] = current.replace(edit.search, edit.replace, 1)

    chunks: list[str] = []
    for path in order:
        orig = originals[path]
        updated = working[path]
        if orig == updated:
            continue
        diff_lines = list(
            difflib.unified_diff(
                orig.splitlines(),
                updated.splitlines(),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                n=3,
                lineterm="",
            )
        )
        if not diff_lines:
            continue
        chunks.append(f"diff --git a/{path} b/{path}\n" + "\n".join(diff_lines))

    if not chunks:
        raise PatchEditsError("edits produced no changes")
    return "\n".join(chunks) + "\n"


def canonical_proposal_from_edits(
    wire: CandidateProposalEdits,
    snapshot_files: dict[str, tuple[str | None, bool]],
) -> CandidateProposal:
    """Convert ``CandidateProposalEdits`` into canonical ``CandidateProposal``."""
    data: dict[str, Any] = wire.model_dump()
    edits = wire.edits
    data.pop("edits")
    data["patch"] = build_patch_from_edits(edits, snapshot_files)
    return CandidateProposal.model_validate(data)
