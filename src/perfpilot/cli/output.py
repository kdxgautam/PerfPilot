"""Terminal rendering for live journal events and recorded playback.

Renderers only display sanitized copies of already-persisted records. Events reach the
renderer through a bounded queue drained by a separate thread, so a slow terminal can drop
display lines but cannot block or alter execution. The JSONL journal remains complete.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
from typing import IO, Any

SCHEMA = "perfpilot.cli.v1"
TEXT_LIMIT = 240
LIST_LIMIT = 8

VERIFICATION_KEYS = {
    "verdict",
    "patch_digest",
    "speedup",
    "observed_speedup_band",
    "tests_passed",
    "tests_failed",
    "reasons",
}
ALLOWED: dict[str, set[str]] = {
    "stage_started": {"stage", "supplied", "attempt"},
    "stage_skipped": {"stage", "reason"},
    "prepare": {"index"},
    "baseline": {"valid", "cache_hit", "tests_passed", "median_seconds", "cv"},
    "profile": {"profile", "status", "hotspots"},
    "profile_failed": {"status", "hotspots"},
    "tool": {"tool", "query", "result"},
    "tool_denied": {"tool", "query", "reason"},
    "search": {"query", "status", "method", "hits"},
    "discovery_skipped": {"query", "reason"},
    "model_response": {"phase", "response_type", "requests", "elapsed_seconds", "tokens"},
    "model_termination_claim": {"claim", "authoritative"},
    "investigation": {"hypotheses"},
    "investigation_denied": {"unsupported_ids"},
    "candidate": {"hypothesis"},
    "candidate_validated": {"patch_digest", "paths"},
    "candidate_denied": {"patch_digest", "reason"},
    "verification": VERIFICATION_KEYS,
    "final_verification": VERIFICATION_KEYS,
    "run_completed": {"status", "final_verdict", "final_speedup", "attempts", "total_seconds"},
    "cancelled": set(),
    "workflow_error": {"error_type", "error_message"},
    "lifecycle": {"status"},
    "policy_denied": {"operation", "reason"},
    "measurement_started": {"mode", "selection", "patched"},
    "measurement_completed": {
        "mode",
        "selection",
        "patched",
        "ok",
        "patch_rejected",
        "workload_seconds",
        "total_seconds",
        "cleanup_confirmed",
    },
    "command_stage": {
        "stage",
        "status",
        "index_id",
        "chunks",
        "files",
        "verdict",
        "speedup",
        "observed_speedup_band",
        "tests_passed",
        "tests_failed",
        "profile_status",
        "hotspots",
        "reason",
        "cache_hit",
    },
}
CONTAINER_EVENTS = {"lifecycle", "policy_denied", "measurement_started", "measurement_completed"}
MODEL_EVENTS = {"model_response", "model_termination_claim", "investigation", "candidate"}


def bounded(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return value if len(value) <= TEXT_LIMIT else value[: TEXT_LIMIT - 1] + "…"
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if depth >= 2:
        return None
    if isinstance(value, (list, tuple)):
        return [bounded(v, depth + 1) for v in list(value)[:LIST_LIMIT]]
    if isinstance(value, dict):
        return {
            str(k)[:64]: bounded(v, depth + 1) for k, v in list(value.items())[: LIST_LIMIT * 2]
        }
    return None


def sanitize(record: dict[str, Any]) -> dict[str, Any]:
    """Keep only whitelisted, bounded fields; unknown event kinds keep their name and time."""
    kind = str(record.get("event", "unknown"))[:64]
    keys = ALLOWED.get(kind, set())
    clean: dict[str, Any] = {"event": kind}
    if isinstance(record.get("at"), str):
        clean["at"] = record["at"][:40]
    for key in sorted(keys):
        if key in record:
            clean[key] = bounded(record[key])
    return clean


def source_of(kind: str) -> str:
    if kind in CONTAINER_EVENTS:
        return "container"
    if kind == "command_stage":
        return "cli"
    return "workflow"


def clock(seconds: float) -> str:
    minutes, rest = divmod(max(0.0, seconds), 60)
    return f"+{int(minutes):02d}:{rest:04.1f}"


def ratio(value: Any) -> str:
    return f"{value:.3f}×" if isinstance(value, (int, float)) else "n/a"


def seconds(value: Any) -> str:
    return f"{value:.4f} s" if isinstance(value, (int, float)) else "n/a"


def describe(event: dict[str, Any], model_tag: str) -> tuple[str, str]:
    """Return (authority tag, message). Values come only from the event itself."""
    kind = event["event"]
    get = event.get
    if kind == "stage_started":
        extra = f" (attempt {get('attempt')})" if get("attempt") else ""
        extra += " (profile supplied by host)" if get("supplied") else ""
        return "HOST", f"▶ {get('stage')} started{extra}"
    if kind == "stage_skipped":
        return "HOST", f"■ {get('stage')} skipped: {get('reason')}"
    if kind == "prepare":
        return "HOST", "workflow prepared" + (
            f" · index {str(get('index'))[:12]}" if "index" in event else ""
        )
    if kind == "baseline":
        # Show only recorded fields; older journals omit validity and cache state.
        parts = []
        if "valid" in event:
            parts.append("valid" if get("valid") else "INVALID")
        if "cache_hit" in event:
            parts.append("cached" if get("cache_hit") else "measured")
        if not parts:
            parts.append("established (details not in this journal)")
        if get("tests_passed") is not None:
            parts.append(f"{get('tests_passed')} tests passed")
        if get("median_seconds") is not None:
            parts.append(f"median {seconds(get('median_seconds'))}")
        cv = event.get("cv")
        if isinstance(cv, (int, float)):
            parts.append(f"CV {cv * 100:.2f}%")
        valid = event.get("valid")
        mark = "✓" if valid is True else "✗" if valid is False else "■"
        return "HOST", f"{mark} baseline " + " · ".join(parts)
    if kind in {"profile", "profile_failed"}:
        hot = ", ".join(
            f"{h.get('name')} {seconds(h.get('self_seconds'))}"
            for h in get("hotspots") or []
            if isinstance(h, dict)
        )
        mark = "✓" if kind == "profile" else "✗"
        status = f" {get('status')}" if get("status") else ""
        return "HOST", f"{mark} profile{status}" + (f" · hotspots: {hot}" if hot else "")
    if kind == "tool":
        result = get("result") or {}
        summary = ", ".join(f"{k}={v}" for k, v in result.items() if v is not None)
        query = get("query") or ""
        return "TOOL", f"{get('tool')}({query[:80]!r})" + (f" → {summary}" if summary else "")
    if kind == "tool_denied":
        return "DENIED", f"{get('tool')}({str(get('query') or '')[:60]!r}) denied: {get('reason')}"
    if kind == "search":
        return "HOST", (
            f"retrieval search {str(get('query'))[:80]!r} · {get('status')} · "
            f"{get('method')} · {get('hits')} hits"
        )
    if kind == "discovery_skipped":
        return "HOST", f"search skipped ({get('reason')}): {str(get('query'))[:80]!r}"
    if kind == "model_response":
        tokens = get("tokens") or {}
        token_text = (
            (" · tokens " + ", ".join(f"{k}={v}" for k, v in tokens.items())) if tokens else ""
        )
        return model_tag, (
            f"{get('response_type')} received ({get('phase')}) after "
            f"{get('elapsed_seconds')} s · request {get('requests')}{token_text}"
        )
    if kind == "model_termination_claim":
        return model_tag, f"termination claim {str(get('claim'))[:80]!r} (not authoritative)"
    if kind == "investigation":
        return model_tag, f"hypotheses proposed: {', '.join(map(str, get('hypotheses') or []))}"
    if kind == "investigation_denied":
        return "DENIED", f"investigation cited unsupported IDs: {get('unsupported_ids')}"
    if kind == "candidate":
        return model_tag, f"candidate patch proposed for {get('hypothesis')}"
    if kind == "candidate_validated":
        return "HOST", (
            f"✓ patch validated {str(get('patch_digest'))[:12]} · {', '.join(get('paths') or [])}"
        )
    if kind == "candidate_denied":
        return "DENIED", f"patch {str(get('patch_digest'))[:12]} denied: {get('reason')}"
    if kind in {"verification", "final_verification"}:
        label = "independent confirmation" if kind == "final_verification" else "verification"
        parts = [str(get("verdict"))]
        if get("tests_passed") is not None:
            parts.append(f"{get('tests_passed')} passed / {get('tests_failed')} failed")
        if get("speedup") is not None:
            parts.append(f"speedup {ratio(get('speedup'))}")
        band = get("observed_speedup_band")
        if isinstance(band, list) and len(band) == 2:
            parts.append(f"band {ratio(band[0])}–{ratio(band[1])}")
        reasons = get("reasons") or []
        if reasons and get("verdict") != "accepted":
            parts.append("; ".join(map(str, reasons)))
        return "HOST", f"■ {label}: " + " · ".join(parts)
    if kind == "run_completed":
        return "HOST", (
            f"■ workflow completed: {get('status')} · final {get('final_verdict') or 'not run'}"
            f" · {get('attempts')} attempt(s) · {get('total_seconds')} s"
        )
    if kind == "cancelled":
        return "HOST", "■ workflow cancelled"
    if kind == "workflow_error":
        return "HOST", f"✗ workflow error {get('error_type')}: {get('error_message')}"
    if kind == "lifecycle":
        return "DOCKER", f"container {get('status')}"
    if kind == "policy_denied":
        return "DENIED", f"container {get('operation')} denied: {get('reason')}"
    if kind == "measurement_started":
        patched = "candidate" if get("patched") else "untouched"
        return "DOCKER", f"{get('mode')} run started ({patched} source)"
    if kind == "measurement_completed":
        patched = "candidate" if get("patched") else "untouched"
        status = "ok" if get("ok") else ("patch rejected" if get("patch_rejected") else "failed")
        timing = (
            f" · workload {seconds(get('workload_seconds'))}" if get("workload_seconds") else ""
        )
        clean = "" if get("cleanup_confirmed") else " · CLEANUP UNCONFIRMED"
        return "DOCKER", (
            f"{get('mode')} run {status} ({patched}){timing} · {get('total_seconds')} s{clean}"
        )
    if kind == "command_stage":
        fields = {
            k: v
            for k, v in event.items()
            if k not in {"event", "at", "stage", "status", "hotspots"}
        }
        if get("hotspots"):
            fields["hotspots"] = ", ".join(
                f"{h.get('name')} {seconds(h.get('self_seconds'))}"
                for h in get("hotspots") or []
                if isinstance(h, dict)
            )
        text = ", ".join(f"{k}={v}" for k, v in fields.items() if v is not None)
        mark = {"started": "▶", "completed": "✓", "failed": "✗"}.get(str(get("status")), "·")
        return "HOST", f"{mark} {get('stage')} {get('status')}" + (f" · {text}" if text else "")
    return "HOST", kind


ACTIVITY_END = {
    "baseline",
    "profile",
    "profile_failed",
    "investigation",
    "investigation_denied",
    "candidate",
    "verification",
    "final_verification",
    "run_completed",
    "stage_skipped",
    "workflow_error",
    "cancelled",
}


# Colour follows the host outcome a line reports. It is applied in Rich mode only; Rich
# honours NO_COLOR and non-colour terminals, and --plain and --json output stay uncoloured.
MARK_STYLES = {"✓": "green", "✗": "bold red", "!": "yellow", "·": "dim", "▶": "cyan"}
BAD_WORDS = (
    "rejected",
    "regression",
    "invalid",
    "error",
    "denied",
    "verification_error",
    "no_significant_improvement",
    "refused",
    "unconfirmed",
    "not confirmed",
    "remain:",
)


def outcome_style(text: str) -> str | None:
    body = text.strip()
    for mark, style in MARK_STYLES.items():
        if body.startswith(mark):
            return style
    lowered = body.lower()
    if "inconclusive" in lowered or "partial" in lowered:
        return "yellow"
    if any(word in lowered for word in BAD_WORDS):
        return "red"
    if "accepted" in lowered or "verified: true" in lowered or "succeeded" in lowered:
        return "green"
    return None


def title_style(title: str) -> str:
    if title.startswith("HOST"):
        return "bold green"
    if title.startswith("SCRIPTED"):
        return "bold yellow"
    if title.startswith(("RECORDED", "HISTORICAL")):
        return "bold blue"
    return "bold cyan"


class Reporter:
    """Progressive output in rich, plain or JSONL mode."""

    def __init__(
        self,
        mode: str,
        *,
        out: IO[str] | None = None,
        err: IO[str] | None = None,
        model_tag: str = "MODEL",
        queue_size: int = 4096,
    ) -> None:
        self.mode = mode
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.model_tag = model_tag
        self.started = time.monotonic()
        self.dropped = 0
        self._count_lock = threading.Lock()
        self.rendered = 0
        self._queue: queue.Queue[tuple[float, str, dict[str, Any]] | None] = queue.Queue(queue_size)
        self._measured: set[str] = set()
        # Docker environments this run created (journal id == container label value).
        self.environments: dict[str, str] = {}
        self._closed = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._console: Any = None
        self._live: Any = None
        self._activity: Any = None
        if mode == "rich":
            from rich.console import Console

            self._console = Console(file=self.out, highlight=False)

    # Observer interface (event-loop thread). Never blocks and never raises.
    def observe(self, journal: str, record: dict[str, Any]) -> None:
        try:
            if record.get("event") == "lifecycle":
                self.environments[journal] = str(record.get("status"))
            self._queue.put_nowait((time.monotonic() - self.started, journal, sanitize(record)))
        except queue.Full:
            self._missed()
        except Exception:
            pass

    def _missed(self) -> None:
        with self._count_lock:
            self.dropped += 1

    def __enter__(self) -> Reporter:
        if self.mode == "rich":
            from rich.live import Live

            self._activity = _Activity(self.started)
            self._live = Live(
                self._activity, console=self._console, refresh_per_second=8, transient=True
            )
            self._live.start()
        self._thread = threading.Thread(target=self._drain, name="perfpilot-render", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self, timeout: float = 5.0) -> None:
        """Stop rendering once; count every event that was not displayed. Idempotent."""
        if self._closed:
            return
        self._closed = True
        if self._thread is not None:
            deadline = time.monotonic() + timeout
            try:
                self._queue.put(None, timeout=timeout)
            except queue.Full:
                pass
            self._thread.join(max(0.0, deadline - time.monotonic()))
            if self._thread.is_alive():
                # A stalled terminal must not delay exit or print after the summary.
                self._stop.set()
            self._thread = None
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                self._missed()
        if self._live is not None:
            self._live.stop()
            self._live = None
        if self.dropped:
            self.note(
                f"{self.dropped} display event(s) not shown; the persisted journal is complete"
            )

    def _drain(self) -> None:
        while True:
            item = self._queue.get()
            if item is None or self._stop.is_set():
                if item is not None:
                    self._missed()
                return
            try:
                self._render(*item)
                self.rendered += 1
            except Exception:
                pass

    def _render(self, elapsed: float, journal: str, event: dict[str, Any]) -> None:
        kind = event["event"]
        if kind == "measurement_started":
            self._measured.add(journal)
        if self.mode == "json":
            self._json(
                {
                    "type": "event",
                    "source": source_of(kind),
                    "elapsed_seconds": round(elapsed, 3),
                    "event": event,
                }
            )
            return
        tag, text = describe(event, self.model_tag)
        if self._activity is not None:
            if kind == "stage_started" or (
                kind == "command_stage" and event.get("status") == "started"
            ):
                self._activity.set(f"{event.get('stage')} running")
            elif kind == "measurement_started":
                self._activity.set(f"Docker {event.get('mode')} run in progress")
            elif kind == "lifecycle" and event.get("status") == "starting":
                self._activity.set("starting Docker container")
            elif kind in ACTIVITY_END or kind == "command_stage":
                self._activity.set("working")
        if kind == "lifecycle" and event.get("status") != "failed":
            # Measurement runs already report start and completion; elsewhere show only
            # running/stopped. Every transition remains in the JSONL output and journals.
            if journal in self._measured or event.get("status") in {"starting", "stopping"}:
                return
        self.line(elapsed, tag, text)

    # Direct output helpers (main thread, outside the live phase or ordered by the caller).
    def line(self, elapsed: float | None, tag: str, text: str) -> None:
        stamp = clock(elapsed) if elapsed is not None else "        "
        if self.mode == "rich":
            styles = {
                "HOST": "bold green",
                "DOCKER": "cyan",
                "TOOL": "blue",
                "DENIED": "bold red",
                "MODEL": "magenta",
                "SCRIPTED": "yellow",
                "RECORDED": "dim",
            }
            from rich.text import Text

            message = Text()
            message.append(f"{stamp} ", style="dim")
            message.append(f"{tag:<8}", style=styles.get(tag, ""))
            message.append(f" {text}", style=outcome_style(text) or "")
            self._console.print(message)
        elif self.mode == "plain":
            print(f"{stamp} {tag:<8} {text}", file=self.out, flush=True)

    def note(self, text: str, *, style: str = "") -> None:
        if self.mode == "json":
            self._json({"type": "notice", "message": text})
        elif self.mode == "rich":
            self._console.print(text, style=style or None, markup=False, highlight=False)
        else:
            print(text, file=self.out, flush=True)

    def section(self, title: str, rows: list[str]) -> None:
        if self.mode == "json":
            return
        self.note(title, style=title_style(title))
        for row in rows:
            self.note("  " + row, style=outcome_style(row) or "")

    def _json(self, value: dict[str, Any]) -> None:
        print(
            json.dumps({"schema": SCHEMA, **value}, default=str, ensure_ascii=False),
            file=self.out,
            flush=True,
        )

    def result(self, command: str, code: int, payload: dict[str, Any]) -> None:
        if self.mode == "json":
            self._json({"type": "result", "command": command, "exit_code": code, "result": payload})

    def recorded(self, value: dict[str, Any]) -> None:
        self._json({"type": "recorded_event", "mode": "historical_replay", **value})


class _Activity:
    """Indeterminate spinner with real elapsed time; it never estimates progress."""

    def __init__(self, started: float) -> None:
        from rich.spinner import Spinner

        self.started = started
        self.label = "starting"
        self.since = time.monotonic()
        self.spinner = Spinner("dots", text="")

    def set(self, label: str) -> None:
        if label != self.label:
            self.label = label
            self.since = time.monotonic()

    def __rich__(self) -> Any:
        now = time.monotonic()
        self.spinner.update(
            text=(
                f"{self.label} · {now - self.since:.1f} s · total "
                f"{clock(now - self.started)} · progress not measurable"
            )
        )
        return self.spinner


def choose_mode(json_output: bool, plain: bool, stream: IO[str] | None = None) -> str:
    if json_output:
        return "json"
    target = stream or sys.stdout
    if plain or not getattr(target, "isatty", lambda: False)():
        return "plain"
    return "rich"
