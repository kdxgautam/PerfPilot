"""Combined Superlinked spending ceiling across the SIE store and the LLM ledger.

Superlinked bills one account for SIE retrieval (recorded in the retrieval store) and for
generation (recorded in the LLM ledger with ``provider='superlinked'``). Each physical
reservation in either ledger is admitted only while holding one exclusive file lock shared by
every writer, so the combined exposure check and the reservation insert are atomic across both
databases, including concurrent requests in other threads or processes. The caller must insert
its reservation without awaiting inside ``admit``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

LOCK_NAME = ".superlinked-combined.lock"


class CombinedCeilingRefused(ValueError):
    """The combined Superlinked ceiling refused a reservation before any request was sent."""


def _exposure(path: Path, query: str, *args: str) -> float:
    if not path.is_file():
        return 0.0
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        return float(db.execute(query, args).fetchone()[0] or 0.0)
    except sqlite3.OperationalError as error:
        if "no such" in str(error):
            return 0.0  # a ledger that has not been created yet
        raise
    finally:
        db.close()


@dataclass(frozen=True)
class CombinedCeiling:
    sie_store: Path  # the retrieval store's index.sqlite
    llm_ledger: Path
    ceiling_usd: float

    def __post_init__(self) -> None:
        from perfpilot.evaluation.authorization import cumulative_budget_ceiling

        cap = cumulative_budget_ceiling()
        if not 0 < self.ceiling_usd <= cap:
            raise ValueError(f"Combined Superlinked ceiling must be above $0 and at most ${cap:g}")

    @property
    def lock_path(self) -> Path:
        return self.llm_ledger.parent / LOCK_NAME

    def exposure(self) -> dict[str, float]:
        """Settled plus unresolved Superlinked spend in each ledger."""
        sie = _exposure(
            self.sie_store, "SELECT coalesce(sum(coalesce(settled,reserved)),0) FROM requests"
        )
        llm = _exposure(
            self.llm_ledger,
            "SELECT coalesce(sum(coalesce(settled,reserved)),0) FROM attempts WHERE provider=?",
            "superlinked",
        )
        return {"sie_usd": sie, "superlinked_llm_usd": llm}

    @contextmanager
    def admit(
        self, amount: float, refuse: type[Exception] = CombinedCeilingRefused
    ) -> Iterator[None]:
        """Hold the cross-ledger lock while checking the ceiling and inserting a reservation."""
        try:
            import fcntl
        except ImportError:  # pragma: no cover - POSIX only; fail closed elsewhere
            raise refuse("Combined Superlinked ceiling needs POSIX file locking") from None
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                total = sum(self.exposure().values())
                if total + amount > self.ceiling_usd + 1e-12:
                    raise refuse("Combined Superlinked ceiling exhausted")
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
