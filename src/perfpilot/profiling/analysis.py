"""Standard-library-only graph conversion, rankings and deterministic report limits.

Also copied into the trusted bundle; keep this module compatible with Python 3.10.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
from typing import Any

RANKINGS = ("self_time", "cumulative_time", "call_count", "repository_cumulative_time")
REPOSITORY_KINDS = {"repository_source", "repository_protected"}


def function_id(key: tuple[str, int, str]) -> str:
    return hashlib.sha256(
        json.dumps(key, separators=(",", ":"), ensure_ascii=True).encode()
    ).hexdigest()


def key_of(function: dict[str, Any]) -> tuple[str, int, str]:
    identity = function["identity"]
    return identity["runtime_filename"], identity["line"], identity["name"]


def rankings(functions: list[dict[str, Any]], config: dict[str, Any]) -> dict[str, list[str]]:
    result = {}
    for name, field in zip(
        RANKINGS, ("self_seconds", "cumulative_seconds", "total_calls", "cumulative_seconds")
    ):
        selected = functions
        if name == "repository_cumulative_time":
            selected = [
                f
                for f in functions
                if f["identity"]["repository_path"] is not None
                and f["identity"]["resolved"]
                and any(
                    fnmatch.fnmatchcase(f["identity"]["repository_path"], rule)
                    for rule in config["repository_include"]
                )
                and not any(
                    fnmatch.fnmatchcase(f["identity"]["repository_path"], rule)
                    for rule in config["repository_exclude"]
                )
            ]
        result[name] = [
            f["identity"]["id"]
            for f in sorted(selected, key=lambda f: (-f[field], key_of(f)))[
                : config["top_hotspots"]
            ]
        ]
    return result


def seed_ids(ranks: dict[str, list[str]]) -> list[str]:
    result: list[str] = []
    for index in range(max((len(values) for values in ranks.values()), default=0)):
        for name in RANKINGS:
            if index < len(ranks[name]) and ranks[name][index] not in result:
                result.append(ranks[name][index])
    return result


def edge_key(edge: dict[str, Any], functions: dict[str, dict[str, Any]]) -> tuple[Any, ...]:
    return (
        -edge["cumulative_seconds"],
        -edge["total_calls"],
        key_of(functions[edge["caller_id"]]),
        key_of(functions[edge["callee_id"]]),
    )


def context(
    identifier: str,
    functions: dict[str, dict[str, Any]],
    edges: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    external = functions[identifier]["identity"]["source_kind"] not in REPOSITORY_KINDS
    callers = [edge for edge in edges if edge["callee_id"] == identifier]
    # Preserve direct repository entry points into expensive dependency/native work.
    callers.sort(
        key=lambda edge: (
            external
            and functions[edge["caller_id"]]["identity"]["source_kind"] not in REPOSITORY_KINDS,
            edge_key(edge, functions),
        )
    )
    callees = sorted(
        (edge for edge in edges if edge["caller_id"] == identifier),
        key=lambda edge: edge_key(edge, functions),
    )
    return callers[: config["max_callers"]], callees[: config["max_callees"]]


def convert_stats(
    stats: dict[tuple[str, int, str], Any], locations: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    functions, edges = [], []
    total_time = math.fsum(values[2] for values in stats.values())
    for key, (primitive, total, own, cumulative, callers) in stats.items():
        identifier = function_id(key)
        functions.append(
            {
                "identity": {
                    "id": identifier,
                    "runtime_filename": key[0],
                    "line": key[1],
                    "name": key[2],
                    **locations[key[0]],
                },
                "primitive_calls": primitive,
                "total_calls": total,
                "self_seconds": own,
                "cumulative_seconds": cumulative,
                "self_per_total_call": own / total if total else None,
                "cumulative_per_primitive_call": cumulative / primitive if primitive else None,
                "self_time_fraction": own / total_time if total_time else None,
                "caller_count": len(callers),
                "callee_count": 0,
            }
        )
        for caller, values in callers.items():
            if caller not in stats or not isinstance(values, tuple) or len(values) != 4:
                raise ValueError("Unsupported cProfile caller statistics")
            # cProfile function and caller tuples have DIFFERENT count orderings.
            calls, primitive_calls, self_time, cumulative_time = values
            edges.append(
                {
                    "caller_id": function_id(caller),
                    "callee_id": identifier,
                    "primitive_calls": primitive_calls,
                    "total_calls": calls,
                    "self_seconds": self_time,
                    "cumulative_seconds": cumulative_time,
                }
            )
    by_id = {f["identity"]["id"]: f for f in functions}
    for edge in edges:
        by_id[edge["caller_id"]]["callee_count"] += 1
    return {
        "functions": functions,
        "edges": edges,
        "total_profile_seconds": total_time,
        "total_calls": sum(f["total_calls"] for f in functions),
        "primitive_calls": sum(f["primitive_calls"] for f in functions),
        "original_function_count": len(functions),
        "original_edge_count": len(edges),
    }


def encode(report: dict[str, Any]) -> bytes:
    for _ in range(8):
        data = json.dumps(
            report, ensure_ascii=True, separators=(",", ":"), allow_nan=False
        ).encode()
        if report["report_bytes"] == len(data):
            return data
        report["report_bytes"] = len(data)
    raise ValueError("Report size did not converge")


def bounded_report(report: dict[str, Any], config: dict[str, Any]) -> bytes:
    functions, edges = report["functions"], report["edges"]
    by_id = {f["identity"]["id"]: f for f in functions}
    priority = seed_ids(rankings(functions, config))
    preferred_edges: list[dict[str, Any]] = []
    for identifier in list(priority):
        callers, callees = context(identifier, by_id, edges, config)
        preferred_edges.extend(callers + callees)
        for edge in callers + callees:
            for endpoint in (edge["caller_id"], edge["callee_id"]):
                if endpoint not in priority:
                    priority.append(endpoint)
    priority.extend(
        f["identity"]["id"]
        for f in sorted(functions, key=lambda f: (-f["self_seconds"], key_of(f)))
        if f["identity"]["id"] not in priority
    )
    edge_order = []
    seen = set()
    for edge in preferred_edges + sorted(edges, key=lambda edge: edge_key(edge, by_id)):
        pair = edge["caller_id"], edge["callee_id"]
        if pair not in seen:
            edge_order.append(edge)
            seen.add(pair)
    keep = priority[: config["max_functions"]]
    edge_limit = config["max_edges"]
    reasons = []
    if len(functions) > len(keep):
        reasons.append("function_limit")
    if len(edges) > edge_limit:
        reasons.append("edge_limit")
    while True:
        kept = set(keep)
        retained = [by_id[identifier] for identifier in keep]
        retained_edges = [
            edge for edge in edge_order if edge["caller_id"] in kept and edge["callee_id"] in kept
        ][:edge_limit]
        report.update(
            functions=retained,
            edges=retained_edges,
            omitted_functions=len(functions) - len(retained),
            omitted_edges=len(edges) - len(retained_edges),
            truncated=len(functions) != len(retained) or len(edges) != len(retained_edges),
            truncation_reasons=list(reasons),
            rankings=rankings(retained, config),
            retained_self_time_coverage=min(
                1.0,
                math.fsum(f["self_seconds"] for f in retained) / report["total_profile_seconds"],
            )
            if report["total_profile_seconds"]
            else None,
        )
        report["ranking_scope"] = "retained_evidence" if report["truncated"] else "original_profile"
        data = encode(report)
        if len(data) <= config["max_report_bytes"]:
            return data
        if "byte_limit" not in reasons:
            reasons.append("byte_limit")
        if retained_edges:
            edge_limit = len(retained_edges) // 2
        elif keep:
            keep = keep[: len(keep) // 2]
        else:
            raise ValueError("Report metadata exceeds byte limit")
