"""Bounded local artifacts with no caller-selected filenames or symlink traversal."""

import asyncio
import contextvars
import json
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

ARTIFACT_ID_RE = re.compile(r"^[a-f0-9]{32}$")
ALLOWED_ARTIFACT_NAMES = {
    "stdout.txt",
    "stderr.txt",
    "result.json",
    "patch.diff",
    "events.jsonl",
    "summary.txt",
}


def to_relative_artifact_ref(recorded: str, artifact_dir: Path) -> str:
    """Convert an in-root artifact path into a portable ``<32-hex>/<32-hex>/<name>`` ref.

    Already-relative valid refs stay unchanged. Non-path sentinels or outside paths are
    returned unchanged so offline tests and legacy diagnostics remain unaffected.
    """
    if not recorded or "\x00" in recorded or "\\" in recorded:
        return recorded
    path = Path(recorded)
    if not path.is_absolute():
        parts = PurePosixPath(recorded).parts
        if (
            len(parts) == 3
            and ".." not in parts
            and ARTIFACT_ID_RE.fullmatch(parts[0])
            and ARTIFACT_ID_RE.fullmatch(parts[1])
            and parts[2] in ALLOWED_ARTIFACT_NAMES
        ):
            return f"{parts[0]}/{parts[1]}/{parts[2]}"
        return recorded
    for root in (artifact_dir.absolute(), artifact_dir.resolve()):
        if path.is_relative_to(root):
            parts = path.relative_to(root).parts
            if (
                len(parts) == 3
                and ARTIFACT_ID_RE.fullmatch(parts[0])
                and ARTIFACT_ID_RE.fullmatch(parts[1])
                and parts[2] in ALLOWED_ARTIFACT_NAMES
            ):
                return f"{parts[0]}/{parts[1]}/{parts[2]}"
            return recorded
    return recorded


def resolve_artifact_ref(
    recorded: str,
    artifact_dir: Path,
    *,
    allowed_names: set[str] | None = None,
) -> PurePosixPath:
    """Validate and map a relative or legacy absolute artifact ref to ``<id>/<id>/<name>``."""
    names = allowed_names if allowed_names is not None else ALLOWED_ARTIFACT_NAMES
    if not recorded or "\x00" in recorded or "\\" in recorded:
        raise ValueError("Run references an artifact with an unexpected layout")
    path = Path(recorded)
    if not path.is_absolute():
        parts = PurePosixPath(recorded).parts
        if ".." in parts:
            raise ValueError("Run references an artifact with an unexpected layout")
    else:
        for root in (artifact_dir.absolute(), artifact_dir.resolve()):
            if path.is_relative_to(root):
                parts = path.relative_to(root).parts
                break
        else:
            raise ValueError("Run references an artifact outside its artifact directory")
    if (
        len(parts) != 3
        or not ARTIFACT_ID_RE.fullmatch(parts[0])
        or not ARTIFACT_ID_RE.fullmatch(parts[1])
        or parts[2] not in names
    ):
        raise ValueError("Run references an artifact with an unexpected layout")
    return PurePosixPath(*parts)

EventObserver = Callable[[str, dict[str, Any]], None]
_observer: contextvars.ContextVar[EventObserver | None] = contextvars.ContextVar(
    "perfpilot_event_observer", default=None
)


@contextmanager
def observe_events(callback: EventObserver) -> Iterator[None]:
    """Notify ``callback(journal_id, record)`` after each journal line is persisted.

    The observer is display-only: it receives a copy of the persisted, redacted record and
    any exception it raises is discarded, so it cannot change engine outcomes or evidence.
    """
    token = _observer.set(callback)
    try:
        yield
    finally:
        _observer.reset(token)


def _notify(journal: str, line: str) -> None:
    callback = _observer.get()
    if callback is None:
        return
    try:
        callback(journal, json.loads(line))
    except Exception:
        pass


class ArtifactManager:
    def __init__(self, root: Path, environment_id: str, secrets: list[str]) -> None:
        self.root = root.absolute()
        if not re.fullmatch(r"[a-f0-9]{32}", environment_id):
            raise ValueError("Invalid environment identifier")
        self.environment_id = environment_id
        self.secrets = [s for s in secrets if s]

    def redact(self, text: str) -> str:
        for secret in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
            text = text.replace(json.dumps(secret)[1:-1], "[REDACTED]")
        return text

    def _write(
        self, identifier: str, name: str, text: str, append: bool, redact: bool = True
    ) -> str:
        if not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise ValueError("Invalid artifact identifier")
        if name not in ALLOWED_ARTIFACT_NAMES:
            raise ValueError("Invalid artifact name")
        # Walk from / using dirfds so existing and newly created components cannot be links.
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in [*self.root.parts[1:], self.environment_id, identifier]:
                if part in {"..", "."}:
                    raise ValueError("Invalid artifact root")
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            out = os.open(
                name,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | (os.O_APPEND if append else 0),
                0o600,
                dir_fd=fd,
            )
            with os.fdopen(out, "w") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Artifact must be a regular file without hard links")
                if not append:
                    stream.truncate(0)
                stream.write(self.redact(text) if redact else text)
        finally:
            os.close(fd)
        return str(self.root / self.environment_id / identifier / name)

    async def write(self, identifier: str, name: str, text: str) -> str:
        return await asyncio.to_thread(self._write, identifier, name, text, False)

    def redact_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {k: self.redact_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(v) for v in value]
        return value

    async def write_json(self, identifier: str, value: Any) -> str:
        text = json.dumps(self.redact_value(value), default=str, indent=2)
        return await asyncio.to_thread(self._write, identifier, "result.json", text, False, False)

    async def event(self, event: str, **details: Any) -> None:
        value = {"event": event, "at": datetime.now(UTC).isoformat(), **details}
        line = json.dumps(self.redact_value(value), default=str) + "\n"
        await asyncio.to_thread(self._write, self.environment_id, "events.jsonl", line, True, False)
        _notify(self.environment_id, line)
