"""Standalone, reviewable evidence report for one completed custom-repository run (M15).

The report is built only from persisted run artifacts under the task's artifact directory.
It re-checks the same identities as ``evaluation.import_run`` (patch digests, verification
identity, final verdict and speedup) but resolves every reference inside the artifact
directory, refuses symlinks and never writes host absolute paths, environment values or
credentials. Host verdicts are authoritative; model findings are labelled as model output.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError

from perfpilot.adapters.custom import CustomTarget
from perfpilot.cli.codes import Refused, UsageError, workflow_exit
from perfpilot.differential.gate import (
    DIFFERENTIAL_ARTIFACT_NAME,
    MAX_DIFFERENTIAL_ARTIFACT_BYTES,
    evaluate_differential_gate,
)
from perfpilot.schemas.benchmarking import Verdict, VerificationResult
from perfpilot.schemas.differential import DifferentialGateDecision
from perfpilot.schemas.optimization import Attempt, WorkflowResult

RUN_ID = re.compile(r"[0-9a-f]{32}")
ARTIFACT_NAMES = {"result.json", "patch.diff"}
MAX_ARTIFACT_BYTES = 64 * 1024**2
MAX_OUTCOME_BYTES = 256 * 1024
SENSITIVE_NAME = re.compile(r"(?i)(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)")
KEY_PATTERN = re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{30,})")
# Remaining host locations outside the known roots; container paths such as /workspace stay.
HOST_PATH = re.compile(
    r"(?<![\w.~>-])/(?:home|Users|tmp|var|private|root|mnt|media|srv)/[^\s\"'`)]*"
)
LIMITATIONS = [
    "Single workflow run: the numbers come from one baseline and one candidate measurement "
    "series, not repeated independent runs.",
    "One machine: timings were taken on the host that ran the workflow and may not transfer "
    "to other hardware, load or Python builds.",
    "The workload is operator-written: the speedup is measured only on that workload and the "
    "configured pytest selections, which may not represent real usage or full coverage.",
    "PerfPilot never applied the candidate patch to the operator's repository; review and "
    "apply it separately.",
]


class _Sanitizer:
    """Replace host paths, environment values and credential-like strings in report text."""

    def __init__(self, target: CustomTarget) -> None:
        artifact_dir = target.spec.environment.artifact_dir
        secrets = [v for v in target.spec.environment.environment.values() if len(v) >= 4]
        secrets += [v for k, v in os.environ.items() if SENSITIVE_NAME.search(k) and len(v) >= 8]
        self.secrets = sorted(set(secrets), key=len, reverse=True)
        paths: dict[str, str] = {}
        for path in (artifact_dir.absolute(), artifact_dir.resolve()):
            paths[str(path)] = "<artifact_dir>"
            if artifact_dir.parent.name == "custom":
                paths[str(path.parents[1])] = "<artifact_root>"
        for path in (target.config_path.absolute().parent, target.config_path.resolve().parent):
            paths[str(path)] = "<config_dir>"
        paths[str(Path.home())] = "~"
        self.paths = sorted(paths.items(), key=lambda item: len(item[0]), reverse=True)

    def text(self, value: str) -> str:
        for secret in self.secrets:
            value = value.replace(secret, "[REDACTED]")
        for prefix, label in self.paths:
            if prefix not in ("", "/"):
                value = value.replace(prefix, label)
        return HOST_PATH.sub("<host-path>", KEY_PATTERN.sub("[REDACTED]", value))

    def value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.text(str(k)): self.value(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.value(v) for v in value]
        return value


class _Run:
    """Confined reader for one run's artifacts; records the digest of everything it reads."""

    def __init__(self, artifact_dir: Path) -> None:
        self.base = artifact_dir
        self.roots = [artifact_dir.absolute(), artifact_dir.resolve()]
        self.sources: dict[str, str] = {}

    def read(self, relative: PurePosixPath, limit: int = MAX_ARTIFACT_BYTES) -> bytes:
        current = self.base
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise Refused(f"Run artifact {relative} traverses a symlink")
        try:
            fd = os.open(current, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            raise Refused(f"Run artifact {relative} is missing; the run is incomplete") from None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise Refused(f"Run artifact {relative} must be a regular file within limits")
            data = stream.read(limit + 1)
        self.sources[str(relative)] = hashlib.sha256(data).hexdigest()
        return data

    def reference(self, recorded: str) -> PurePosixPath:
        """Map a recorded absolute artifact path onto ``<id>/<id>/<name>`` in this directory."""
        path = Path(recorded)
        for root in self.roots:
            if path.is_relative_to(root):
                parts = path.relative_to(root).parts
                break
        else:
            raise Refused("Run references an artifact outside its artifact directory")
        if (
            len(parts) != 3
            or not all(RUN_ID.fullmatch(p) for p in parts[:2])
            or parts[2] not in ARTIFACT_NAMES
        ):
            raise Refused("Run references an artifact with an unexpected layout")
        return PurePosixPath(*parts)

    def verification(self, recorded: str) -> tuple[str, VerificationResult]:
        relative = self.reference(recorded)
        try:
            return str(relative), VerificationResult.model_validate_json(self.read(relative))
        except ValidationError:
            raise Refused(f"Verification report {relative} is invalid") from None


def _measurement(check: VerificationResult) -> dict[str, Any]:
    base = check.baseline.performance
    perf = check.performance
    tests = check.correctness
    band = check.comparison.observed_speedup_band
    return {
        "host_verdict": check.comparison.verdict.value,
        "host_reasons": check.comparison.reasons[:5],
        "speedup": check.comparison.speedup,
        "observed_speedup_band": list(band) if band else None,
        "tests_passed": tests.passed if tests else None,
        "tests_failed": tests.failed if tests else None,
        "test_errors": tests.errors if tests else None,
        "baseline_valid": check.baseline.valid,
        "baseline_tests_passed": check.baseline.correctness.passed,
        "baseline_median_seconds": base.median if base else None,
        "baseline_cv": base.cv if base else None,
        "candidate_median_seconds": perf.median if perf else None,
        "candidate_cv": perf.cv if perf else None,
    }


def _independently_verified(final: VerificationResult | None, workflow: WorkflowResult) -> bool:
    """The same success criteria as ``evaluation.import_run``."""
    if not (
        final
        and final.comparison.verdict == Verdict.ACCEPTED
        and final.baseline.valid
        and final.correctness is not None
        and final.correctness.complete
        and final.correctness.failed == 0
        and final.correctness.errors == 0
        and final.performance is not None
        and final.performance.reliable
        and final.baseline.performance is not None
        and final.baseline.performance.reliable
        and workflow.attempts
        and final.patch_digest == workflow.attempts[-1].patch_digest
    ):
        return False
    return all(
        run.overhead.cleanup_confirmed
        for collection in (
            final.baseline.correctness.runs,
            final.baseline.performance.runs,
            final.correctness.runs,
            final.performance.runs,
        )
        for run in collection
    )


def _check_manifest(path: Path, target: CustomTarget) -> None:
    """A run's live authorization must bind the same config and spec as the target."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_OUTCOME_BYTES:
        raise Refused("The run's authorization manifest is missing")
    try:
        manifest = json.loads(path.read_bytes())
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise Refused("The run's authorization manifest is not valid JSON") from None
    expected = {"config_sha256": target.config_sha256, "spec_sha256": target.spec_sha256}
    changed = sorted(k for k, v in expected.items() if manifest.get(k) != v)
    if changed:
        raise Refused("The run was authorized for a different configuration: " + ", ".join(changed))


def _outcomes(
    artifact_dir: Path, run_id: str, run: _Run, target: CustomTarget
) -> list[dict[str, Any]]:
    """Live authorization outcomes recorded for this run, from the task or artifact root."""
    locations = [(artifact_dir / "authorizations", PurePosixPath("authorizations"))]
    if artifact_dir.parent.name == "custom":
        locations.append(
            (artifact_dir.parents[1] / "authorizations", PurePosixPath("../../authorizations"))
        )
    found = []
    for directory, label in locations:
        if directory.is_symlink() or not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.outcome.json")):
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_OUTCOME_BYTES:
                continue
            try:
                data = json.loads(path.read_bytes())
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(data, dict) or data.get("run_id") != run_id:
                continue
            run.sources[str(label / path.name)] = hashlib.sha256(path.read_bytes()).hexdigest()
            _check_manifest(
                path.with_name(path.name.removesuffix(".outcome.json") + ".json"), target
            )
            found.append(
                {
                    "authorization_id": path.name.removesuffix(".outcome.json"),
                    "status": data.get("status"),
                    "final_verdict": data.get("final_verdict"),
                    "accounting": data.get("accounting"),
                }
            )
    return found


def _select_patch(
    attempts: list[dict[str, Any]], final: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The independently confirmed candidate, else the best host-measured candidate."""
    patched = [a for a in attempts if a["patch_artifact"]]
    if final is not None:
        matching = [a for a in patched if a["patch_digest"] == final["patch_digest"]]
        return matching[-1] if matching else None
    measured = [a for a in patched if a["verification_artifact"]]
    if not measured:
        return None
    return max(
        reversed(measured),
        key=lambda a: (
            getattr(a["host_verdict"], "value", a["host_verdict"]) == "accepted",
            a["speedup"] if a["speedup"] is not None else -math.inf,
        ),
    )


def _collect(target: CustomTarget, run_id: str) -> tuple[dict[str, Any], bytes | None]:
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise UsageError("Run id must be a 32-character lowercase hexadecimal identifier")
    artifact_dir = target.spec.environment.artifact_dir
    run_dir = artifact_dir / run_id
    if artifact_dir.is_symlink() or run_dir.is_symlink():
        raise Refused("The artifact directory and run directory must not be symlinks")
    if not run_dir.is_dir():
        raise UsageError(f"No run {run_id} for custom task {target.id}")
    run = _Run(artifact_dir)
    try:
        workflow = WorkflowResult.model_validate_json(
            run.read(PurePosixPath(run_id, run_id, "result.json"))
        )
    except ValidationError:
        raise Refused(f"Run {run_id} has an invalid workflow result") from None
    if workflow.run_id != run_id or workflow.status == "running":
        raise Refused(f"Run {run_id} is incomplete or does not match its directory")
    events_path = PurePosixPath(run_id, run_id, "events.jsonl")
    events: list[dict[str, Any]] = []
    events_file = artifact_dir / str(events_path)
    if events_file.exists() or events_file.is_symlink():
        try:
            events = [json.loads(line) for line in run.read(events_path).splitlines() if line]
        except json.JSONDecodeError:
            raise Refused(f"Run {run_id} has a corrupt event journal") from None

    attempts: list[dict[str, Any]] = []
    for number, attempt in enumerate(workflow.attempts, 1):
        attempts.append(_attempt(number, attempt, run, target))
    final: dict[str, Any] | None = None
    final_check: VerificationResult | None = None
    if workflow.final_verification_artifact:
        relative, final_check = run.verification(workflow.final_verification_artifact)
        _check_identity(final_check, target)
        if workflow.final_verdict != final_check.comparison.verdict.value:
            raise Refused("Final verdict does not match its verification report")
        if not math.isclose(
            workflow.final_speedup or 0, final_check.comparison.speedup or 0, rel_tol=1e-12
        ):
            raise Refused("Final speedup does not match its verification report")
        final = {
            "stage": "independent_confirmation",
            "patch_digest": final_check.patch_digest,
            "verification_artifact": relative,
            **_measurement(final_check),
        }
    if workflow.selected_patch is not None and (
        final is None
        or hashlib.sha256(workflow.selected_patch.encode()).hexdigest() != final["patch_digest"]
    ):
        raise Refused("Selected patch does not match the final verification")
    if final is not None and final["host_verdict"] == "accepted" and not workflow.selected_patch:
        raise Refused("Accepted run is missing its selected patch")

    verified = _independently_verified(final_check, workflow)
    measured_attempts = [a for a in attempts if a["verification_artifact"]]
    if final is not None:
        verdict, stage = final["host_verdict"], "independent_confirmation"
    elif measured_attempts:
        verdict, stage = measured_attempts[-1]["host_verdict"], "initial_only"
    elif attempts:
        verdict, stage = attempts[-1]["host_verdict"], "not_measured"
    else:
        verdict, stage = None, "no_candidate"

    stored_diff: DifferentialGateDecision | None = None
    diff_path = PurePosixPath(run_id, run_id, DIFFERENTIAL_ARTIFACT_NAME)
    diff_file = artifact_dir / str(diff_path)
    if diff_file.exists() or diff_file.is_symlink():
        try:
            stored_diff = DifferentialGateDecision.model_validate_json(
                run.read(diff_path, limit=MAX_DIFFERENTIAL_ARTIFACT_BYTES)
            )
        except ValidationError:
            raise Refused(
                f"Run {run_id} has an invalid differential verification artifact"
            ) from None
    if (
        stored_diff is not None
        and final is not None
        and stored_diff.patch_digest is not None
        and stored_diff.patch_digest != final["patch_digest"]
    ):
        raise Refused("Differential verification artifact does not match the final patch digest")
    diff_policy = target.config.verification.differential_policy
    diff_gate = evaluate_differential_gate(
        host_verified=verified,
        host_verdict=verdict,
        policy=diff_policy,
        verdict=stored_diff.differential if stored_diff else None,
        patch_digest=final["patch_digest"] if final else None,
        is_post_hoc_audit=stored_diff.is_post_hoc_audit if stored_diff else False,
    )
    if diff_policy == "required" and verified and not diff_gate.export_allowed:
        verified = False
        verdict = diff_gate.effective_verdict

    chosen = _select_patch(attempts, final)
    patch: bytes | None = None
    if chosen is not None:
        patch = run.read(PurePosixPath(chosen["patch_artifact"]))
        if workflow.selected_patch is not None and patch != workflow.selected_patch.encode():
            raise Refused("Selected patch does not match its candidate artifact")

    usage = workflow.llm_usage
    tokens: dict[str, int] = {}
    for record in usage:
        for key, value in record.items():
            tokens[key] = tokens.get(key, 0) + value
    outcomes = _outcomes(artifact_dir, run_id, run, target)
    for outcome in outcomes:
        if outcome["status"] != workflow.status:
            raise Refused("Authorization outcome does not match the run status")
    exit_code = workflow_exit(
        workflow.status,
        workflow.final_verdict,
        [a.verdict for a in workflow.attempts],
        workflow.error_type is not None,
    )
    evidence: dict[str, Any] = {
        "version": 1,
        "kind": "perfpilot_custom_run_report",
        "task": {
            "id": target.id,
            "repository": target.spec.repository,
            "revision": target.spec.revision,
            "image_reference": target.image_reference,
            "image_id": target.image_id,
            "config_sha256": target.config_sha256,
            "workload_sha256": target.workload_sha256,
            "spec_sha256": target.spec_sha256,
            "minimum_speedup": target.spec.policy.minimum_speedup,
        },
        "workflow": {
            "run_id": run_id,
            "status": workflow.status,
            "termination_reason": workflow.status,
            "exit_classification": exit_code.name.lower(),
            "error_type": workflow.error_type,
            "error_message": workflow.error_message,
            "provider": workflow.provider,
            "model": workflow.model,
            "total_seconds": workflow.total_seconds,
            "baseline_id": workflow.baseline_id,
            "profile_id": workflow.profile_id,
            "index_id": workflow.index_id,
            "tool_calls": sum(e.get("event") == "tool" for e in events),
            "denied_operations": sum(
                e.get("event") in ("tool_denied", "candidate_denied") for e in events
            ),
        },
        "host_verdict": {
            "authority": "host_measured_authoritative",
            "verdict": verdict,
            "stage": stage,
            "independently_verified": verified,
            "speedup": final["speedup"] if final else None,
            "confirmation_level": diff_gate.confirmation_level,
            "differential_policy": diff_gate.policy,
            "export_allowed": diff_gate.export_allowed,
        },
        "differential": (
            diff_gate.model_dump(mode="json")
            if (stored_diff is not None or diff_policy != "off")
            else None
        ),
        "attempts": attempts,
        "final_verification": final,
        "model_findings": {
            "authority": "model_generated_not_authoritative",
            "investigation": workflow.investigation.model_dump(mode="json")
            if workflow.investigation
            else None,
        },
        "accounting": {
            "model_requests": len(usage),
            "tokens": tokens,
            "llm_budget": workflow.llm_budget,
            "sie_budget": workflow.sie_budget,
            "authorization_outcomes": outcomes,
        },
        "candidate_patch": {
            "file": "candidate.patch" if patch is not None else None,
            "attempt": chosen["attempt"] if chosen else None,
            "patch_digest": chosen["patch_digest"] if chosen else None,
            "host_verdict": (final or chosen or {}).get("host_verdict") if chosen else None,
            "selection": (
                None
                if chosen is None
                else "independent_confirmation"
                if final is not None
                else "best_initial_measurement"
            ),
            "applied_to_repository": False,
        },
        "limitations": LIMITATIONS,
        "sources": dict(sorted(run.sources.items())),
    }
    return evidence, patch


def _check_identity(check: VerificationResult, target: CustomTarget) -> None:
    if check.baseline.benchmark_id != target.spec.benchmark_id:
        raise Refused("Verification report belongs to a different task")
    if check.policy.minimum_speedup != target.spec.policy.minimum_speedup:
        raise Refused("Verification used a different acceptance threshold than the config")


def _attempt(number: int, attempt: Attempt, run: _Run, target: CustomTarget) -> dict[str, Any]:
    item: dict[str, Any] = {
        "attempt": number,
        "hypothesis_id": attempt.hypothesis_id,
        "patch_digest": attempt.patch_digest,
        "host_verdict": attempt.verdict,
        "stage": "initial",
        "reason": attempt.reason[:1000],
        "speedup": attempt.speedup,
        "patch_artifact": None,
        "verification_artifact": None,
    }
    if attempt.patch_artifact:
        relative = run.reference(attempt.patch_artifact)
        if hashlib.sha256(run.read(relative)).hexdigest() != attempt.patch_digest:
            raise Refused(f"Candidate {number} patch digest mismatch")
        item["patch_artifact"] = str(relative)
    if attempt.verification_artifact:
        relative_report, check = run.verification(attempt.verification_artifact)
        _check_identity(check, target)
        if check.patch_digest != attempt.patch_digest:
            raise Refused(f"Candidate {number} verification identity mismatch")
        if check.comparison.verdict.value != attempt.verdict:
            raise Refused(f"Candidate {number} verification verdict mismatch")
        item["verification_artifact"] = relative_report
        item.update(_measurement(check))
    return item


def _num(value: Any, kind: str = "") -> str:
    if value is None:
        return "n/a"
    if kind == "x":
        return f"{value:.3f}×"
    if kind == "s":
        return f"{value:.6g} s"
    if kind == "%":
        return f"{value * 100:.2f}%"
    return str(value)


def _line(value: Any) -> str:
    return " ".join(str(value).split())


def _measurement_lines(item: dict[str, Any]) -> list[str]:
    band = item.get("observed_speedup_band")
    return [
        f"- Host verdict (authoritative): **{item['host_verdict']}**",
        f"- Speedup: {_num(item.get('speedup'), 'x')}; observed band: "
        + (f"{band[0]:.3f}×–{band[1]:.3f}×" if band else "n/a"),
        f"- Tests: {_num(item.get('tests_passed'))} passed, {_num(item.get('tests_failed'))} "
        f"failed, {_num(item.get('test_errors'))} errors",
        f"- Baseline median {_num(item.get('baseline_median_seconds'), 's')} "
        f"(CV {_num(item.get('baseline_cv'), '%')}); candidate median "
        f"{_num(item.get('candidate_median_seconds'), 's')} "
        f"(CV {_num(item.get('candidate_cv'), '%')})",
    ]


def _markdown(evidence: dict[str, Any]) -> str:
    task, flow, host = evidence["task"], evidence["workflow"], evidence["host_verdict"]
    out = [
        f"# PerfPilot run report: {task['id']}",
        "",
        f"Run `{flow['run_id']}`. Generated from persisted run artifacts; "
        "see `evidence.json` for source digests.",
        "",
        "## Repository",
        "",
        f"- Repository: {task['repository']}",
        f"- Revision: `{task['revision']}`",
        f"- Image: {task['image_reference']} (`{task['image_id']}`)",
        f"- Config sha256: `{task['config_sha256']}`",
        f"- Workload sha256: `{task['workload_sha256']}`",
        f"- Spec sha256: `{task['spec_sha256']}`",
        f"- Minimum accepted speedup: {task['minimum_speedup']}×",
        "",
        "## Host verdict (authoritative)",
        "",
        f"- Verdict: **{host['verdict'] or 'none (no candidate)'}** ({host['stage']})",
        f"- Independently verified: {'yes' if host['independently_verified'] else 'no'}",
        f"- Verification level: "
        f"{host.get('confirmation_level', 'test_confirmed' if host['independently_verified'] else 'not_confirmed')}",  # noqa: E501
        f"- Workflow status / termination reason: `{flow['status']}` "
        f"(exit classification: {flow['exit_classification']})",
    ]
    if flow["error_type"]:
        out.append(f"- Workflow error: {flow['error_type']}: {_line(flow['error_message'])}")
    if not host["independently_verified"]:
        out.append("- No speedup is claimed: no candidate passed independent host confirmation.")
    final = evidence["final_verification"]
    if final:
        out += ["", "### Independent confirmation", "", *_measurement_lines(final)]
    diff = evidence.get("differential")
    if diff is not None:
        source_label = (
            "post-hoc audit (separate from historical host verdict)"
            if diff.get("is_post_hoc_audit")
            else "in-run verification gate"
        )
        out += [
            "",
            "## Differential verification",
            "",
            f"- Policy: `{diff['policy']}`",
            f"- Effective verdict: **{diff['effective_verdict']}**",
            f"- Export allowed: {'yes' if diff['export_allowed'] else 'no'}",
            f"- Confirmation level: `{diff['confirmation_level']}`",
            f"- Provenance: {source_label}",
            f"- Reason: {_line(diff['reason'])}",
        ]
        dv = diff.get("differential")
        if dv is not None:
            out += [
                f"- Differential status: **{dv['status']}**",
                f"- Seed: `{dv['seed']}`",
                f"- Corpus sha256: `{dv['corpus_sha256']}`",
                f"- Cases compared: {dv['cases_compared']} / {dv['cases_total']}",
                f"- Mismatches: {dv['mismatches_total']}",
                f"- Baseline repeatable: {'yes' if dv['baseline_repeatable'] else 'no'}",
            ]
            sample = dv.get("mismatches_sample") or []
            if sample:
                out += ["", "### Differential mismatch sample", ""]
                for item in sample:
                    tags = ", ".join(item.get("tags") or []) or "none"
                    out.append(
                        f"- `{_line(item['case_id'])}` ({item['kind']}; tags: {tags}): "
                        f"baseline=`{_line(item['baseline_summary'])}` vs "
                        f"candidate=`{_line(item['candidate_summary'])}`"
                    )
            limits = dv.get("limitations") or []
            if limits:
                out += ["", "### Differential limitations", ""]
                out += [f"- {_line(lim)}" for lim in limits]
    out += ["", "## Attempts", ""]
    if not evidence["attempts"]:
        out.append("No candidate was generated.")
    for attempt in evidence["attempts"]:
        out += [
            f"### Attempt {attempt['attempt']} (hypothesis `{_line(attempt['hypothesis_id'])}`)",
            "",
            f"- Patch digest: `{attempt['patch_digest']}`",
        ]
        if attempt["verification_artifact"]:
            out += _measurement_lines(attempt)
        else:
            out.append(
                f"- Host verdict (authoritative): **{attempt['host_verdict']}** (not measured)"
            )
        if attempt["reason"]:
            out.append(f"- Host reason: {_line(attempt['reason'])}")
        out.append("")
    findings = evidence["model_findings"]["investigation"]
    out += ["## Model findings (model-generated, not authoritative)", ""]
    if findings:
        out.append(f"- Bottleneck: {_line(findings['bottleneck'])}")
        out += [f"- Observation: {_line(o)}" for o in findings["observations"]]
        for h in findings["hypotheses"]:
            out.append(
                f"- Hypothesis `{_line(h['id'])}`: {_line(h['mechanism'])} "
                f"(risk: {_line(h['risk']) or 'n/a'})"
            )
        out.append(f"- Uncertainty: {_line(findings['uncertainty']) or 'n/a'}")
    else:
        out.append("None recorded.")
    accounting = evidence["accounting"]
    out += [
        "",
        "## Inference accounting",
        "",
        f"- Provider/model: {flow['provider']} / {flow['model']}",
        f"- Model requests: {accounting['model_requests']}; tool calls: {flow['tool_calls']}; "
        f"denied operations: {flow['denied_operations']}",
        f"- Tokens: {json.dumps(accounting['tokens'], sort_keys=True)}",
    ]
    if accounting["llm_budget"]:
        out.append(f"- LLM budget snapshot: {json.dumps(accounting['llm_budget'], sort_keys=True)}")
    if accounting["sie_budget"]:
        out.append(f"- SIE budget snapshot: {json.dumps(accounting['sie_budget'], sort_keys=True)}")
    for outcome in accounting["authorization_outcomes"]:
        out.append(
            f"- Authorization `{outcome['authorization_id']}`: "
            f"{json.dumps(outcome['accounting'], sort_keys=True, default=str)}"
        )
    patch = evidence["candidate_patch"]
    out += ["", "## Candidate patch", ""]
    if patch["file"]:
        out.append(
            f"`candidate.patch` is attempt {patch['attempt']} exactly as verified "
            f"(digest `{patch['patch_digest']}`, host verdict **{patch['host_verdict']}**, "
            f"selected by {patch['selection']}). It was not applied to the repository."
        )
        if patch["host_verdict"] != "accepted":
            out.append(
                "This candidate was NOT accepted by the host; it is included for review only."
            )
    else:
        out.append("No host-verified candidate patch exists for this run; none is included.")
    out += ["", "## Limitations", "", *[f"- {item}" for item in evidence["limitations"]], ""]
    return "\n".join(out)


def write_report(target: CustomTarget, run_id: str) -> dict[str, Any]:
    """Write ``reports/<run_id>/`` (report.md, evidence.json, optional candidate.patch).

    Raises ``UsageError`` for a malformed or unknown run and ``Refused`` for an invalid,
    incomplete or tampered run, a symlink, or an existing report directory.
    """
    evidence, patch = _collect(target, run_id)
    evidence = _Sanitizer(target).value(evidence)
    artifact_dir = target.spec.environment.artifact_dir
    reports = artifact_dir / "reports"
    if reports.is_symlink():
        raise Refused("The reports directory must not be a symlink")
    reports.mkdir(mode=0o700, exist_ok=True)
    destination = reports / run_id
    try:
        destination.mkdir(mode=0o700)
    except FileExistsError:
        raise Refused(f"Report for run {run_id} already exists; refusing to overwrite") from None
    files = {
        "report.md": _markdown(evidence).encode(),
        "evidence.json": (json.dumps(evidence, indent=2, sort_keys=False) + "\n").encode(),
    }
    if patch is not None:
        files["candidate.patch"] = patch
    for name, data in files.items():
        with open(destination / name, "xb") as stream:
            stream.write(data)
    host = evidence["host_verdict"]
    return {
        "run_id": run_id,
        "report_dir": f"reports/{run_id}",
        "files": [f"reports/{run_id}/{name}" for name in files],
        "status": evidence["workflow"]["status"],
        "verdict": host["verdict"],
        "stage": host["stage"],
        "independently_verified": host["independently_verified"],
        # A speedup is claimed only after independent confirmation.
        "speedup": host["speedup"] if host["independently_verified"] else None,
        "observed_speedup": host["speedup"],
        "candidate_patch": patch is not None,
    }


__all__ = ["write_report"]
