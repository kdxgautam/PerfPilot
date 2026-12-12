"""Single-use parent authorization for one-click optimization (M23).

A parent plan binds the reviewed inputs (revision, file digests, build plan, scopes, model,
policy, ceilings and deadline). After one typed approval the orchestrator may approve the
existing child manifests (index and live) itself, but only when every identity field equals the
value derived from the approved inputs and the child's maximum spend fits an atomic reservation
in the parent budget ledger.

Two failure classes are kept apart:

* ``IdentityMismatch`` fails closed. The child manifest is invalidated (its consumption file is
  created), so no later manual approval can use it, and the parent stops.
* ``BudgetExceeded`` is an authorization limit: the parent stops and the operator can create a
  new parent with different ceilings. Nothing is approved.

The ledger reserves each child's *maximum* spend (enforced independently by the CLI through the
manifest's own limits) inside one SQLite ``BEGIN IMMEDIATE`` transaction, so concurrent parents
cannot overcommit. External CLI operations never draw on a parent's reservation; they are bound
by their own manifests and the shared cumulative ledgers, which this module does not replace.
A reservation is released only when the child is proven unconsumed (its consumption file was
created here). Consumed children keep their full reservation until reconciled.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from perfpilot.evaluation.authorization import consume_once
from perfpilot.studio import manifests

PARENT_ID = re.compile(r"^[0-9a-f]{32}$")
KIND = "perfpilot_parent_authorization"
HARD_CAPS = {"indexing_usd": 5.0, "inference_usd": 10.0, "combined_usd": 12.0}
DEFAULTS = {"indexing_usd": 0.50, "inference_usd": 2.00, "combined_usd": 2.50,
            "deadline_minutes": 120}  # fmt: skip
TERMINAL = {"succeeded", "failed", "cancelled", "expired", "interrupted"}


class ParentError(Exception):
    """Base class; ``kind`` is shown to the operator with the recovery action."""

    kind = "parent_error"
    recovery = "Review the blocker, then create a new parent plan."

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


class IdentityMismatch(ParentError):
    kind = "identity_mismatch"
    recovery = (
        "Identity or provenance does not match the approved plan; nothing was approved. Check "
        "what changed (files, revision, image), then create a new parent plan."
    )


class BudgetExceeded(ParentError):
    kind = "budget_exceeded"
    recovery = (
        "The operation does not fit the approved ceilings; nothing was approved. Create a new "
        "parent plan with higher ceilings if you accept the cost."
    )


class Expired(ParentError):
    kind = "deadline_expired"
    recovery = "The parent deadline passed. Create a new parent plan; valid artifacts are reused."


# Storage


def studio_dir(artifacts: Path) -> Path:
    return artifacts.parent / "studio"


def parent_dir(artifacts: Path, parent_id: str) -> Path:
    if not PARENT_ID.fullmatch(parent_id or ""):
        raise ParentError("Invalid parent id", 404)
    return studio_dir(artifacts) / "parents" / parent_id


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def plan_digest(plan: dict[str, Any]) -> str:
    return hashlib.sha256(
        canonical({k: v for k, v in plan.items() if k != "plan_sha256"})
    ).hexdigest()


def write_plan(artifacts: Path, plan: dict[str, Any]) -> dict[str, Any]:
    plan = {**plan, "plan_sha256": plan_digest(plan)}
    folder = parent_dir(artifacts, plan["parent_id"])
    folder.mkdir(parents=True, exist_ok=False, mode=0o700)
    with (folder / "plan.json").open("x") as stream:
        json.dump(plan, stream, indent=2)
    return plan


def read_plan(artifacts: Path, parent_id: str) -> dict[str, Any]:
    path = parent_dir(artifacts, parent_id) / "plan.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 256 * 1024:
        raise ParentError("Parent plan not found", 404)
    plan: dict[str, Any] = json.loads(path.read_bytes())
    if plan.get("kind") != KIND or plan.get("parent_id") != parent_id:
        raise IdentityMismatch("Parent plan file does not match its identifier")
    if plan_digest(plan) != plan.get("plan_sha256"):
        raise IdentityMismatch("Parent plan was modified after it was written")
    return plan


def confirmation(parent_id: str) -> str:
    return f"optimize {parent_id[:8]}"


def approve(artifacts: Path, parent_id: str, plan_sha256: str, confirm: str) -> dict[str, Any]:
    """Consume the parent exactly once. Replays and duplicate starts fail."""
    plan = read_plan(artifacts, parent_id)
    if confirm != confirmation(parent_id):
        raise ParentError("Typed confirmation does not match", 422)
    if plan_sha256 != plan["plan_sha256"]:
        raise IdentityMismatch("The plan changed after you reviewed it; review it again")
    if datetime.fromisoformat(plan["deadline_at"]) <= datetime.now(UTC):
        raise Expired("This parent plan has already expired")
    record = {"parent_id": parent_id, "plan_sha256": plan_sha256,
              "approved_at": datetime.now(UTC).isoformat()}  # fmt: skip
    try:
        consume_once(parent_dir(artifacts, parent_id) / "approved.json", record)
    except FileExistsError:
        raise ParentError("This parent plan was already approved and used", 409) from None
    Ledger(artifacts).open_parent(plan)
    return record


def require_approved(artifacts: Path, parent_id: str) -> dict[str, Any]:
    plan = read_plan(artifacts, parent_id)
    path = parent_dir(artifacts, parent_id) / "approved.json"
    if path.is_symlink() or not path.is_file():
        raise ParentError("Parent plan is not approved", 409)
    record = json.loads(path.read_text())
    if record.get("plan_sha256") != plan["plan_sha256"]:
        raise IdentityMismatch("Approval record does not match the plan")
    return plan


# Budget ledger


class Ledger:
    def __init__(self, artifacts: Path) -> None:
        self.path = studio_dir(artifacts) / "parent-budget.sqlite"
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS parents (id TEXT PRIMARY KEY, indexing REAL, "
                "inference REAL, combined REAL, deadline TEXT, state TEXT, updated TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS children (child TEXT PRIMARY KEY, parent TEXT, "
                "manifest TEXT, created TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS reservations (id TEXT PRIMARY KEY, parent TEXT, "
                "child TEXT, manifest TEXT, kind TEXT, amount REAL, state TEXT, created TEXT, "
                "note TEXT)"
            )
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def open_parent(self, plan: dict[str, Any]) -> None:
        budget = plan["budget"]
        with self.tx() as db:
            db.execute(
                "INSERT INTO parents VALUES (?,?,?,?,?,?,?)",
                (plan["parent_id"], budget["indexing_usd"], budget["inference_usd"],
                 budget["combined_usd"], plan["deadline_at"], "approved",
                 datetime.now(UTC).isoformat()),
            )  # fmt: skip

    def set_state(self, parent_id: str, state: str) -> None:
        with self.tx() as db:
            db.execute("UPDATE parents SET state=?, updated=? WHERE id=?",
                       (state, datetime.now(UTC).isoformat(), parent_id))  # fmt: skip

    def state(self, parent_id: str) -> str | None:
        with self.tx() as db:
            row = db.execute("SELECT state FROM parents WHERE id=?", (parent_id,)).fetchone()
        return row[0] if row else None

    def summary(self, parent_id: str) -> dict[str, Any]:
        with self.tx() as db:
            row = db.execute(
                "SELECT indexing, inference, combined, state FROM parents WHERE id=?", (parent_id,)
            ).fetchone()
            rows = db.execute(
                "SELECT child, kind, amount, state, note FROM reservations WHERE parent=? "
                "ORDER BY created",
                (parent_id,),
            ).fetchall()
        if row is None:
            raise ParentError("Parent is not in the ledger", 404)
        held = [r for r in rows if r[3] != "released"]
        used = {
            k: round(sum(r[2] for r in held if r[1] == k), 6) for k in ("indexing", "inference")
        }
        total = round(sum(used.values()), 6)
        return {
            "ceilings": {"indexing_usd": row[0], "inference_usd": row[1], "combined_usd": row[2]},
            "reserved": {
                "indexing_usd": used["indexing"],
                "inference_usd": used["inference"],
                "combined_usd": total,
            },  # fmt: skip
            "remaining": {
                "indexing_usd": round(min(row[0] - used["indexing"], row[2] - total), 6),
                "inference_usd": round(min(row[1] - used["inference"], row[2] - total), 6),
                "combined_usd": round(row[2] - total, 6),
            },
            "state": row[3],
            "reservations": [
                {"child": r[0], "kind": r[1], "amount": r[2], "state": r[3], "note": r[4]}
                for r in rows
            ],  # fmt: skip
        }

    def reserve(self, parent_id: str, child: str, manifest: str, kind: str, amount: float) -> None:
        if kind not in ("indexing", "inference") or not amount > 0:
            raise BudgetExceeded("Invalid reservation")
        with self.tx() as db:
            row = db.execute(
                "SELECT indexing, inference, combined, state FROM parents WHERE id=?", (parent_id,)
            ).fetchone()
            if row is None or row[3] not in ("approved", "running"):
                raise ParentError("Parent is not active", 409)
            if db.execute("SELECT 1 FROM reservations WHERE child=?", (child,)).fetchone():
                raise ParentError("This child authorization was already reserved", 409)
            used = dict(db.execute(
                "SELECT kind, COALESCE(SUM(amount),0) FROM reservations WHERE parent=? AND "
                "state!='released' GROUP BY kind", (parent_id,)).fetchall())  # fmt: skip
            ceiling = row[0] if kind == "indexing" else row[1]
            if used.get(kind, 0) + amount > ceiling + 1e-9:
                raise BudgetExceeded(
                    f"{kind} needs up to ${amount:.6f}; ${ceiling - used.get(kind, 0):.6f} of "
                    f"${ceiling:.2f} remains"
                )
            if sum(used.values()) + amount > row[2] + 1e-9:
                raise BudgetExceeded(
                    f"{kind} needs up to ${amount:.6f}; ${row[2] - sum(used.values()):.6f} of the "
                    f"${row[2]:.2f} combined ceiling remains"
                )
            db.execute(
                "INSERT INTO reservations VALUES (?,?,?,?,?,?,?,?,?)",
                (secrets.token_hex(16), parent_id, child, manifest, kind, amount, "reserved",
                 datetime.now(UTC).isoformat(), ""),
            )  # fmt: skip

    def register_child(self, parent_id: str, child: str, manifest: str) -> None:
        """Record a child manifest as soon as the parent's preflight creates it."""
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO children VALUES (?,?,?,?)",
                       (child, parent_id, manifest, datetime.now(UTC).isoformat()))  # fmt: skip

    def owner(self, child: str) -> str | None:
        with self.tx() as db:
            row = db.execute("SELECT parent FROM children WHERE child=?", (child,)).fetchone()
        return row[0] if row else None

    def children(self, parent_id: str) -> list[tuple[str, str]]:
        with self.tx() as db:
            return db.execute(
                "SELECT child, manifest FROM children WHERE parent=?", (parent_id,)
            ).fetchall()

    def mark(self, child: str, state: str, note: str = "") -> None:
        with self.tx() as db:
            db.execute(
                "UPDATE reservations SET state=?, note=? WHERE child=?", (state, note, child)
            )

    def open_reservations(self, parent_id: str) -> list[tuple[str, str]]:
        with self.tx() as db:
            return db.execute(
                "SELECT child, manifest FROM reservations WHERE parent=? AND state='reserved'",
                (parent_id,),
            ).fetchall()

    def active_parents(self) -> list[str]:
        with self.tx() as db:
            return [
                r[0]
                for r in db.execute(
                    "SELECT id FROM parents WHERE state IN ('approved','running')"
                ).fetchall()
            ]


