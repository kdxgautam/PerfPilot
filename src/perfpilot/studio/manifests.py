"""Review and approval of pending live authorizations.

Approval changes exactly one field (``authorization_status``) of a manifest the operator has
reviewed. It is bound to that manifest's SHA-256, rechecked under a lock immediately before the
write, and refused for anything stale, consumed or already approved. Every identity, ledger and
single-use check stays in the CLI, which repeats them before it consumes the authorization.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from perfpilot.evaluation.authorization import (
    LiveAuthorization,
    retrieval_reservation,
)

ID = re.compile(r"^[0-9a-f]{32}$")
MAX_BYTES = 256 * 1024


class ManifestError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def authorization_dir(artifacts: Path) -> Path:
    return artifacts / "authorizations"


def manifest_path(artifacts: Path, authorization_id: str) -> Path:
    if not ID.fullmatch(authorization_id):
        raise ManifestError("Invalid authorization id")
    folder = authorization_dir(artifacts)
    path = folder / f"{authorization_id}.json"
    if path.is_symlink() or not path.is_file():
        raise ManifestError("Authorization not found", 404)
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(folder.resolve(strict=True)):
        raise ManifestError("Authorization not found", 404)
    if resolved.stat().st_size > MAX_BYTES:
        raise ManifestError("Authorization file is too large")
    return resolved


Schema = type[LiveAuthorization]


def _read(
    artifacts: Path, authorization_id: str, schema: Schema = LiveAuthorization
) -> tuple[Path, bytes, Any]:
    """Parse with exactly the schema the selected repository uses; a registered-task manifest
    is never accepted for a custom repository and vice versa."""
    path = manifest_path(artifacts, authorization_id)
    raw = path.read_bytes()
    try:
        auth = schema.model_validate_json(raw)
    except ValueError as error:
        raise ManifestError(f"Authorization is not valid: {str(error)[:200]}") from None
    if auth.authorization_id != authorization_id:
        raise ManifestError("Authorization id does not match its file")
    return path, raw, auth


def describe(
    artifacts: Path, authorization_id: str, schema: Schema = LiveAuthorization
) -> dict[str, Any]:
    """The reviewable projection of a manifest: identities, limits and the maximum new spend."""
    path, raw, auth = _read(artifacts, authorization_id, schema)
    _, retrieval_usd = retrieval_reservation(auth.max_searches)
    contract = auth.model_contract
    basis = auth.basis or {}
    return {
        "schema_version": 1,
        "authorization_id": auth.authorization_id,
        "status": auth.authorization_status,
        "consumed": auth.consumption_path(artifacts).exists(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "confirmation_phrase": f"approve {auth.authorization_id[:8]}",
        "prepared_at": auth.prepared_at,
        "task": auth.task,
        "repository": auth.repository,
        "revision": auth.revision,
        "provider": auth.provider,
        "model": auth.model,
        "reasoning": auth.reasoning,
        "investigation_policy": auth.investigation_policy,
        "fresh_baseline": auth.fresh_baseline,
        "model_contract": None
        if contract is None
        else {
            "provider": contract.provider,
            "model": contract.model,
            "reasoning": contract.reasoning_label,
            "price_basis": contract.price_basis,
            "input_usd_per_million": contract.input_usd_per_million,
            "output_usd_per_million": contract.output_usd_per_million,
            "min_context_tokens": contract.min_context_tokens,
            "max_output_tokens": contract.max_output_tokens,
            "catalog_digest": contract.catalog_digest,
        },
        "retrieval": {
            "index_id": auth.index_id,
            "chunks": auth.chunks,
            "embedding_model": auth.embedding_model,
            "reranking_model": auth.reranking_model,
            "expected_new_embeddings": auth.expected_new_embeddings,
        },
        "limits": {
            "approved_live_runs": auth.approved_live_runs,
            "max_model_requests": auth.max_model_requests,
            "max_searches": auth.max_searches,
            "llm_run_usd": auth.llm_run_usd,
            "llm_cumulative_usd": auth.llm_cumulative_usd,
            "sie_cumulative_usd": auth.sie_cumulative_usd,
            "sie_token_limit": auth.sie_token_limit,
            "sie_request_limit": auth.sie_request_limit,
            "superlinked_combined_usd": auth.superlinked_combined_usd,
            "max_retrieval_reservation_usd": retrieval_usd,
            "maximum_new_spend_usd": auth.llm_run_usd + retrieval_usd,
        },
        "exposure_at_preflight": {
            "llm_usd": basis.get("llm_exposure_usd"),
            "sie_usd": (basis.get("sie_budget") or {}).get("settled_plus_reserved_usd"),
        },
        "identity": {
            "kind": auth.kind,
            "workload_sha256": auth.workload_sha256,
            "original_image_id": auth.original_image_id,
            "prepared_images": dict(auth.prepared_images),
            "snapshot_id": auth.snapshot_id,
            "config_sha256": getattr(auth, "config_sha256", None),
            "spec_sha256": getattr(auth, "spec_sha256", None),
            "image_reference": getattr(auth, "image_reference", None),
        },
        "file": path.name,
    }


def _audit(artifacts: Path, record: dict[str, Any], audit_dir: Path | None = None) -> None:
    studio = audit_dir or artifacts.parent / "studio"
    studio.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(studio / "approvals.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as stream:
        stream.write(json.dumps(record) + "\n")


def approve(
    artifacts: Path,
    authorization_id: str,
    sha256: str,
    confirm: str,
    schema: Schema = LiveAuthorization,
    audit_dir: Path | None = None,
) -> dict[str, Any]:
    """Approve the exact reviewed manifest, changing only its authorization status."""
    if confirm != f"approve {authorization_id[:8]}":
        raise ManifestError("Typed confirmation does not match")
    folder = authorization_dir(artifacts)
    folder.mkdir(parents=True, exist_ok=True)
    lock = os.open(folder / ".studio-approve.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Recheck everything immediately before mutating, under the lock.
        path, raw, auth = _read(artifacts, authorization_id, schema)
        if hashlib.sha256(raw).hexdigest() != sha256:
            raise ManifestError("The manifest changed after you reviewed it; review it again", 409)
        if auth.consumption_path(artifacts).exists():
            raise ManifestError("This authorization was already used", 409)
        if auth.authorization_status != "pending_operator_approval":
            raise ManifestError("This authorization is already approved", 409)
        before = json.loads(raw)
        after = {**before, "authorization_status": "approved"}
        if {k for k in after if after[k] != before.get(k)} != {"authorization_status"}:
            raise ManifestError("Refusing to change anything but the approval status", 409)
        schema.model_validate(after)
        text = json.dumps(after, indent=2) + "\n"
        temporary = folder / f".{authorization_id}.{secrets.token_hex(4)}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        digest = hashlib.sha256(text.encode()).hexdigest()
        _audit(
            artifacts,
            {
                "at": datetime.now(UTC).isoformat(),
                "authorization_id": authorization_id,
                "sha256_before": sha256,
                "sha256_after": digest,
                "changed": ["authorization_status"],
                "task": auth.task,
            },
            audit_dir,
        )
        return {"authorization_id": authorization_id, "status": "approved", "sha256": digest}
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)


def require_approved(
    artifacts: Path, authorization_id: str, schema: Schema = LiveAuthorization
) -> tuple[Path, Any]:
    path, _, auth = _read(artifacts, authorization_id, schema)
    if auth.authorization_status != "approved":
        raise ManifestError("This authorization is not approved", 409)
    if auth.consumption_path(artifacts).exists():
        raise ManifestError("This authorization was already used", 409)
    return path, auth
