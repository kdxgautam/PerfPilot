"""One bounded operator-owned SQLite store; durable vectors and atomic publication."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from perfpilot.benchmarking.storage import directory
from perfpilot.schemas.retrieval import (
    SIE_REQUEST_CEILING,
    SIE_TOKEN_CEILING,
    SIE_USD_CEILING,
    CodeChunk,
    IndexManifest,
    SourceSnapshot,
)


class BudgetExhausted(ValueError):
    """Content-safe explanation of the operator guard that refused dispatch."""


class Store:
    def __init__(self, root: Path, limit: int = 2 * 1024**3) -> None:
        self.root = root.absolute()
        self.limit = limit
        # Optional cross-ledger guard (M18 combined Superlinked ceiling); duck-typed so the
        # retrieval layer does not depend on the LLM ledger.
        self.admission: Any = None
        fd = directory(self.root)
        try:
            for name in [
                "index.sqlite",
                "index.sqlite-journal",
                "index.sqlite-wal",
                "index.sqlite-shm",
            ]:
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("Unsafe retrieval database")
                except FileNotFoundError:
                    pass
            handle = os.open(
                "index.sqlite", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=fd
            )
            os.close(handle)
        finally:
            os.close(fd)
        self.check_space(32768)
        self.db = sqlite3.connect(self.root / "index.sqlite", timeout=5)
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute("PRAGMA temp_store=MEMORY")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute(f"PRAGMA max_page_count={max(8, int(limit * 0.75) // 4096)}")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY,data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS indexes(id TEXT PRIMARY KEY,data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS chunks(index_id TEXT,id TEXT,data TEXT NOT NULL,
            PRIMARY KEY(index_id,id));
        CREATE TABLE IF NOT EXISTS embeddings(key TEXT PRIMARY KEY,model TEXT NOT NULL,
            dimensions INTEGER NOT NULL,vector BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS links(index_id TEXT,chunk_id TEXT,embedding_key TEXT,
            PRIMARY KEY(index_id,chunk_id));
        CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY,kind TEXT,model TEXT,
            reserved REAL,settled REAL,tokens INTEGER,status TEXT,data TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS traces(id INTEGER PRIMARY KEY,kind TEXT,data TEXT);
        """)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def size(self) -> int:
        total = 0
        for root, dirs, files in os.walk(self.root, followlinks=False):
            if any(Path(root, d).is_symlink() for d in dirs):
                raise ValueError("Unsafe storage link")
            for name in files:
                p = Path(root, name)
                info = p.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Unsafe storage file")
                total += info.st_size
        return total

    def check_space(self, reserve: int = 0) -> None:
        if self.size() + reserve > self.limit:
            raise ValueError("Retrieval storage budget exceeded")

    def trace(self, kind: str, data: dict[str, Any]) -> None:
        raw = json.dumps(data, allow_nan=False)
        self.check_space(len(raw.encode()) * 2 + 32768)
        with self.db:
            self.db.execute("INSERT INTO traces(kind,data) VALUES(?,?)", (kind, raw))

    def save_index(
        self, snapshot: SourceSnapshot, manifest: IndexManifest, chunks: list[CodeChunk]
    ) -> None:
        raw = snapshot.model_dump_json()
        rows = [(manifest.id, c.id, c.model_dump_json()) for c in chunks]
        self.check_space(2 * (len(raw.encode()) + sum(len(r[2].encode()) for r in rows)) + 65536)
        with self.db:
            # The source identity can stay fixed when only the trusted workload changes.
            # Refresh its compatible workload provenance without rebuilding vectors.
            self.db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?)", (snapshot.id, raw))
            self.db.executemany("INSERT OR REPLACE INTO chunks VALUES(?,?,?)", rows)
            self.db.execute(
                "INSERT OR IGNORE INTO indexes VALUES(?,?)",
                (manifest.id, manifest.model_dump_json()),
            )

    def manifest(self, identifier: str) -> IndexManifest:
        row = self.db.execute("SELECT data FROM indexes WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("Unknown index")
        return IndexManifest.model_validate_json(row[0])

    def update(self, manifest: IndexManifest) -> None:
        self.check_space(65536)
        with self.db:
            self.db.execute(
                "UPDATE indexes SET data=? WHERE id=?", (manifest.model_dump_json(), manifest.id)
            )

    def snapshot(self, identifier: str) -> SourceSnapshot:
        row = self.db.execute("SELECT data FROM snapshots WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("Unknown snapshot")
        return SourceSnapshot.model_validate_json(row[0])

    def chunks(self, identifier: str) -> list[CodeChunk]:
        return [
            CodeChunk.model_validate_json(row[0])
            for row in self.db.execute(
                "SELECT data FROM chunks WHERE index_id=? ORDER BY id", (identifier,)
            )
        ]

    def cached(self, key: str, model: str, dimension: int) -> NDArray[np.float32] | None:
        row = self.db.execute(
            "SELECT model,dimensions,vector FROM embeddings WHERE key=?", (key,)
        ).fetchone()
        if row is None:
            return None
        if row[:2] != (model, dimension):
            raise ValueError("Incompatible cached embedding")
        vector = np.frombuffer(row[2], dtype="<f4")
        return normalize(vector, dimension)

    def has_cached(self, key: str, model: str, dimension: int) -> bool:
        return self.cached(key, model, dimension) is not None

    def link_cached(self, index: str, entries: list[tuple[str, str]]) -> None:
        self.check_space(len(entries) * 256 + 65536)
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO links VALUES(?,?,?)",
                [(index, chunk, key) for chunk, key in entries],
            )

    def save_vectors(
        self,
        index: str,
        entries: list[tuple[str, str, NDArray[np.float32]]],
        model: str,
        dimension: int,
    ) -> None:
        self.check_space(len(entries) * (dimension * 4 + 2048) * 3 + 65536)
        with self.db:
            for chunk, key, vector in entries:
                vector = normalize(vector, dimension)
                self.db.execute(
                    "INSERT OR IGNORE INTO embeddings VALUES(?,?,?,?)",
                    (key, model, dimension, vector.astype("<f4").tobytes()),
                )
                self.db.execute("INSERT OR REPLACE INTO links VALUES(?,?,?)", (index, chunk, key))

    def linked(self, index: str) -> set[str]:
        return {
            row[0]
            for row in self.db.execute("SELECT chunk_id FROM links WHERE index_id=?", (index,))
        }

    def vectors(
        self, index: str, model: str, dimension: int
    ) -> list[tuple[str, NDArray[np.float32]]]:
        rows = self.db.execute(
            """SELECT l.chunk_id,e.model,e.dimensions,e.vector FROM links l
            JOIN embeddings e ON e.key=l.embedding_key WHERE l.index_id=? ORDER BY l.chunk_id""",
            (index,),
        )
        result = []
        for chunk, m, d, raw in rows:
            if (m, d) != (model, dimension):
                raise ValueError("Mixed vector model/dimensions")
            result.append((chunk, normalize(np.frombuffer(raw, dtype="<f4"), dimension)))
        return result

    def reserve(
        self,
        kind: str,
        model: str,
        amount: float,
        tokens: int,
        ceiling: float,
        request_limit: int,
        token_limit: int,
    ) -> int:
        if (
            not np.isfinite(amount)
            or amount < 0
            or tokens < 0
            or not 0 < ceiling <= SIE_USD_CEILING
        ):
            raise ValueError("Invalid budget reservation")
        if not 0 < request_limit <= SIE_REQUEST_CEILING or not 0 < token_limit <= SIE_TOKEN_CEILING:
            raise ValueError("Invalid budget reservation")
        self.check_space(65536)
        if self.admission is not None:
            with self.admission.admit(amount, BudgetExhausted):
                return self._reserve(
                    kind, model, amount, tokens, ceiling, request_limit, token_limit
                )
        return self._reserve(kind, model, amount, tokens, ceiling, request_limit, token_limit)

    def _reserve(
        self,
        kind: str,
        model: str,
        amount: float,
        tokens: int,
        ceiling: float,
        request_limit: int,
        token_limit: int,
    ) -> int:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            spent, count, used = self.db.execute(
                "SELECT coalesce(sum(coalesce(settled,reserved)),0),count(*),"
                "coalesce(sum(tokens),0) FROM requests"
            ).fetchone()
            if spent + amount > ceiling:
                raise BudgetExhausted("M4 API budget exhausted: cost ceiling")
            if count >= request_limit:
                raise BudgetExhausted("M4 API budget exhausted: request limit")
            if used + tokens > token_limit:
                raise BudgetExhausted("M4 API budget exhausted: conservative token limit")
            cursor = self.db.execute(
                "INSERT INTO requests(kind,model,reserved,tokens,status,data,created) "
                "VALUES(?,?,?,?,?,?,?)",
                (kind, model, amount, tokens, "reserved", "{}", time.time()),
            )
            self.db.commit()
            return int(cursor.lastrowid or 0)
        except BaseException:
            self.db.rollback()
            raise

    def settle(self, request: int, amount: float | None, status: str, data: dict[str, Any]) -> None:
        if amount is not None and (not np.isfinite(amount) or amount < 0):
            raise ValueError("Invalid charge")
        with self.db:
            self.db.execute(
                "UPDATE requests SET settled=?,status=?,data=? WHERE id=?",
                (amount, status, json.dumps(data, allow_nan=False), request),
            )

    def budget(self) -> dict[str, Any]:
        settled, exposure, count, tokens = self.db.execute(
            "SELECT coalesce(sum(settled),0),coalesce(sum(coalesce(settled,reserved)),0),count(*),"
            "coalesce(sum(tokens),0) FROM requests"
        ).fetchone()
        return {
            "settled_usd": settled,
            "settled_plus_reserved_usd": exposure,
            "http_attempts": count,
            "conservative_input_tokens": tokens,
            "unknown_charges": self.db.execute(
                "SELECT count(*) FROM requests WHERE settled IS NULL"
            ).fetchone()[0],
        }


def normalize(value: Any, dimension: int) -> NDArray[np.float32]:
    vector = np.asarray(value, dtype=np.float32)
    if vector.shape != (dimension,) or not np.isfinite(vector).all():
        raise ValueError("Invalid embedding vector")
    norm = float(np.linalg.norm(vector.astype(np.float64)))
    if norm <= 1e-12:
        raise ValueError("Zero embedding vector")
    return np.asarray(vector / norm, dtype=np.float32)
