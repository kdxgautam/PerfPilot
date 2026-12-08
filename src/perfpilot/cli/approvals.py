"""Operator approval for new image preparation. The CLI never pulls images.

The approved local fixture may be prepared from its existing local base image. Any SymPy
task whose prepared image is absent requires an approval file matching the exact identity.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from perfpilot.cli.codes import Refused
from perfpilot.cli.tasks import Task, task_artifacts

KIND = "perfpilot_image_preparation_approval"


def preparation_request(
    task: Task, purpose: str, status: dict[str, Any], root: Path
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "kind": KIND,
        "status": "pending_operator_approval",
        "task": task.id,
        "purpose": purpose,
        "original_image_id": status["original_image_id"],
        "prepared_key": status["prepared_key"],
        "artifact_root": str(task_artifacts(task, root)),
    }


def read_approval(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
        raise Refused(f"Approval file {path} must be a regular file of at most 64 KiB")
    try:
        value = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise Refused(f"Approval file {path} is not valid JSON") from error
    if not isinstance(value, dict):
        raise Refused("Approval file must contain a JSON object")
    return value


def authorize_preparation(
    task: Task,
    purpose: str,
    status: dict[str, Any],
    approval: Path | None,
    root: Path,
) -> str:
    """Return the preparation basis, or raise Refused before any image is built."""
    if not status.get("original_present"):
        raise Refused(f"Base image {task.image} is not present locally; the CLI never pulls images")
    if status.get("prepared_present"):
        return "prepared_image_present"
    if task.kind == "local_fixture":
        return "local_fixture_preparation"
    request = preparation_request(task, purpose, status, root)
    if approval is None:
        raise Refused(
            f"{task.id} {purpose} would prepare a new image; operator approval is required. "
            'Review the request, set status to "approved" and pass it with --approval.',
            request,
        )
    granted = read_approval(approval)
    expected = {**request, "status": "approved"}
    mismatched = sorted(k for k, v in expected.items() if granted.get(k) != v)
    if mismatched:
        raise Refused(
            "Approval does not match the current preparation identity: " + ", ".join(mismatched),
            request,
        )
    return "operator_approved_preparation"
