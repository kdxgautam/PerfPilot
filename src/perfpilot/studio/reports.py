"""Completed local investigations for Studio (M22.1).

Reuses the M15 custom-run report collector (``cli.report._collect``), which re-checks patch
digests, verification identities, the final verdict and speedup, and reads every artifact
through a confined, symlink-refusing reader. This module only adds detail that already sits in
the same validated artifacts: timing samples, the profile's hotspots, the retrieval trace from
the event journal and changed functions parsed from each diff. There is no second evidence
store; history is discovered from the run directories each time.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from perfpilot.cli import report as custom_report
from perfpilot.cli.codes import Refused, UsageError
from perfpilot.studio import repositories

RUN_ID = re.compile(r"^[0-9a-f]{32}$")
DIGEST = re.compile(r"^[0-9a-f]{64}$")
MAX_LIST_BYTES = 4 * 1024**2
PERF_KEYS = ("samples", "warmup_samples", "completed_measurements", "mean", "median", "stdev",
             "minimum", "maximum", "cv", "reliable", "valid")  # fmt: skip


class ReportError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def _custom(root: Path, repo_id: str) -> Any:
    try:
        item = repositories.entry(repo_id, root)
    except repositories.UnknownRepository:
        raise ReportError("Unknown repository", 404) from None
    if item.kind != "custom":
        raise ReportError("Local investigation reports exist for custom repositories only", 404)
    return item


def _target(root: Path, artifacts: Path, repo_id: str) -> Any:
    from perfpilot.adapters.custom import CustomConfigError

    _custom(root, repo_id)
    try:
        return repositories.load_target(root, artifacts, repo_id)
    except (CustomConfigError, OSError):
        raise ReportError("Repository configuration is unavailable", 404) from None


def _workflow_summary(path: Path, run_id: str) -> dict[str, Any] | None:
    result = path / run_id / "result.json"
    events = path / run_id / "events.jsonl"
    for item in (path, path / run_id, result, events):
        if item.is_symlink():
            return None
    if not (result.is_file() and events.is_file()) or result.stat().st_size > MAX_LIST_BYTES:
        return None
    try:
        data = json.loads(result.read_bytes())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("run_id") != run_id or "attempts" not in data:
        return None
    if data.get("status") == "running":
        return None
    return {
        "run_id": run_id,
        "status": data.get("status"),
        "final_verdict": data.get("final_verdict"),
        "final_speedup": data.get("final_speedup"),
        "attempts": len(data.get("attempts") or []),
        "provider": data.get("provider"),
        "model": data.get("model"),
        "total_seconds": data.get("total_seconds"),
        "completed_at": result.stat().st_mtime,
    }


def runs(root: Path, artifacts: Path) -> list[dict[str, Any]]:
    """Completed workflow runs of every custom repository, newest first. Listing is cheap;
    the full validation runs when a report is opened."""
    found: list[dict[str, Any]] = []
    for item in repositories.entries(root):
        if item.kind != "custom":
            continue
        try:
            target = repositories.load_target(root, artifacts, item.id)
        except Exception:
            continue
        base = Path(target.spec.environment.artifact_dir)
        if base.is_symlink() or not base.is_dir():
            continue
        for child in base.iterdir():
            if RUN_ID.fullmatch(child.name) and not child.is_symlink() and child.is_dir():
                summary = _workflow_summary(child, child.name)
                if summary is not None:
                    found.append({"repository_id": item.id, "repository": target.spec.repository,
                                  "title": item.title, **summary})  # fmt: skip
    return sorted(found, key=lambda r: r["completed_at"], reverse=True)


def _perf(perf: Any) -> dict[str, Any] | None:
    if perf is None:
        return None
    data = perf.model_dump(mode="json")
    return {k: data.get(k) for k in PERF_KEYS}


def _tests(correctness: Any) -> dict[str, Any] | None:
    if correctness is None:
        return None
    return {k: getattr(correctness, k, None) for k in ("passed", "failed", "errors", "skipped",
                                                        "complete")}  # fmt: skip


def _verification(run: Any, relative: str) -> dict[str, Any]:
    _, check = run.verification(str(run.base / relative))
    comparison = check.comparison
    return {
        "artifact": relative,
        "verdict": comparison.verdict.value,
        "reasons": comparison.reasons[:5],
        "speedup": comparison.speedup,
        "runtime_reduction_percent": comparison.runtime_reduction_percent,
        "observed_speedup_band": list(comparison.observed_speedup_band or []) or None,
        "baseline": {
            "id": check.baseline.baseline_id,
            "valid": check.baseline.valid,
            "cache_hit": check.baseline.cache_hit,
            "performance": _perf(check.baseline.performance),
            "tests": _tests(check.baseline.correctness),
        },
        "candidate": {"performance": _perf(check.performance), "tests": _tests(check.correctness)},
        "minimum_speedup": check.policy.minimum_speedup,
    }


HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@\s*(.*)$")
DEF = re.compile(r"^[ +-]\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")


def changes(patch: str) -> list[dict[str, Any]]:
    """Files, line counts and the functions or classes each hunk touches (from the diff)."""
    files: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            current = {"path": line.split(" b/", 1)[-1], "added": 0, "removed": 0, "symbols": []}
            files.append(current)
        elif current is None:
            continue
        elif match := HUNK.match(line):
            if match.group(3):
                name = DEF.match(" " + match.group(3))
                if name and name.group(1) not in current["symbols"]:
                    current["symbols"].append(name.group(1))
        elif line.startswith("+") and not line.startswith("+++"):
            current["added"] += 1
        elif line.startswith("-") and not line.startswith("---"):
            current["removed"] += 1
        if current is not None and (name := DEF.match(line)):
            if name.group(1) not in current["symbols"]:
                current["symbols"].append(name.group(1))
    return files


def _hotspots(run: Any, base: Path, profile_id: str | None) -> list[dict[str, Any]]:
    if not profile_id or not RUN_ID.fullmatch(profile_id):
        return []
    for session in sorted(base.iterdir()):
        if not RUN_ID.fullmatch(session.name) or session.is_symlink():
            continue
        candidate = session / profile_id / "result.json"
        if (
            candidate.is_file()
            and not candidate.is_symlink()
            and not (session / profile_id).is_symlink()
        ):
            data = json.loads(run.read(PurePosixPath(session.name, profile_id, "result.json")))
            out = []
            for item in (data.get("hotspots") or [])[:12]:
                ident = (item.get("function") or {}).get("identity") or {}
                fn = item.get("function") or {}
                out.append({
                    "name": ident.get("name"),
                    "path": ident.get("repository_path") or ident.get("runtime_filename"),
                    "line": ident.get("line"),
                    "editable": ident.get("potentially_editable"),
                    "total_calls": fn.get("total_calls"),
                    "self_seconds": fn.get("self_seconds"),
                    "cumulative_seconds": fn.get("cumulative_seconds"),
                    "self_fraction": fn.get("self_time_fraction"),
                })  # fmt: skip
            return out
    return []


def _retrieval(events: list[dict[str, Any]]) -> dict[str, Any]:
    searches = [{"query": e.get("query", "")[:400], "status": e.get("status"),
                 "method": e.get("method"), "hits": e.get("hits")}
                for e in events if e.get("event") == "search"]  # fmt: skip
    reads, seen = [], set()
    for e in events:
        if e.get("event") == "tool" and e.get("tool") == "read_source":
            result = e.get("result") or {}
            key = (result.get("path"), result.get("line"))
            if key not in seen and result.get("path"):
                seen.add(key)
                reads.append(
                    {
                        "id": e.get("query"),
                        "path": result.get("path"),
                        "line": result.get("line"),
                        "characters": result.get("characters"),
                    }
                )
    tools: dict[str, int] = {}
    for e in events:
        if e.get("event") == "tool":
            tools[e.get("tool", "?")] = tools.get(e.get("tool", "?"), 0) + 1
    denied = [{"tool": e.get("tool"), "reason": e.get("reason")}
              for e in events if e.get("event") == "tool_denied"]  # fmt: skip
    return {"searches": searches, "source_reads": reads, "tool_counts": tools, "denied": denied}


def _accounting(run: Any, evidence: dict[str, Any]) -> dict[str, Any]:
    outcomes = evidence["accounting"]["authorization_outcomes"]
    out: dict[str, Any] = {
        "model_requests": evidence["accounting"]["model_requests"],
        "tokens": evidence["accounting"]["tokens"],
        "note": "LLM figures are adapter estimates recorded in the shared ledger. Unresolved "
        "SIE reservations are cumulative across runs and are not settlements.",
    }
    if outcomes:
        recorded = outcomes[0].get("accounting") or {}
        out.update(
            {
                k: recorded.get(k)
                for k in (
                    "llm_exposure_before_usd",
                    "llm_exposure_after_usd",
                    "llm_run_increase_usd",
                    "sie_exposure_before_usd",
                    "sie_exposure_after_usd",
                    "sie_unresolved_after",
                )
            }
        )
        consumed = PurePosixPath(
            "authorizations", f"{outcomes[0]['authorization_id']}.consumed.json"
        )
        try:
            record = json.loads(run.read(consumed, custom_report.MAX_OUTCOME_BYTES))
            before = record.get("pre_dispatch_sie_budget") or {}
            out["sie_unresolved_before"] = before.get("unknown_charges")
            out["sie_settled_before_usd"] = before.get("settled_usd")
        except Refused:
            pass
        if (
            out.get("sie_exposure_after_usd") is not None
            and out.get("sie_exposure_before_usd") is not None
        ):
            out["sie_run_increase_usd"] = round(
                out["sie_exposure_after_usd"] - out["sie_exposure_before_usd"], 9
            )
        if (
            out.get("sie_unresolved_before") is not None
            and out.get("sie_unresolved_after") is not None
        ):
            out["sie_unresolved_added"] = out["sie_unresolved_after"] - out["sie_unresolved_before"]
    return out


def build(root: Path, artifacts: Path, repo_id: str, run_id: str) -> dict[str, Any]:
    """The validated report for one completed run, as JSON for the Studio viewer."""
    if not RUN_ID.fullmatch(run_id or ""):
        raise ReportError("Invalid run id", 404)
    target = _target(root, artifacts, repo_id)
    try:
        evidence, accepted_patch = custom_report._collect(target, run_id)
    except UsageError as error:
        raise ReportError(str(error), 404) from None
    except Refused as error:
        raise ReportError(f"Run artifacts failed validation: {error}", 409) from None
    base = Path(target.spec.environment.artifact_dir)
    run = custom_report._Run(base)
    events_raw = run.read(PurePosixPath(run_id, run_id, "events.jsonl"))
    events = [json.loads(line) for line in events_raw.splitlines() if line.strip()]
    workflow = json.loads(run.read(PurePosixPath(run_id, run_id, "result.json")))
    final = evidence["final_verification"]
    verified = bool(evidence["host_verdict"]["independently_verified"])
    final_digest = final["patch_digest"] if final else None
    candidates = []
    for attempt in evidence["attempts"]:
        patch_text = None
        if attempt["patch_artifact"]:
            data = run.read(PurePosixPath(attempt["patch_artifact"]))
            if hashlib.sha256(data).hexdigest() != attempt["patch_digest"]:
                raise ReportError("Candidate patch digest mismatch", 409)
            patch_text = data.decode("utf-8", errors="replace")
        is_final = attempt["patch_digest"] == final_digest
        candidates.append({
            "attempt": attempt["attempt"],
            "hypothesis_id": attempt["hypothesis_id"],
            "patch_digest": attempt["patch_digest"],
            "host_verdict": attempt["host_verdict"],
            "reason": attempt["reason"],
            "speedup": attempt["speedup"],
            "patch": patch_text,
            "changes": changes(patch_text) if patch_text else [],
            "initial_verification": _verification(run, attempt["verification_artifact"])
            if attempt["verification_artifact"] else None,
            "independently_confirmed": verified and is_final,
            "selected": evidence["candidate_patch"]["patch_digest"] == attempt["patch_digest"],
            "downloadable": patch_text is not None,
        })  # fmt: skip
    confirmation = _verification(run, final["verification_artifact"]) if final else None
    evidence = custom_report._Sanitizer(target).value(evidence)
    summary = {
        "repository": target.spec.repository,
        "revision": target.spec.revision,
        "task": target.id,
        "status": workflow.get("status"),
        "host_verdict": evidence["host_verdict"]["verdict"],
        "stage": evidence["host_verdict"]["stage"],
        "independently_verified": verified,
        "confirmation_level": evidence["host_verdict"].get("confirmation_level"),
        "confirmed_speedup": evidence["host_verdict"]["speedup"] if verified else None,
        "runtime_reduction_percent": confirmation["runtime_reduction_percent"]
        if confirmation and verified else None,
        "tests": confirmation["candidate"]["tests"] if confirmation else None,
        "total_seconds": workflow.get("total_seconds"),
        "provider": workflow.get("provider"),
        "model": workflow.get("model"),
        "minimum_speedup": target.spec.policy.minimum_speedup,
    }  # fmt: skip
    return custom_report._Sanitizer(target).value({
        "schema_version": 1,
        "repository_id": repo_id,
        "run_id": run_id,
        "summary": summary,
        "investigation": {
            "authority": "model_generated_not_authoritative",
            "findings": evidence["model_findings"]["investigation"],
            "hotspots": _hotspots(run, base, workflow.get("profile_id")),
            "retrieval": _retrieval(events),
            "selections": [{"hypothesis": e.get("hypothesis"), "attempt": e.get("attempt"),
                            "reason": e.get("reason")}
                           for e in events if e.get("event") == "hypothesis_selected"],  # fmt: skip
        },
        "candidates": candidates,
        "confirmation": confirmation,
        "differential": evidence.get("differential"),
        "accounting": _accounting(run, evidence),
        "workflow": {k: evidence["workflow"][k] for k in ("tool_calls", "denied_operations",
                     "error_type", "error_message", "exit_classification")},  # fmt: skip
        "limitations": evidence["limitations"],
        "accepted_patch_available": accepted_patch is not None and verified,
        "sources": evidence["sources"],
    })  # fmt: skip


def patch_bytes(
    root: Path, artifacts: Path, repo_id: str, run_id: str, digest: str
) -> tuple[bytes, bool]:
    """One candidate's exact patch, re-read and digest-checked. The flag is True only for the
    candidate that passed independent confirmation."""
    if not RUN_ID.fullmatch(run_id or "") or not DIGEST.fullmatch(digest or ""):
        raise ReportError("Invalid run id or patch digest", 404)
    target = _target(root, artifacts, repo_id)
    try:
        evidence, _ = custom_report._collect(target, run_id)
    except UsageError as error:
        raise ReportError(str(error), 404) from None
    except Refused as error:
        raise ReportError(f"Run artifacts failed validation: {error}", 409) from None
    attempt = next((a for a in evidence["attempts"] if a["patch_digest"] == digest), None)
    if attempt is None or not attempt["patch_artifact"]:
        raise ReportError("No candidate patch with this digest in this run", 404)
    data = custom_report._Run(Path(target.spec.environment.artifact_dir)).read(
        PurePosixPath(attempt["patch_artifact"])
    )
    if hashlib.sha256(data).hexdigest() != digest:
        raise ReportError("Patch digest mismatch", 409)
    final = evidence["final_verification"]
    verified = bool(
        evidence["host_verdict"]["independently_verified"]
        and final
        and final["patch_digest"] == digest
    )
    return data, verified


def markdown(root: Path, artifacts: Path, repo_id: str, run_id: str) -> str:
    """The existing generated engineering report (``perfpilot repo report``), in memory."""
    if not RUN_ID.fullmatch(run_id or ""):
        raise ReportError("Invalid run id", 404)
    target = _target(root, artifacts, repo_id)
    try:
        evidence, _ = custom_report._collect(target, run_id)
    except UsageError as error:
        raise ReportError(str(error), 404) from None
    except Refused as error:
        raise ReportError(f"Run artifacts failed validation: {error}", 409) from None
    return custom_report._markdown(custom_report._Sanitizer(target).value(evidence))
