"""Small host-only cache and cross-process measurement lease."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import re
import stat
import time
import uuid
from pathlib import Path
from typing import Any


def directory(path: Path) -> int:
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.absolute().parts[1:]:
            if part in {".", ".."}:
                raise ValueError("Unsafe storage directory")
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_cache(root: Path, key: str) -> dict[str, Any] | None:
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("Invalid cache key")
    fd = directory(root)
    try:
        try:
            source = os.open(key + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(source, "r") as stream:
                info = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or info.st_size > 32 * 1024**2
                ):
                    return None
                value = json.loads(stream.read(32 * 1024**2 + 1))
                return value if isinstance(value, dict) else None
        except (OSError, ValueError):
            return None
    finally:
        os.close(fd)


def write_cache(root: Path, key: str, value: dict[str, Any]) -> None:
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("Invalid cache key")
    fd = directory(root)
    temporary = uuid.uuid4().hex + ".tmp"
    try:
        out = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
        )
        with os.fdopen(out, "w") as stream:
            json.dump(value, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, key + ".json", src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)


class MeasurementLease:
    """One lease per operator account across cache directories and engine instances."""

    def __init__(self) -> None:
        self.fd: int | None = None
        self.wait_seconds = 0.0

    async def __aenter__(self) -> MeasurementLease:
        # One conservative local lock also covers containers on multiple local Docker contexts.
        parent = directory(Path.home() / ".cache/perfpilot/locks")
        try:
            self.fd = os.open(
                "measurements.lock",
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
                dir_fd=parent,
            )
        finally:
            os.close(parent)
        start = time.monotonic()
        try:
            info = os.fstat(self.fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Unsafe measurement lock")
            while True:
                try:
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(0.05)
            self.wait_seconds = time.monotonic() - start
            return self
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise

    async def __aexit__(self, *args: Any) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
