"""Isolated differential verification runner and comparator (M25.1).

Strictly separate from ``benchmarking/`` timing runs so serialization and oracle overhead can
never contaminate performance measurements. Does not blanket-ignore ordering, types, whitespace,
or exceptions.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from collections.abc import Callable, Sequence
from typing import Any

from perfpilot.schemas.differential import (
    CaseMismatch,
    CaseObservation,
    DifferentialCase,
    DifferentialSpec,
    DifferentialVerdict,
    NormalizationConfig,
)

MAX_MISMATCH_SAMPLES = 20
MAX_SUMMARY_CHARS = 300
MAX_EXCEPTION_MSG_CHARS = 200
DEFAULT_LIMITATIONS = [
    "Passing differential checks is empirical evidence, not a proof of universal equivalence.",
    "Covers pure synchronous Python callables with serializable outputs only; "
    "I/O, stateful APIs, concurrency, and nondeterminism are out of scope.",
]

# Python 3.10+ stdlib-only probe script executed inside an isolated, network-disabled container.
CONTAINER_PROBE_SCRIPT = r"""
import hashlib, importlib, json, math, sys

def _encode(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return {"__float__": "nan"}
        if math.isinf(value):
            return {"__float__": "inf" if value > 0 else "-inf"}
        return value
    if isinstance(value, list):
        return {"__list__": [_encode(x) for x in value]}
    if isinstance(value, tuple):
        return {"__tuple__": [_encode(x) for x in value]}
    if isinstance(value, dict):
        items = []
        for k, v in value.items():
            if not isinstance(k, (str, int, float, bool)) and k is not None:
                raise TypeError("unsupported dict key type")
            items.append([_encode(k), _encode(v)])
        return {"__dict__": items}
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    raise TypeError(f"unserializable type: {type(value).__name__}")

payload = json.loads(sys.stdin.read())
mod = importlib.import_module(payload["callable_module"])
fn = mod
for part in payload["callable_name"].split("."):
    fn = getattr(fn, part)
max_bytes = int(payload["max_output_bytes"])
out = []
for case in payload["cases"]:
    cid = case["case_id"]
    try:
        res = fn(*case.get("args", []), **case.get("kwargs", {}))
    except BaseException as exc:
        out.append({
            "case_id": cid,
            "status": "exception",
            "exception_type": type(exc).__name__,
            "exception_message": str(exc)[:200],
        })
        continue
    try:
        enc = _encode(res)
        raw = json.dumps(enc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        out.append({"case_id": cid, "status": "unserializable"})
        continue
    if len(raw) > max_bytes:
        out.append({"case_id": cid, "status": "oversized"})
        continue
    out.append({
        "case_id": cid,
        "status": "ok",
        "type_name": type(res).__name__,
        "value": enc,
        "value_sha256": hashlib.sha256(raw).hexdigest(),
    })
sys.stdout.write(json.dumps(out, ensure_ascii=False))
"""


class UnserializableError(TypeError):
    """Raised when a value cannot be canonically serialized for differential comparison."""


class OversizedOutputError(ValueError):
    """Raised when a canonicalized output exceeds ``max_output_bytes``."""


def _short(text: str, limit: int = MAX_SUMMARY_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def corpus_digest(spec: DifferentialSpec) -> str:
    """Deterministic SHA-256 of the callable target, seed, normalization, and frozen cases."""
    payload = {
        "schema_version": spec.schema_version,
        "callable_module": spec.callable_module,
        "callable_name": spec.callable_name,
        "seed": spec.seed,
        "normalization": spec.normalization.model_dump(mode="json"),
        "cases": [c.model_dump(mode="json") for c in spec.cases],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()


def _encode_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return {"__float__": "nan"}
        if math.isinf(value):
            return {"__float__": "inf" if value > 0 else "-inf"}
        return value
    if isinstance(value, list):
        return {"__list__": [_encode_value(x) for x in value]}
    if isinstance(value, tuple):
        return {"__tuple__": [_encode_value(x) for x in value]}
    if isinstance(value, dict):
        items: list[list[Any]] = []
        for k, v in value.items():
            if k is not None and not isinstance(k, (str, int, float, bool)):
                raise UnserializableError(f"unsupported dict key type: {type(k).__name__}")
            items.append([_encode_value(k), _encode_value(v)])
        return {"__dict__": items}
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    raise UnserializableError(f"unsupported output type: {type(value).__name__}")


def canonicalize_value(value: Any, *, max_bytes: int) -> tuple[str, Any, str]:
    """Return ``(type_name, canonical_value, sha256)`` preserving exact Python types."""
    try:
        encoded = _encode_value(value)
        raw = json.dumps(encoded, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except UnserializableError:
        raise
    except (TypeError, ValueError, RecursionError) as error:
        raise UnserializableError(str(error)) from error
    if len(raw) > max_bytes:
        raise OversizedOutputError(f"output size {len(raw)} exceeds limit {max_bytes}")
    return type(value).__name__, encoded, hashlib.sha256(raw).hexdigest()


def observe_callable(
    fn: Callable[..., Any],
    cases: Sequence[DifferentialCase],
    *,
    max_output_bytes: int = 64 * 1024,
) -> list[CaseObservation]:
    """Run ``cases`` synchronously against ``fn`` and record canonical observations."""
    observations: list[CaseObservation] = []
    for case in cases:
        try:
            result = fn(*case.args, **case.kwargs)
        except BaseException as exc:
            observations.append(
                CaseObservation(
                    case_id=case.case_id,
                    status="exception",
                    exception_type=type(exc).__name__,
                    exception_message=str(exc)[:MAX_EXCEPTION_MSG_CHARS],
                )
            )
            continue
        try:
            type_name, canonical, digest = canonicalize_value(result, max_bytes=max_output_bytes)
        except UnserializableError:
            observations.append(CaseObservation(case_id=case.case_id, status="unserializable"))
            continue
        except OversizedOutputError:
            observations.append(CaseObservation(case_id=case.case_id, status="oversized"))
            continue
        observations.append(
            CaseObservation(
                case_id=case.case_id,
                status="ok",
                type_name=type_name,
                value=canonical,
                value_sha256=digest,
            )
        )
    return observations


def _values_equal(left: Any, right: Any, norm: NormalizationConfig) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        if norm.strict_whitespace:
            return left == right
        return " ".join(left.split()) == " ".join(right.split())
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right if norm.strict_types else left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        if norm.strict_types and type(left) is not type(right):
            return False
        if norm.float_abs_tol is not None and (
            isinstance(left, float) or isinstance(right, float)
        ):
            return abs(float(left) - float(right)) <= norm.float_abs_tol
        return left == right
    if isinstance(left, dict) and isinstance(right, dict):
        if set(left.keys()) != set(right.keys()):
            return False
        if "__float__" in left and "__float__" in right:
            return bool(left["__float__"] == right["__float__"])
        if "__list__" in left and "__list__" in right:
            la, ra = left["__list__"], right["__list__"]
            if len(la) != len(ra):
                return False
            if norm.strict_ordering:
                return all(_values_equal(a, b, norm) for a, b in zip(la, ra, strict=True))
            return sorted(json.dumps(x, sort_keys=True) for x in la) == sorted(
                json.dumps(x, sort_keys=True) for x in ra
            )
        if "__tuple__" in left and "__tuple__" in right:
            la, ra = left["__tuple__"], right["__tuple__"]
            return len(la) == len(ra) and all(
                _values_equal(a, b, norm) for a, b in zip(la, ra, strict=True)
            )
        if "__dict__" in left and "__dict__" in right:
            la, ra = left["__dict__"], right["__dict__"]
            if len(la) != len(ra):
                return False
            if norm.strict_ordering:
                return all(
                    _values_equal(lk, rk, norm) and _values_equal(lv, rv, norm)
                    for (lk, lv), (rk, rv) in zip(la, ra, strict=True)
                )
            left_map = {json.dumps(k, sort_keys=True): v for k, v in la}
            right_map = {json.dumps(k, sort_keys=True): v for k, v in ra}
            return set(left_map) == set(right_map) and all(
                _values_equal(left_map[k], right_map[k], norm) for k in left_map
            )
        if not norm.strict_types and (
            ("__list__" in left and "__tuple__" in right)
            or ("__tuple__" in left and "__list__" in right)
        ):
            la_seq: list[Any] = left.get("__list__") or left.get("__tuple__") or []
            ra_seq: list[Any] = right.get("__list__") or right.get("__tuple__") or []
            return len(la_seq) == len(ra_seq) and all(
                _values_equal(a, b, norm) for a, b in zip(la_seq, ra_seq, strict=True)
            )
        return all(_values_equal(left[k], right[k], norm) for k in left)
    return bool(type(left) is type(right) and left == right)


def _obs_summary(obs: CaseObservation) -> str:
    if obs.status == "ok":
        return _short(f"{obs.type_name}: {json.dumps(obs.value, ensure_ascii=False)}")
    if obs.status == "exception":
        msg = f": {obs.exception_message}" if obs.exception_message else ""
        return _short(f"exception {obs.exception_type}{msg}")
    return obs.status


def compare_observations(
    baseline: list[CaseObservation],
    candidate: list[CaseObservation],
    spec: DifferentialSpec,
    *,
    baseline_repeatable: bool = True,
    elapsed_seconds: float = 0.0,
) -> DifferentialVerdict:
    """Compare baseline and candidate observations strictly under ``spec.normalization``."""
    digest = corpus_digest(spec)
    total = len(spec.cases)
    norm = spec.normalization
    case_tags = {c.case_id: c.tags for c in spec.cases}

    if not baseline_repeatable:
        return DifferentialVerdict(
            status="oracle_invalid",
            seed=spec.seed,
            corpus_sha256=digest,
            cases_total=total,
            cases_compared=0,
            mismatches_total=0,
            mismatches_sample=[],
            baseline_repeatable=False,
            elapsed_seconds=elapsed_seconds,
            limitations=list(DEFAULT_LIMITATIONS),
            reason="Baseline outputs were not repeatable across identical runs.",
        )

    if any(o.status in ("unserializable", "oversized") for o in baseline):
        bad = next(o for o in baseline if o.status in ("unserializable", "oversized"))
        return DifferentialVerdict(
            status="oracle_invalid",
            seed=spec.seed,
            corpus_sha256=digest,
            cases_total=total,
            cases_compared=0,
            mismatches_total=0,
            mismatches_sample=[
                CaseMismatch(
                    case_id=bad.case_id,
                    kind="oracle_error",
                    baseline_summary=bad.status,
                    candidate_summary="not_compared",
                    tags=case_tags.get(bad.case_id, []),
                )
            ],
            baseline_repeatable=True,
            elapsed_seconds=elapsed_seconds,
            limitations=list(DEFAULT_LIMITATIONS),
            reason=f"Baseline oracle produced {bad.status} output for case {bad.case_id}.",
        )

    if any(o.status == "timeout" for o in baseline) or any(
        o.status == "timeout" for o in candidate
    ):
        return DifferentialVerdict(
            status="timed_out",
            seed=spec.seed,
            corpus_sha256=digest,
            cases_total=total,
            cases_compared=0,
            mismatches_total=0,
            mismatches_sample=[],
            baseline_repeatable=True,
            elapsed_seconds=elapsed_seconds,
            limitations=list(DEFAULT_LIMITATIONS),
            reason="Differential verification timed out.",
        )

    if len(baseline) != len(candidate) or [o.case_id for o in baseline] != [
        o.case_id for o in candidate
    ]:
        return DifferentialVerdict(
            status="error",
            seed=spec.seed,
            corpus_sha256=digest,
            cases_total=total,
            cases_compared=0,
            mismatches_total=0,
            mismatches_sample=[],
            baseline_repeatable=True,
            elapsed_seconds=elapsed_seconds,
            limitations=list(DEFAULT_LIMITATIONS),
            reason="Baseline and candidate observation case IDs did not align.",
        )

    mismatches: list[CaseMismatch] = []
    mismatches_total = 0
    for b, c in zip(baseline, candidate, strict=True):
        kind: Any = None
        if b.status != c.status:
            kind = "status_mismatch"
        elif b.status == "exception":
            if norm.compare_exception_type and b.exception_type != c.exception_type:
                kind = "exception_mismatch"
            elif norm.compare_exception_message and b.exception_message != c.exception_message:
                kind = "exception_mismatch"
        elif b.status == "ok":
            if norm.strict_types and b.type_name != c.type_name:
                kind = "type_mismatch"
            elif not _values_equal(b.value, c.value, norm):
                kind = "value_mismatch"
        if kind is not None:
            mismatches_total += 1
            if len(mismatches) < MAX_MISMATCH_SAMPLES:
                mismatches.append(
                    CaseMismatch(
                        case_id=b.case_id,
                        kind=kind,
                        baseline_summary=_obs_summary(b),
                        candidate_summary=_obs_summary(c),
                        tags=case_tags.get(b.case_id, []),
                    )
                )

    if mismatches_total:
        return DifferentialVerdict(
            status="semantic_difference",
            seed=spec.seed,
            corpus_sha256=digest,
            cases_total=total,
            cases_compared=len(baseline),
            mismatches_total=mismatches_total,
            mismatches_sample=mismatches,
            baseline_repeatable=True,
            elapsed_seconds=elapsed_seconds,
            limitations=list(DEFAULT_LIMITATIONS),
            reason=(
                f"Detected {mismatches_total} semantic mismatch(es) across {len(baseline)} cases."
            ),
        )

    return DifferentialVerdict(
        status="passed",
        seed=spec.seed,
        corpus_sha256=digest,
        cases_total=total,
        cases_compared=len(baseline),
        mismatches_total=0,
        mismatches_sample=[],
        baseline_repeatable=True,
        elapsed_seconds=elapsed_seconds,
        limitations=list(DEFAULT_LIMITATIONS),
        reason=f"All {len(baseline)} differential cases matched under the configured contract.",
    )


def run_differential(
    spec: DifferentialSpec,
    *,
    baseline_runner: Callable[[DifferentialSpec], list[CaseObservation]],
    candidate_runner: Callable[[DifferentialSpec], list[CaseObservation]],
    check_baseline_repeatability: bool = True,
) -> DifferentialVerdict:
    """Execute baseline (twice if repeatability check enabled) and candidate differential runs."""
    if len(spec.cases) > spec.max_cases:
        raise ValueError(
            f"Differential corpus has {len(spec.cases)} cases, exceeding max_cases={spec.max_cases}"
        )
    started = time.monotonic()
    base_1 = baseline_runner(spec)
    if check_baseline_repeatability:
        base_2 = baseline_runner(spec)
        rep = compare_observations(base_1, base_2, spec, baseline_repeatable=True)
        if rep.status != "passed":
            return compare_observations(
                base_1,
                base_2,
                spec,
                baseline_repeatable=False,
                elapsed_seconds=time.monotonic() - started,
            )
    if any(o.status in ("unserializable", "oversized", "timeout") for o in base_1):
        return compare_observations(
            base_1,
            base_1,
            spec,
            baseline_repeatable=True,
            elapsed_seconds=time.monotonic() - started,
        )
    cand = candidate_runner(spec)
    return compare_observations(
        base_1,
        cand,
        spec,
        baseline_repeatable=True,
        elapsed_seconds=time.monotonic() - started,
    )


def make_docker_runner(
    env_config: Any,
    *,
    patch: str | None = None,
) -> Callable[[DifferentialSpec], list[CaseObservation]]:
    """Return a runner that executes ``CONTAINER_PROBE_SCRIPT`` in an isolated Docker container."""
    from perfpilot.execution.docker import DockerExecutionEnvironment
    from perfpilot.schemas.execution import CommandSpec

    def _run(spec: DifferentialSpec) -> list[CaseObservation]:
        payload = json.dumps(
            {
                "callable_module": spec.callable_module,
                "callable_name": spec.callable_name,
                "max_output_bytes": spec.max_output_bytes,
                "cases": [c.model_dump(mode="json") for c in spec.cases],
            },
            ensure_ascii=False,
        )

        async def _exec() -> list[CaseObservation]:
            async with DockerExecutionEnvironment(env_config) as env:
                if patch:
                    await env.apply_patch(patch)
                script = (
                    "import sys; sys.stdin = __import__('io').StringIO("
                    f"{payload!r}); "
                    f"exec({CONTAINER_PROBE_SCRIPT!r})"
                )
                result = await env.execute(
                    CommandSpec(
                        args=[env_config.python_executable, "-B", "-s", "-c", script],
                        timeout=float(spec.timeout_seconds),
                        environment={"PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"},
                    )
                )
                if result.timed_out:
                    return [
                        CaseObservation(case_id=c.case_id, status="timeout") for c in spec.cases
                    ]
                if result.exit_code != 0:
                    raise RuntimeError(
                        f"Differential probe exited {result.exit_code}: {result.stderr[:300]}"
                    )
                rows = json.loads(result.stdout)
                return [CaseObservation.model_validate(row) for row in rows]

        return asyncio.run(_exec())

    return _run