# Child authorization


@dataclass(frozen=True)
class Child:
    root: Path  # the CLI authorization root for this task
    authorization_id: str
    schema: Any
    kind: str  # "indexing" or "inference"


def _consumption(child: Child) -> Path:
    return child.root / "authorizations" / f"{child.authorization_id}.consumed.json"


def invalidate(child: Child, parent_id: str, reason: str) -> bool:
    """Make the child unusable. True when this call proved it was never consumed."""
    try:
        consume_once(_consumption(child), {
            "authorization_id": child.authorization_id,
            "status": "invalidated_by_parent",
            "parent_id": parent_id,
            "reason": reason,
            "invalidated_at": datetime.now(UTC).isoformat(),
        })  # fmt: skip
    except FileExistsError:
        return False
    return True


def authorize_child(
    artifacts: Path,
    plan: dict[str, Any],
    child: Child,
    expected: dict[str, Any],
    amount: Callable[[Any], float],
) -> dict[str, Any]:
    """Approve one existing pending child manifest under the parent, or raise.

    ``expected`` maps manifest fields to the values derived from the approved inputs. Any
    difference invalidates the child and raises ``IdentityMismatch``. The child's maximum spend
    is reserved atomically before its status changes; nothing else in the manifest changes.
    """
    parent_id = plan["parent_id"]
    if datetime.fromisoformat(plan["deadline_at"]) <= datetime.now(UTC):
        raise Expired("The parent deadline passed before this child could be authorized")
    folder = child.root / "authorizations"
    lock = os.open(folder / ".studio-approve.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path, raw, auth = manifests._read(child.root, child.authorization_id, child.schema)
        if _consumption(child).exists():
            raise IdentityMismatch("Child authorization was already consumed or invalidated")
        if auth.authorization_status != "pending_operator_approval":
            invalidate(child, parent_id, "not_pending")
            raise IdentityMismatch("Child authorization was not pending; it is invalidated")
        data = json.loads(raw)
        # Compare what the CLI will read: the schema-validated manifest, defaults included.
        validated = auth.model_dump(mode="json")
        wrong = sorted(k for k, v in expected.items() if validated.get(k, data.get(k)) != v)
        if wrong:
            invalidate(child, parent_id, "identity_mismatch: " + ", ".join(wrong))
            raise IdentityMismatch(
                f"{child.kind} child differs from the approved plan in: {', '.join(wrong)}. It "
                "was invalidated and cannot be approved manually."
            )
        maximum = round(float(amount(auth)), 6)
        Ledger(artifacts).reserve(
            parent_id, child.authorization_id, str(path.relative_to(artifacts)), child.kind, maximum
        )
        try:
            after = {**data, "authorization_status": "approved"}
            child.schema.model_validate(after)
            text = json.dumps(after, indent=2) + "\n"
            temporary = folder / f".{child.authorization_id}.{secrets.token_hex(4)}.tmp"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            if invalidate(child, parent_id, "approval_write_failed"):
                Ledger(artifacts).mark(child.authorization_id, "released", "approval failed")
            raise
        manifests._audit(artifacts, {
            "at": datetime.now(UTC).isoformat(),
            "authorization_id": child.authorization_id,
            "sha256_before": hashlib.sha256(raw).hexdigest(),
            "sha256_after": hashlib.sha256(text.encode()).hexdigest(),
            "changed": ["authorization_status"],
            "approved_by_parent": parent_id,
            "parent_plan_sha256": plan["plan_sha256"],
            "reserved_usd": maximum,
        }, studio_dir(artifacts))  # fmt: skip
        return {"manifest": path, "reserved_usd": maximum}
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)


