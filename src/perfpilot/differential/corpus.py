"""Deterministic differential corpus construction and baseline oracle freezing (M25.2).

Reads upstream compliance fixtures read-only (skipping symlinks), builds deterministic adversarial
string and table inputs targeting real failure shapes observed in M23, deduplicates merged corpora,
and freezes a candidate-blind baseline oracle after repeatability and serializability checks.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from perfpilot.differential.runner import compare_observations, corpus_digest
from perfpilot.schemas.differential import (
    CaseObservation,
    DifferentialCase,
    DifferentialSpec,
)

_STR_ALPHABET = (
    "abcXYZ0123456789 \t\n-_.,:;!?"
    "日本語é\u0301😀"
)

_TABLE_CELL_POOL: tuple[Any, ...] = (
    None,
    -1,
    0,
    42,
    10000000000.0,
    "0042",
    "True",
    " ",
    "-",
    "x",
    "  padded ",
    "a\nlonger line",
    "multi\nline",
    "\x1b[31mred\x1b[0m",
    "日本語",
    "\u00e9",
    "e\u0301",
)

_TABLE_FORMATS: tuple[str, ...] = ("plain", "simple", "tsv", "grid", "double_grid")
_TABLE_STRALIGNS: tuple[str | None, ...] = ("left", "right", "center", None)
_BAD_BASELINE_STATUSES = ("unserializable", "oversized", "timeout")


def _extract_fixture_cases(data: Any) -> list[tuple[list[Any], dict[str, Any], list[str]]]:
    """Extract ``(args, kwargs, tags)`` tuples from grouped or flat JSON compliance fixtures."""
    if not isinstance(data, list):
        return []
    extracted: list[tuple[list[Any], dict[str, Any], list[str]]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("cases"), list) and "given" in entry:
            given = entry["given"]
            for case in entry["cases"]:
                if not isinstance(case, dict):
                    continue
                tags = ["upstream_compliance"]
                if "error" in case:
                    tags.append("error_case")
                if "expression" in case:
                    extracted.append(([case["expression"], given], {}, tags))
                elif isinstance(case.get("args"), list):
                    kwargs = case.get("kwargs")
                    kw = dict(kwargs) if isinstance(kwargs, dict) else {}
                    extracted.append(([given, *case["args"]], kw, tags))
            continue
        tags = ["upstream_compliance"]
        if "error" in entry:
            tags.append("error_case")
        if isinstance(entry.get("args"), list):
            kwargs = entry.get("kwargs")
            kw = dict(kwargs) if isinstance(kwargs, dict) else {}
            extracted.append((list(entry["args"]), kw, tags))
        elif "expression" in entry and "given" in entry:
            extracted.append(([entry["expression"], entry["given"]], {}, tags))
        elif "input" in entry:
            kwargs = entry.get("kwargs")
            kw = dict(kwargs) if isinstance(kwargs, dict) else {}
            extracted.append(([entry["input"]], kw, tags))
    return extracted


def build_json_compliance_corpus(
    fixture_paths: Sequence[Path | str],
    *,
    callable_module: str,
    callable_name: str,
    max_cases: int = 500,
    seed: int = 0,
) -> DifferentialSpec:
    """Build a read-only ``DifferentialSpec`` from upstream JSON compliance fixtures."""
    if max_cases < 1:
        raise ValueError("max_cases must be >= 1")
    cases: list[DifferentialCase] = []
    for raw_path in sorted((Path(p) for p in fixture_paths), key=str):
        if raw_path.is_symlink() or not raw_path.is_file():
            continue
        try:
            data = json.loads(raw_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        for args, kwargs, tags in _extract_fixture_cases(data):
            if len(cases) >= max_cases:
                break
            cases.append(
                DifferentialCase(
                    case_id=f"upstream_{len(cases):04d}",
                    args=args,
                    kwargs=kwargs,
                    tags=tags,
                )
            )
        if len(cases) >= max_cases:
            break
    if not cases:
        raise ValueError("No valid differential cases extracted from fixture_paths")
    return DifferentialSpec(
        callable_module=callable_module,
        callable_name=callable_name,
        seed=seed,
        cases=cases,
        max_cases=max(max_cases, len(cases)),
    )


def _curated_string_items() -> list[tuple[str, list[str]]]:
    return [
        ("", ["adversarial", "empty"]),
        ("a", ["adversarial", "single_char"]),
        ("   \t\n  ", ["adversarial", "whitespace"]),
        ("  padded  ", ["adversarial", "whitespace", "padded"]),
        ("line1\nline2\r\nline3", ["adversarial", "multiline"]),
        ("日本語テキスト", ["adversarial", "unicode", "cjk"]),
        ("e\u0301clair", ["adversarial", "unicode", "combining"]),
        ("😀🚀✨", ["adversarial", "unicode", "emoji"]),
        ("\x1b[31mred\x1b[0m", ["adversarial", "ansi"]),
        ("0042", ["adversarial", "numeric_string"]),
        ("-1e10", ["adversarial", "numeric_string"]),
        ("True", ["adversarial", "bool_like"]),
    ]


def build_adversarial_string_cases(*, seed: int = 0, count: int = 24) -> list[DifferentialCase]:
    """Generate deterministic adversarial string cases plus a seeded random tail."""
    if count < 0:
        raise ValueError("count must be >= 0")
    items = _curated_string_items()
    cases: list[DifferentialCase] = []
    for idx, (value, tags) in enumerate(items[:count]):
        cases.append(
            DifferentialCase(
                case_id=f"adv_str_{idx:04d}",
                args=[value],
                kwargs={},
                tags=tags,
            )
        )
    rng = random.Random(seed)
    while len(cases) < count:
        length = rng.randint(1, 32)
        value = "".join(rng.choice(_STR_ALPHABET) for _ in range(length))
        tags = ["adversarial", "seeded"]
        if "\n" in value:
            tags.append("multiline")
        if any(ord(ch) > 127 for ch in value):
            tags.append("unicode")
        if value.isspace():
            tags.append("whitespace")
        cases.append(
            DifferentialCase(
                case_id=f"adv_str_{len(cases):04d}",
                args=[value],
                kwargs={},
                tags=tags,
            )
        )
    return cases


def _table_tags(rows: Any, kwargs: dict[str, Any], extra: Sequence[str] = ()) -> list[str]:
    tags = ["adversarial", "table", *extra]
    flat_cells: list[Any] = []
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                flat_cells.extend(row.values())
            elif isinstance(row, list):
                flat_cells.extend(row)
    if any(isinstance(c, str) and "\n" in c for c in flat_cells):
        tags.append("multiline")
    if "maxcolwidths" in kwargs and kwargs["maxcolwidths"] is not None:
        tags.append("maxcolwidths")
    if kwargs.get("headers") == "keys":
        tags.append("headers_keys")
    if "stralign" in kwargs and kwargs["stralign"] is None:
        tags.append("stralign_none")
    if any(isinstance(c, str) and "\x1b[" in c for c in flat_cells):
        tags.append("ansi")
    if any(isinstance(c, str) and any(ord(ch) > 127 for ch in c) for c in flat_cells):
        tags.append("unicode")
    if any(c is None or isinstance(c, (int, float)) for c in flat_cells):
        tags.append("mixed_types")
    # Preserve order while deduplicating tags.
    return list(dict.fromkeys(tags))


def _curated_table_items() -> list[tuple[Any, dict[str, Any], tuple[str, ...]]]:
    return [
        ([], {"headers": []}, ("empty",)),
        ([], {"headers": ["h0", "h1"]}, ("empty",)),
        ([["a", "b"], ["c", "d"]], {"headers": ["h0", "h1"]}, ("uniform",)),
        (
            [["a\nlonger line", "x"], ["short", "multi\nline"]],
            {"headers": ["h0", "h1"], "stralign": "right"},
            ("alignment",),
        ),
        (
            [["hello world\nsecond line", "  padded "], ["short", "0042"]],
            {"headers": ["col0", "col1"], "maxcolwidths": [6, 5]},
            (),
        ),
        (
            [{"a": "x", "b": "y\nz"}, {"a": "longer", "b": None}],
            {"headers": "keys", "stralign": None},
            (),
        ),
        (
            [
                ["\x1b[31mred\x1b[0m", "日本語", "e\u0301"],
                ["  padded ", "multi\nline", None],
            ],
            {"headers": ["c0", "c1", "c2"], "tablefmt": "tsv", "stralign": "right"},
            (),
        ),
        (
            [
                [10000000000.0, -1, "0042", "a\nlonger line", "日本語"],
                [" ", "-", "\x1b[31mred\x1b[0m", "  padded ", "日本語"],
                [None, "a\nlonger line", "True", "a\nlonger line", "日本語"],
                [None, "  padded ", "\x1b[31mred\x1b[0m", "x", "multi\nline"],
                [10000000000.0, "x", "\x1b[31mred\x1b[0m", None, None],
                ["a\nlonger line", "-", "multi\nline", "  padded ", "\u00e9"],
            ],
            {
                "tablefmt": "tsv",
                "headers": ["h0h0h0", "h1h1h1", "h2h2h2", "h3", "h4h4h4"],
                "stralign": "right",
            },
            ("m23_regression",),
        ),
    ]


def build_adversarial_table_cases(*, seed: int = 0, count: int = 20) -> list[DifferentialCase]:
    """Generate deterministic adversarial table cases matching M23 regression shapes."""
    if count < 0:
        raise ValueError("count must be >= 0")
    cases: list[DifferentialCase] = []
    for idx, (rows, kwargs, extra) in enumerate(_curated_table_items()[:count]):
        cases.append(
            DifferentialCase(
                case_id=f"adv_table_{idx:04d}",
                args=[rows],
                kwargs=kwargs,
                tags=_table_tags(rows, kwargs, extra),
            )
        )
    rng = random.Random(seed)
    while len(cases) < count:
        ncols = rng.randint(2, 5)
        nrows = rng.randint(1, 6)
        rows = [
            [rng.choice(_TABLE_CELL_POOL) for _ in range(ncols)]
            for _ in range(nrows)
        ]
        headers = [f"h{i}" if rng.random() < 0.5 else f"h{i}h{i}h{i}" for i in range(ncols)]
        rand_kwargs: dict[str, Any] = {
            "tablefmt": rng.choice(_TABLE_FORMATS),
            "headers": headers,
        }
        if rng.random() < 0.7:
            rand_kwargs["stralign"] = rng.choice(_TABLE_STRALIGNS)
        if rng.random() < 0.4:
            rand_kwargs["maxcolwidths"] = [rng.choice([4, 6, 8, None]) for _ in range(ncols)]
        cases.append(
            DifferentialCase(
                case_id=f"adv_table_{len(cases):04d}",
                args=[rows],
                kwargs=rand_kwargs,
                tags=_table_tags(rows, rand_kwargs, ("seeded",)),
            )
        )
    return cases


def _case_signature(case: DifferentialCase) -> str:
    return json.dumps(
        {"args": case.args, "kwargs": case.kwargs},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def merge_cases(
    *groups: Sequence[DifferentialCase],
    max_cases: int = 2000,
) -> list[DifferentialCase]:
    """Deduplicate cases by canonical ``(args, kwargs)`` while preserving deterministic order."""
    if max_cases < 1:
        raise ValueError("max_cases must be >= 1")
    seen_sigs: set[str] = set()
    seen_ids: set[str] = set()
    merged: list[DifferentialCase] = []
    for group in groups:
        for case in group:
            if len(merged) >= max_cases:
                return merged
            sig = _case_signature(case)
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            cid = case.case_id
            if cid in seen_ids:
                cid = f"{case.case_id}_{len(merged):04d}"
            seen_ids.add(cid)
            merged.append(
                case if cid == case.case_id else case.model_copy(update={"case_id": cid})
            )
    return merged


def freeze_corpus(
    spec: DifferentialSpec,
    *,
    baseline_runner: Callable[[DifferentialSpec], list[CaseObservation]],
    check_repeatability: bool = True,
) -> tuple[DifferentialSpec, str, list[CaseObservation]]:
    """Freeze a candidate-blind baseline oracle after repeatability and output validity checks."""
    if len(spec.cases) > spec.max_cases:
        raise ValueError(
            f"Differential corpus has {len(spec.cases)} cases, exceeding max_cases={spec.max_cases}"
        )
    digest = corpus_digest(spec)
    base_1 = baseline_runner(spec)
    expected_ids = [c.case_id for c in spec.cases]
    if len(base_1) != len(expected_ids) or [o.case_id for o in base_1] != expected_ids:
        raise ValueError("Baseline oracle observation case IDs did not align with corpus.")
    for obs in base_1:
        if obs.status in _BAD_BASELINE_STATUSES:
            raise ValueError(
                f"Baseline oracle produced {obs.status} output for case {obs.case_id}."
            )
    if check_repeatability:
        base_2 = baseline_runner(spec)
        rep = compare_observations(base_1, base_2, spec, baseline_repeatable=True)
        if rep.status != "passed":
            raise ValueError(f"Baseline oracle was not repeatable: {rep.reason}")
    return spec, digest, base_1
