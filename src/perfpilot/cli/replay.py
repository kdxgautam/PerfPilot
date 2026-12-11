"""Recorded playback of validated bundle runs. Imports no Docker, provider or SIE code."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from perfpilot.cli.codes import ExitCode, UsageError
from perfpilot.cli.output import Reporter, clock, describe, sanitize


class EvidenceInvalid(Exception):
    pass


def open_bundle(path: Path) -> Any:
    from perfpilot.api.app import Bundle

    try:
        return Bundle(path)
    except (OSError, ValueError, KeyError) as error:
        raise EvidenceInvalid(f"Evidence bundle {path} is missing or invalid") from error


def read(bundle: Any, name: str) -> dict[str, Any]:
    from fastapi import HTTPException

    try:
        value: dict[str, Any] = bundle.read(name)
        return value
    except HTTPException as error:
        raise EvidenceInvalid(f"Bundle entry {name} failed manifest validation") from error


def select(bundle: Any, run_id: str | None, task: str | None) -> dict[str, str]:
    rows: list[dict[str, str]] = bundle.manifest["runs"]
    # Live demonstrations are separate from the three-case evaluation: select them by run id
    # only, so `--task` keeps meaning the evaluation run of that task.
    demonstrations: list[dict[str, str]] = bundle.manifest.get("demonstrations", [])
    matches = [r for r in rows if (run_id and r["id"] == run_id) or (task and r["task"] == task)]
    matches += [r for r in demonstrations if run_id and r["id"] == run_id]
    if len(matches) != 1:
        known = ", ".join(f"{r['id']} ({r['task']})" for r in rows)
        extra = ", ".join(f"{r['id']} ({r['task']}, demonstration)" for r in demonstrations)
        raise UsageError(
            f"No unique recorded run matches; recorded runs: {known}"
            + (f"; demonstrations (by --run-id only): {extra}" if extra else "")
        )
    return matches[0]


def timestamp(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def summary_rows(record: dict[str, Any]) -> tuple[list[str], list[str]]:
    outcome = record.get("outcome") or {}
    findings = record.get("findings") or {}
    model_rows = [f"authority: {record.get('findings_authority')}"]
    if findings:
        model_rows.append(f"bottleneck: {str(findings.get('bottleneck'))[:300]}")
        model_rows += [
            f"{h.get('id')}: {str(h.get('mechanism'))[:200]}"
            for h in findings.get("hypotheses", [])
        ]
    host_rows = [
        f"environment: {record.get('environment_label')} · "
        f"revision {str(record.get('revision'))[:12]}",
        f"workflow status: {record.get('workflow_status')} · recorded duration "
        f"{record.get('duration_seconds'):.1f} s",
        f"independently verified: {outcome.get('verified')} · speedup {outcome.get('speedup')}",
        f"baseline: {outcome.get('baseline_correctness_passes')} tests passed · median "
        f"{outcome.get('baseline_median_seconds')} s · CV {outcome.get('baseline_cv')}",
    ]
    for candidate in record.get("candidates") or []:
        row = f"candidate {candidate.get('id')}: {candidate.get('verdict')}"
        if candidate.get("speedup"):
            row += f" · initial {candidate['speedup']:.4f}×"
        final = candidate.get("final")
        if final:
            band = final["comparison"].get("observed_speedup_band")
            row += (
                f" · independent confirmation {final['verdict']} "
                f"{final['comparison'].get('speedup'):.4f}× band {band} · "
                f"{(final.get('correctness') or {}).get('passed')} tests passed"
            )
        host_rows.append(row)
    if outcome.get("observed_speedup_band"):
        host_rows.append(f"observed speedup band: {outcome['observed_speedup_band']}")
    return model_rows, host_rows


def replay(
    reporter: Reporter,
    *,
    bundle_path: Path,
    run_id: str | None,
    task: str | None,
    speed: float,
    instant: bool,
    max_gap: float | None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    bundle = open_bundle(bundle_path)
    chosen = select(bundle, run_id, task)
    record = read(bundle, f"runs/{chosen['id']}.json")
    events = record.get("events") or []
    times = [timestamp(e.get("at")) for e in events]
    origin = next((t for t in times if t is not None), None)
    recorded_date = origin.date().isoformat() if origin else "unknown date"
    pacing = "instant" if instant else f"{speed:g}× recorded pace"
    if max_gap is not None and not instant:
        pacing += f", waits capped at {max_gap:g} s"
    reporter.note(
        f"HISTORICAL REPLAY — recorded {recorded_date}; {record.get('task')} run {chosen['id']}. "
        "No Docker, retrieval provider or inference is started.",
        style="bold blue",
    )
    reporter.note(
        f"Playback: {pacing}. 'rec' is the original offset from the first recorded event; "
        "the left column is playback time. Recorded journals predate stage-start events; "
        "no missing events are reconstructed.",
        style="dim",
    )
    started = time.monotonic()
    previous: datetime | None = None
    for raw, at in zip(events, times, strict=True):
        compressed = False
        if not instant and at is not None and previous is not None:
            wait = max(0.0, (at - previous).total_seconds()) / speed
            if max_gap is not None and wait > max_gap:
                wait, compressed = max_gap, True
            if wait:
                sleep(wait)
        previous = at or previous
        event = sanitize(raw)
        offset = (at - origin).total_seconds() if at is not None and origin is not None else None
        playback = time.monotonic() - started
        if reporter.mode == "json":
            reporter.recorded(
                {
                    "run_id": chosen["id"],
                    "task": chosen["task"],
                    "recorded_at": raw.get("at"),
                    "recorded_offset_seconds": round(offset, 6) if offset is not None else None,
                    "playback_elapsed_seconds": round(playback, 3),
                    "gap_compressed": compressed,
                    "event": event,
                }
            )
            continue
        tag, text = describe(event, "MODEL")
        stamp = f"rec {clock(offset)}" if offset is not None else "rec  unknown"
        at_text = at.strftime("%H:%M:%S") if at else "--:--:--"
        reporter.line(
            playback,
            tag,
            f"[{stamp} @ {at_text}Z] {text}" + (" (gap compressed)" if compressed else ""),
        )
    model_rows, host_rows = summary_rows(record)
    reporter.section(
        "RECORDED MODEL FINDINGS (model-generated; references host-validated)", model_rows
    )
    reporter.section("RECORDED HOST VERDICT", host_rows)
    reporter.result(
        "replay",
        ExitCode.OK,
        {
            "mode": "historical_replay",
            "run_id": chosen["id"],
            "task": chosen["task"],
            "events": len(events),
            "recorded_duration_seconds": record.get("duration_seconds"),
            "playback_seconds": round(time.monotonic() - started, 3),
            "outcome": record.get("outcome"),
            "findings_authority": record.get("findings_authority"),
        },
    )
    return ExitCode.OK