def settle(artifacts: Path, child: Child) -> str:
    """After a child process ends: a consumed child keeps its reservation; an unconsumed one is
    invalidated and released."""
    ledger = Ledger(artifacts)
    record = _consumption(child)
    if record.exists():
        try:
            status = json.loads(record.read_text()).get("status", "consumed")
        except (OSError, ValueError):
            status = "consumed"
        if status == "invalidated_by_parent":
            ledger.mark(child.authorization_id, "released", "invalidated before use")
            return "released"
        ledger.mark(child.authorization_id, "consumed", "held at maximum until reconciled")
        return "consumed"
    if invalidate(child, "settle", "child process ended before consumption"):
        ledger.mark(child.authorization_id, "released", "never consumed")
        return "released"
    ledger.mark(child.authorization_id, "consumed", "held at maximum until reconciled")
    return "consumed"


def finish(artifacts: Path, parent_id: str, state: str) -> None:
    """End the parent: invalidate every unused child, keep consumed reservations, set state."""
    ledger = Ledger(artifacts)
    for child_id, manifest in ledger.open_reservations(parent_id):
        root = (artifacts / manifest).resolve().parent.parent
        settle(artifacts, Child(root, child_id, None, "any"))
    for child_id, manifest in ledger.children(parent_id):  # created but never authorized
        root = (artifacts / manifest).resolve().parent.parent
        invalidate(Child(root, child_id, None, "any"), parent_id, f"parent {state}")
    ledger.set_state(parent_id, state)
    for approval in (parent_dir(artifacts, parent_id) / "derived-approvals").glob("*.json"):
        approval.unlink(missing_ok=True)  # preparation approvals end with the parent


@contextmanager
def run_lock(artifacts: Path, parent_id: str) -> Iterator[None]:
    """Held by the orchestrator for the whole run; recovery treats a free lock as a dead run."""
    fd = os.open(parent_dir(artifacts, parent_id) / "run.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ParentError("This parent is already running", 409) from None
        yield
    finally:
        os.close(fd)


def recover(artifacts: Path) -> list[str]:
    """Close parents whose orchestrator died (for example between approving a child and the
    child's consumption): unused children are invalidated, consumed ones stay reserved."""
    closed = []
    ledger = Ledger(artifacts)
    for parent_id in ledger.active_parents():
        folder = parent_dir(artifacts, parent_id)
        lock = folder / "run.lock"
        if not (folder / "approved.json").exists():
            continue
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue  # still running
            started = (folder / "state.jsonl").exists()
            deadline = datetime.fromisoformat(read_plan(artifacts, parent_id)["deadline_at"])
            if not started and deadline > datetime.now(UTC):
                continue  # approved; the orchestrator has not started yet
            finish(artifacts, parent_id, "interrupted")
            closed.append(parent_id)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
    return closed


def deadline_after(minutes: int) -> str:
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()
