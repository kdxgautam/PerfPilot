"""Run one `perfpilot ... --json` child process at a time and stream its sanitized JSONL.

Decisions this module encodes:
- One active job per Studio instance, enforced in process and by a non-blocking file lock, so a
  second Studio cannot start a second run. The engine's own measurement lease, ledger locks and
  single-use authorization files remain authoritative across processes.
- A child is started without a shell, in its own session, from an argument list the server built.
  It is cancelled only by an explicit request (SIGINT, the engine's existing protocol) or when
  Studio shuts down. A browser disconnect never touches it.
- Only well-formed CLI JSONL lines (schema perfpilot.cli.v1) are forwarded, redacted and bounded.
  Raw stdout and stderr are never shown; stderr is kept in a private file for the operator.
- Memory is bounded: a job keeps at most MAX_LINES lines of at most MAX_LINE_BYTES each.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import re
import secrets
import signal
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = "perfpilot.cli.v1"
MAX_LINES = 5000
MAX_LINE_BYTES = 64 * 1024
MAX_RESULT_BYTES = 256 * 1024
MAX_STDERR_BYTES = 64 * 1024
KEEP_JOBS = 20
KEEPALIVE_SECONDS = 15.0
CANCEL_WAIT_SECONDS = 3.0
SHUTDOWN_GRACE_SECONDS = 200.0

EXIT_STATES = {
    0: "succeeded", 1: "failed", 2: "failed", 3: "not_accepted", 4: "inconclusive",
    5: "refused", 6: "infrastructure", 7: "failed", 130: "cancelled",
}  # fmt: skip
SECRET = re.compile(
    r"(?i)(api[-_]?key|token|secret|password|authorization)(\W{0,3})([A-Za-z0-9._~+/=-]{12,})"
)
SECRET_KEY = re.compile(r"(?i)(?:^authorization$|(?:^|[_-])(?:api[_-]?key|token|secret|password)$)")
RESULT_KEYS = (
    "status", "final_verdict", "final_speedup", "run_id", "authorization_id", "attempts",
    "error", "message", "cleanup_completed", "remaining_owned_containers", "provider", "model",
    "model_responses", "task", "environment", "total_seconds", "parent_id", "repository_id",
    "stage", "kind", "recovery", "independently_verified",
)  # fmt: skip
MANIFEST_PATH = re.compile(r"[^\s\"']*authorizations/([0-9a-f]{32})\.json")
READINESS_KEYS = (
    "problems", "spec_sha256", "config_sha256", "image_id", "index_id", "chunks",
    "cache_hits", "cache_misses", "profile_id",
)  # fmt: skip
HOTSPOT_KEYS = ("name", "path", "line", "self_seconds", "cumulative_seconds")
ACCOUNTING_KEYS = (
    "llm_exposure_before_usd", "llm_exposure_after_usd", "llm_run_increase_usd",
    "sie_exposure_before_usd", "sie_exposure_after_usd", "sie_unresolved_after",
)  # fmt: skip


class Busy(Exception):
    def __init__(self, job_id: str | None) -> None:
        super().__init__("Another operation is already running")
        self.job_id = job_id


class Redactor:
    """Replaces host paths and credential-like values in every string that leaves the server."""

    def __init__(self, root: Path) -> None:
        self.pairs = [(str(root), "<repo>"), (str(Path.home()), "~")]

    def text(self, value: str) -> str:
        for prefix, label in self.pairs:
            value = value.replace(prefix, label)
        return SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", value)

    def value(self, value: Any, depth: int = 0) -> Any:
        if isinstance(value, str):
            return self.text(value)[:2000]
        if depth > 6:
            return None
        if isinstance(value, list):
            return [self.value(v, depth + 1) for v in value[:100]]
        if isinstance(value, dict):
            return {
                str(k)[:80]: "[REDACTED]" if SECRET_KEY.search(str(k)) else self.value(v, depth + 1)
                for k, v in list(value.items())[:100]
            }
        return value


def _manifest_ids(text: str) -> str:
    """Replace authorization manifest paths with their identifiers before redaction, so the
    browser sees `manifest <id>` instead of a host path or a partially masked one."""
    return MANIFEST_PATH.sub(lambda m: f"manifest {m.group(1)}", text)


def public_result(record: dict[str, Any], redact: Redactor) -> dict[str, Any]:
    """The terminal result, reduced to verdicts, counts, ids and accounting totals."""
    value = record.get("result")
    payload: dict[str, Any] = value if isinstance(value, dict) else {}
    out: dict[str, Any] = {"command": record.get("command"), "exit_code": record.get("exit_code")}
    out.update({k: payload[k] for k in RESULT_KEYS if k in payload})
    for key in ("error", "message"):
        if isinstance(out.get(key), str):
            out[key] = _manifest_ids(out[key])
    accounting = payload.get("accounting")
    if isinstance(accounting, dict):
        out["accounting"] = {k: accounting[k] for k in ACCOUNTING_KEYS if k in accounting}
    request = payload.get("approval_request")
    if isinstance(request, dict) and isinstance(request.get("authorization_id"), str):
        out["approval_request"] = {"authorization_id": request["authorization_id"]}
    # M21 readiness steps: `repo check` reports problems on refusal inside the request payload.
    source = request if isinstance(request, dict) and "problems" in request else payload
    out.update({k: source[k] for k in READINESS_KEYS if k in source})
    preparation = source.get("preparation")
    if isinstance(preparation, dict):
        out["preparation"] = {
            str(k): bool(v.get("prepared_present")) for k, v in preparation.items()
            if isinstance(v, dict)
        }  # fmt: skip
    hotspots = payload.get("hotspots")
    if isinstance(hotspots, list):
        out["hotspots"] = [
            {k: h[k] for k in HOTSPOT_KEYS if k in h} for h in hotspots[:10] if isinstance(h, dict)
        ]
    return redact.value(out)  # type: ignore[no-any-return]


@dataclass
class Job:
    id: str
    kind: str
    label: str
    meta: dict[str, Any]
    started_at: float
    state: str = "running"
    exit_code: int | None = None
    result: dict[str, Any] | None = None
    lines: list[dict[str, Any]] = field(default_factory=list)
    dropped: int = 0
    unparsed: int = 0
    cancel_requested: bool = False
    stderr_bytes: int = 0
    finished_at: float | None = None
    proc: asyncio.subprocess.Process | None = None
    task: asyncio.Task[None] | None = None
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)
    first_line: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def terminal(self) -> bool:
        return self.state != "running"

    def public(self) -> dict[str, Any]:
        end = self.finished_at or time.monotonic()
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "state": "cancelling" if self.cancel_requested and not self.terminal else self.state,
            "mode": self.meta.get("mode"),
            "authorization_id": self.meta.get("authorization_id"),
            "task": self.meta.get("task"),
            "repository": self.meta.get("repository"),
            "elapsed_seconds": round(end - self.started_at, 1),
            "exit_code": self.exit_code,
            "last_seq": len(self.lines),
            "dropped_lines": self.dropped,
            "unparsed_lines": self.unparsed,
            "cancel_requested": self.cancel_requested,
            "result": self.result,
        }


Spawn = Callable[[Sequence[str], Path], Any]


async def _spawn(argv: Sequence[str], cwd: Path) -> asyncio.subprocess.Process:
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "NO_COLOR": "1", "TERM": "dumb",
           "PROMPT_TOOLKIT_NO_CPR": "1"}  # fmt: skip
    return await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,  # a terminal Ctrl+C aimed at Studio must not reach the child
        limit=MAX_LINE_BYTES * 4,
    )


class RunSupervisor:
    def __init__(self, root: Path, studio_dir: Path, *, spawn: Spawn = _spawn) -> None:
        self.root = root
        self.dir = studio_dir
        self._spawn = spawn
        self._redact = Redactor(root)
        self._jobs: dict[str, Job] = {}
        self._active: Job | None = None
        self._lock_fd: int | None = None
        self._start_guard = asyncio.Lock()

    # ---------- queries ----------
    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def jobs(self) -> list[Job]:
        return sorted(self._jobs.values(), key=lambda j: j.started_at, reverse=True)

    @property
    def active(self) -> Job | None:
        return self._active if self._active and not self._active.terminal else None

    # ---------- start ----------
    def _acquire(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.dir / "active.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise Busy(None) from None
        self._lock_fd = fd

    def _release(self) -> None:
        if self._lock_fd is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
                os.close(self._lock_fd)
            self._lock_fd = None

    async def start(
        self, kind: str, argv: Sequence[str], *, label: str, meta: dict[str, Any] | None = None
    ) -> Job:
        async with self._start_guard:
            if self.active is not None:
                raise Busy(self.active.id)
            self._acquire()
            try:
                proc = await self._spawn(argv, self.root)
            except BaseException:
                self._release()
                raise
            job = Job(
                secrets.token_hex(16), kind, label, dict(meta or {}), time.monotonic(), proc=proc
            )
            self._jobs[job.id] = job
            self._active = job
            self._evict()
            job.task = asyncio.create_task(self._pump(job), name=f"studio-job-{job.id[:8]}")
            return job

    def _evict(self) -> None:
        done = [j for j in self.jobs() if j.terminal]
        for old in done[KEEP_JOBS:]:
            self._jobs.pop(old.id, None)

    # ---------- reading the child ----------
    def _job_dir(self, job: Job) -> Path:
        path = self.dir / "jobs" / job.id
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    async def _pump(self, job: Job) -> None:
        proc = job.proc
        assert proc is not None and proc.stdout is not None and proc.stderr is not None
        stream = os.fdopen(
            os.open(
                self._job_dir(job) / "stream.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600
            ),
            "a",
        )
        err = os.fdopen(
            os.open(
                self._job_dir(job) / "stderr.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600
            ),
            "ab",
        )
        try:
            await asyncio.gather(
                self._read_stdout(job, proc.stdout, stream),
                self._read_stderr(job, proc.stderr, err),
            )
            await proc.wait()
        except asyncio.CancelledError:
            raise
        finally:
            stream.close()
            err.close()
            await self._finish(job, proc.returncode if proc.returncode is not None else -1)

    async def _read_stdout(self, job: Job, reader: asyncio.StreamReader, stream: Any) -> None:
        while True:
            try:
                raw = await reader.readline()
            except (ValueError, asyncio.LimitOverrunError):
                job.unparsed += 1  # an oversize line is dropped, never forwarded
                continue
            if not raw:
                return
            await self._ingest(job, raw, stream)

    async def _read_stderr(self, job: Job, reader: asyncio.StreamReader, sink: Any) -> None:
        while chunk := await reader.read(4096):
            room = MAX_STDERR_BYTES - job.stderr_bytes
            if room > 0:
                sink.write(chunk[:room])
                sink.flush()
            job.stderr_bytes += len(chunk)  # counted, never shown

    async def _ingest(self, job: Job, raw: bytes, stream: Any) -> None:
        if len(raw) > MAX_RESULT_BYTES:
            job.unparsed += 1
            return
        try:
            line = json.loads(raw)
        except ValueError:
            job.unparsed += 1
            return
        kind = line.get("type") if isinstance(line, dict) else None
        if len(raw) > MAX_LINE_BYTES and kind != "result":
            job.unparsed += 1
            return
        if (
            not isinstance(line, dict)
            or line.get("schema") != SCHEMA
            or kind not in {"event", "notice", "result"}
        ):
            job.unparsed += 1
            return
        job.first_line.set()
        if kind == "result":
            line = {"schema": SCHEMA, "type": "result", **public_result(line, self._redact)}
            job.result = {k: v for k, v in line.items() if k not in {"schema", "type"}}
        else:
            if len(job.lines) >= MAX_LINES:
                job.dropped += 1
                return
            line = self._redact.value(line)
        async with job.cond:
            job.lines.append(line)
            stream.write(json.dumps({"seq": len(job.lines), "line": line}) + "\n")
            stream.flush()
            job.cond.notify_all()

    async def _finish(self, job: Job, code: int) -> None:
        async with job.cond:
            reported = (job.result or {}).get("exit_code")
            job.exit_code = reported if isinstance(reported, int) else code
            if job.result is None:
                # The CLI always ends with a result line. Without one the child died abruptly.
                job.state = (
                    "cancelled"
                    if job.cancel_requested and code in {130, -signal.SIGINT}
                    else "lost"
                )
            else:
                job.state = EXIT_STATES.get(job.exit_code, "failed")
            job.finished_at = time.monotonic()
            job.cond.notify_all()
        self._release()
        meta = {
            "id": job.id,
            "kind": job.kind,
            "state": job.state,
            "exit_code": job.exit_code,
            "result": job.result,
            "dropped_lines": job.dropped,
            "unparsed_lines": job.unparsed,
        }
        with contextlib.suppress(OSError):
            fd = os.open(
                self._job_dir(job) / "meta.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
            )
            with os.fdopen(fd, "w") as handle:
                json.dump(meta, handle)

    # ---------- events ----------
    async def events(
        self, job: Job, after: int = 0
    ) -> AsyncIterator[tuple[int, dict[str, Any]] | None]:
        """Yield (seq, line) in order, None as a keepalive, and return once the job has ended and
        every line has been delivered. Reconnects pass the last seq they received."""
        sent = max(0, after)
        while True:
            async with job.cond:
                if sent >= len(job.lines) and not job.terminal:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(job.cond.wait(), KEEPALIVE_SECONDS)
                batch = job.lines[sent:]
                ended = job.terminal
            if not batch and not ended:
                yield None
                continue
            for line in batch:
                sent += 1
                yield sent, line
            if ended and sent >= len(job.lines):
                return

    # ---------- cancellation and shutdown ----------
    async def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.terminal:
            raise RuntimeError("terminal")
        if job.cancel_requested:
            raise RuntimeError("cancelling")
        job.cancel_requested = True
        # Give the child a moment to install its signal handlers, then use the engine's own
        # protocol: one SIGINT, a shielded cleanup window, then a result line with exit 130.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(job.first_line.wait(), CANCEL_WAIT_SECONDS)
        if job.proc is not None and job.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                job.proc.send_signal(signal.SIGINT)
        return job

    async def shutdown(self, grace: float = SHUTDOWN_GRACE_SECONDS) -> dict[str, Any] | None:
        """Cancel the active job and wait for its cleanup. A child still running after the grace
        period is left alone, because killing it would skip container cleanup. It is reported."""
        job = self.active
        if job is None:
            return None
        with contextlib.suppress(RuntimeError, KeyError):
            await self.cancel(job.id)
        task = job.task
        if task is not None:
            await asyncio.wait({task}, timeout=grace)
        if not job.terminal:
            pid = job.proc.pid if job.proc else None
            self._release()
            return {
                "abandoned_job": job.id,
                "pid": pid,
                "advice": "run `perfpilot doctor` for leftover containers",
            }
        return None
