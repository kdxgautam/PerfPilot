"""Deterministic, offline repository workload discovery (M24.1).

Enumerates bounded, committed files using safe ``git ls-files`` (no hooks, no symlinks, no
secret reads, no imports, no repository code execution) and returns a typed
``WorkloadDiscoveryReport``. Prefers upstream benchmark suites/scripts over generation.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import re
from pathlib import Path
from typing import Any

from perfpilot.schemas.workload_discovery import (
    AdapterCandidate,
    CandidateEntrypoint,
    EvidenceRef,
    InputSource,
    Relevance,
    WorkloadDiscoveryReport,
)
from perfpilot.studio import local

MAX_FILES = 4_000
MAX_FILE_BYTES = 256 * 1024
MAX_JSON_FILES = 30
MAX_SOURCE_AST_FILES = 60
MAX_TEST_AST_FILES = 60
MAX_DOCS = 20
MAX_ENTRYPOINTS = 30
MAX_EVIDENCE = 60

SECRET_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.sqlite",
    "*.sqlite3",
    "*.sqlite-*",
    "id_rsa*",
    "*secret*",
    "*credential*",
    "*password*",
    "*api_token*",
    "*access_token*",
    "*auth_token*",
    "*refresh_token*",
    "*id_token*",
    "token.json",
    "tokens.json",
)
BENCH_SCRIPT_RE = re.compile(r"(?i)(^|/)(bench|benchmark|perftest|perf_)[^/]*\.py$")
BENCH_HINT_RE = re.compile(r"(?i)(bench|perf)")
TEST_FILE_RE = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py$")
JSON_DIR_HINTS = {*local.BENCH_DIRS, "compliance", "fixture", "fixtures", "testdata", "data"}
TEST_DIRS = {"tests", "test", "testing"}
EXTRA_NON_SOURCE = {*local.NON_SOURCE, "fuzzing", "licenses_example", "demo", "demos"}
MANIFEST_SET = set(local.MANIFESTS)
KEY_METHODS = (
    "__call__",
    "parse",
    "search",
    "distance",
    "similarity",
    "format",
    "compile",
    "render",
    "encode",
    "decode",
    "evaluate",
)
CASE_KEYS = {
    "expression",
    "input",
    "inputs",
    "query",
    "text",
    "data",
    "args",
    "bench",
    "expected",
    "result",
}
NETWORK_MODULES = {"requests", "urllib", "httpx", "aiohttp", "socket"}
CLI_MODULES = {"argparse", "click", "typer"}
SUBPROCESS_MODULES = {"subprocess"}
RELEVANCE_RANK: dict[Relevance, int] = {"high": 0, "medium": 1, "low": 2}


def _is_secret_name(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatch(name, pat) for pat in SECRET_PATTERNS)


def _read_text_safe(repo: Path, rel: str) -> tuple[str | None, int, str | None]:
    path = repo / rel
    if path.is_symlink():
        return None, 0, "symlink"
    if not local._inside(repo, path) or not path.is_file():
        return None, 0, "missing"
    try:
        size = path.stat().st_size
    except OSError:
        return None, 0, "unreadable"
    if size > MAX_FILE_BYTES:
        return None, size, "oversized"
    try:
        return path.read_text(encoding="utf-8"), size, None
    except (OSError, UnicodeDecodeError):
        return None, size, "binary_or_unreadable"


def _parse_ast(source: str | None) -> ast.Module | None:
    if source is None:
        return None
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    try:
        args = ast.unparse(node.args)
    except Exception:
        args = "..."
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    return f"{prefix} {node.name}({args})"


def _package_roots(files: list[str]) -> list[str]:
    found = {
        f.rsplit("/", 1)[0]
        for f in files
        if f.endswith("/__init__.py") and f.count("/") == 1
    } | {
        "/".join(f.split("/")[:2])
        for f in files
        if f.startswith("src/") and f.endswith("/__init__.py") and f.count("/") == 2
    }
    return sorted(p for p in found if not _is_non_source_pkg(p))


def _is_non_source_pkg(pkg: str) -> bool:
    parts = pkg.split("/")
    return parts[-1].lower() in EXTRA_NON_SOURCE or parts[0].lower() in EXTRA_NON_SOURCE


def _module_name(rel: str, packages: list[str]) -> str:
    if rel.startswith("src/"):
        rel = rel[4:]
    if rel.endswith("/__init__.py"):
        return rel[: -len("/__init__.py")].replace("/", ".")
    if rel.endswith(".py"):
        return rel[:-3].replace("/", ".")
    return rel


def _imported_symbols(tree: ast.Module, package_names: set[str]) -> set[str]:
    symbols: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in package_names:
                for alias in node.names:
                    if alias.name != "*":
                        symbols.add(alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in package_names:
                    symbols.add(alias.name.split(".")[-1])
    return symbols


def _detect_script_constraints(tree: ast.Module) -> list[str]:
    notes: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in CLI_MODULES:
                    notes.add(f"uses CLI argument library ({root})")
                if root in SUBPROCESS_MODULES:
                    notes.add("invokes subprocess")
                if root in NETWORK_MODULES:
                    notes.add(f"imports network module ({root})")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in CLI_MODULES:
                notes.add(f"uses CLI argument library ({root})")
            if root in SUBPROCESS_MODULES:
                notes.add("invokes subprocess")
            if root in NETWORK_MODULES:
                notes.add(f"imports network module ({root})")
        elif isinstance(node, ast.Attribute) and node.attr == "argv":
            if isinstance(node.value, ast.Name) and node.value.id == "sys":
                notes.add("reads sys.argv")
        elif isinstance(node, ast.Attribute) and node.attr == "system":
            if isinstance(node.value, ast.Name) and node.value.id == "os":
                notes.add("invokes os.system")
    return sorted(notes)


def _referenced_data_files(tree: ast.Module) -> list[str]:
    refs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if (
                len(val) <= 120
                and "\n" not in val
                and val.lower().endswith((".json", ".yaml", ".yml", ".csv"))
            ):
                refs.add(val)
    return sorted(refs)[:10]


def _extract_all(tree: ast.Module) -> set[str]:
    exports: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "__all__" in targets and isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
                for elt in node.value.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        exports.add(elt.value)
    return exports


def _classify_json_fixture(rel: str, text: str) -> tuple[str, int | None, bool, str] | None:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None

    has_bench_path = bool(BENCH_HINT_RE.search(rel))
    # Pattern 1: list of case-groups [{"given": ..., "cases": [{...}, ...]}, ...]
    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
        if all(isinstance(x.get("cases"), list) for x in data):
            cases = [c for g in data for c in g["cases"] if isinstance(c, dict)]
            if cases:
                has_bench_key = any("bench" in c for c in cases)
                is_bench = has_bench_path or has_bench_key
                summary = (
                    f"{len(data)} group(s), {len(cases)} case(s)"
                    + (" with bench mode" if has_bench_key else "")
                )
                return ("json_benchmark_cases" if is_bench else "json_fixture",
                        len(cases), is_bench, summary)  # fmt: skip
        # Pattern 2: flat list of case dicts sharing input/output keys
        if len(data) >= 2:
            common = set.intersection(*(set(x.keys()) for x in data))
            matched = sorted(common & CASE_KEYS)
            if len(matched) >= 2:
                has_bench_key = "bench" in common
                is_bench = has_bench_path or has_bench_key
                summary = f"{len(data)} case(s) with keys: {', '.join(matched[:5])}"
                return ("json_benchmark_cases" if is_bench else "json_fixture",
                        len(data), is_bench, summary)  # fmt: skip

    # Pattern 3: single dict containing a non-empty "cases" list of dicts
    if isinstance(data, dict) and isinstance(data.get("cases"), list):
        cases = [c for c in data["cases"] if isinstance(c, dict)]
        if cases:
            has_bench_key = any("bench" in c for c in cases)
            is_bench = has_bench_path or has_bench_key
            summary = (
                f"1 group, {len(cases)} case(s)" + (" with bench mode" if has_bench_key else "")
            )
            return ("json_benchmark_cases" if is_bench else "json_fixture",
                    len(cases), is_bench, summary)  # fmt: skip

    if has_bench_path or any(p.lower() in local.BENCH_DIRS for p in rel.split("/")[:-1]):
        return ("json_fixture", len(data) if isinstance(data, list) else None, False,
                "JSON fixture in benchmark/perf directory")  # fmt: skip
    return None


def _is_benchmark_script(rel: str) -> bool:
    if not rel.endswith(".py"):
        return False
    top = rel.split("/")[0].lower()
    return top in local.BENCH_DIRS or bool(BENCH_SCRIPT_RE.search(rel))


def _is_json_candidate(rel: str) -> bool:
    if not rel.lower().endswith(".json"):
        return False
    parts = [p.lower() for p in rel.split("/")[:-1]]
    return any(p in JSON_DIR_HINTS or p in TEST_DIRS for p in parts) or bool(
        BENCH_HINT_RE.search(rel)
    )


def _add_evidence(
    evidence: list[EvidenceRef],
    path: str,
    kind: Any,
    symbol: str | None = None,
    line: int | None = None,
    note: str = "",
) -> None:
    if len(evidence) < MAX_EVIDENCE:
        evidence.append(EvidenceRef(path=path, kind=kind, symbol=symbol, line=line, note=note))


def discover_workload(
    repo: Path,
    *,
    repo_id: str | None = None,
    revision: str | None = None,
    config_dir: Path | None = None,
) -> WorkloadDiscoveryReport:
    """Inspect committed files of ``repo`` deterministically and offline."""
    problems = local.git_config_problems(repo)
    if problems:
        raise local.OnboardingError("Git config refused: " + "; ".join(problems))

    raw = local._git(repo, "ls-files", "-z", limit=4 * 1024 * 1024)
    all_entries = sorted(e for e in raw.split("\0") if e)
    truncated = len(all_entries) > MAX_FILES
    entries = all_entries[:MAX_FILES]

    files: list[str] = []
    skipped_symlinks = 0
    skipped_secrets = 0
    for rel in entries:
        path = repo / rel
        if _is_secret_name(rel):
            skipped_secrets += 1
            continue
        if path.is_symlink() or not local._inside(repo, path):
            skipped_symlinks += 1
            continue
        files.append(rel)

    constraints: list[str] = []
    unknowns: list[str] = []
    evidence: list[EvidenceRef] = []
    if truncated:
        constraints.append(f"committed file scan truncated at {MAX_FILES} entries")
    if skipped_symlinks:
        constraints.append(f"skipped {skipped_symlinks} symlink or out-of-repo path(s)")
    if skipped_secrets:
        constraints.append(f"excluded {skipped_secrets} secret-named file(s) from scanning")

    # Manifests & docs
    manifests = [
        f
        for f in files
        if "/" not in f and (f in MANIFEST_SET or re.fullmatch(r"requirements.*\.txt", f))
    ]
    for m in manifests[:10]:
        _add_evidence(evidence, m, "manifest", note="packaging or dependency manifest")

    docs = [
        f
        for f in files
        if (
            ("/" not in f and f.lower().startswith("readme"))
            or (f.startswith("docs/") and f.lower().endswith((".md", ".rst")))
        )
    ][:MAX_DOCS]

    # Existing workloads (committed or saved non-template Studio config)
    existing_workloads: list[str] = []
    input_sources: list[InputSource] = []
    for rel in files:
        base = rel.rsplit("/", 1)[-1]
        if base in ("workload.py", "perfpilot.toml"):
            existing_workloads.append(rel)
            _, size, _ = _read_text_safe(repo, rel)
            input_sources.append(
                InputSource(
                    path=rel,
                    format="existing_workload",
                    size_bytes=size,
                    relevance="high",
                    summary="committed workload or PerfPilot config",
                )
            )
            _add_evidence(evidence, rel, "existing_workload", note="committed workload file")

    if config_dir is not None and (config_dir / "workload.py").is_file():
        cfg_wl = config_dir / "workload.py"
        if not cfg_wl.is_symlink():
            try:
                wl_text = cfg_wl.read_text(encoding="utf-8")
                if local.TEMPLATE_MARKER not in wl_text:
                    label = f"{local.CONFIGS}/{config_dir.name}/workload.py"
                    existing_workloads.append(label)
                    _add_evidence(
                        evidence, label, "existing_workload", note="saved non-template workload"
                    )
            except (OSError, UnicodeDecodeError):
                pass

    # Packages & top-level modules
    packages = _package_roots(files)
    package_names = {p.split("/")[-1] for p in packages}
    top_modules = sorted(
        f for f in files if "/" not in f and f.endswith(".py") and f != "setup.py"
    )
    for mod in top_modules:
        package_names.add(mod[:-3])

    # Benchmark scripts
    adapter_candidates: list[AdapterCandidate] = []
    bench_symbols: set[str] = set()
    bench_callables: list[CandidateEntrypoint] = []
    bench_scripts = [f for f in files if _is_benchmark_script(f)][:20]
    oversized_skipped = 0
    for rel in bench_scripts:
        text, size, err = _read_text_safe(repo, rel)
        if err == "oversized":
            oversized_skipped += 1
        tree = _parse_ast(text)
        script_constraints = _detect_script_constraints(tree) if tree else []
        imported = _imported_symbols(tree, package_names) if tree else set()
        bench_symbols |= imported
        data_refs = _referenced_data_files(tree) if tree else []
        callables: list[str] = []
        if tree:
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                    node.name.startswith(("bench_", "time_", "run_")) or node.name == "main"
                ):
                    callables.append(node.name)
                    bench_callables.append(
                        CandidateEntrypoint(
                            module=_module_name(rel, packages),
                            symbol=node.name,
                            kind="benchmark_callable",
                            source_path=rel,
                            line=node.lineno,
                            signature=_signature(node),
                            relevance="high",
                            reason="upstream benchmark script callable",
                        )
                    )
        summary_parts = []
        if callables:
            summary_parts.append(f"callables: {', '.join(callables[:4])}")
        if data_refs:
            summary_parts.append(f"refs: {', '.join(data_refs[:3])}")
        input_sources.append(
            InputSource(
                path=rel,
                format="benchmark_script",
                size_bytes=size,
                relevance="high" if not script_constraints else "medium",
                adapter="benchmark_script",
                summary="; ".join(summary_parts) or "upstream benchmark script",
            )
        )
        adapter_candidates.append(
            AdapterCandidate(
                adapter_id="benchmark_script",
                confidence="medium" if script_constraints else "high",
                input_paths=[rel],
                entrypoint=callables[0] if callables else None,
                constraints=script_constraints,
                reason="detected upstream benchmark Python script",
            )
        )
        _add_evidence(
            evidence,
            rel,
            "benchmark_script",
            symbol=callables[0] if callables else None,
            note="; ".join(script_constraints) if script_constraints else "benchmark script",
        )

    # JSON benchmark fixtures
    json_files = [f for f in files if _is_json_candidate(f)][:MAX_JSON_FILES]
    json_bench_paths: list[str] = []
    for rel in json_files:
        text, size, err = _read_text_safe(repo, rel)
        if err == "oversized":
            oversized_skipped += 1
        if text is None:
            continue
        classified = _classify_json_fixture(rel, text)
        if classified is None:
            continue
        fmt, item_count, is_bench, summary = classified
        input_sources.append(
            InputSource(
                path=rel,
                format=fmt,  # type: ignore[arg-type]
                size_bytes=size,
                item_count=item_count,
                relevance="high" if is_bench else "medium",
                adapter="json_case_suite" if is_bench else None,
                summary=summary,
            )
        )
        if is_bench:
            json_bench_paths.append(rel)
            adapter_candidates.append(
                AdapterCandidate(
                    adapter_id="json_case_suite",
                    confidence="high",
                    input_paths=[rel],
                    constraints=[],
                    reason=f"structured JSON benchmark case suite ({summary})",
                )
            )
        _add_evidence(evidence, rel, "benchmark_fixture", note=summary)

    # Test scan: pytest-benchmark & imported symbols
    test_files = [f for f in files if TEST_FILE_RE.search(f)][:MAX_TEST_AST_FILES]
    test_symbols: set[str] = set()
    pytest_bench_paths: list[str] = []
    for rel in test_files:
        text, size, err = _read_text_safe(repo, rel)
        if err == "oversized":
            oversized_skipped += 1
        tree = _parse_ast(text)
        if tree is None:
            continue
        test_symbols |= _imported_symbols(tree, package_names)
        bench_tests = [
            node.name
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name.startswith("test_")
            and any(a.arg == "benchmark" for a in node.args.args)
        ]
        if bench_tests:
            pytest_bench_paths.append(rel)
            input_sources.append(
                InputSource(
                    path=rel,
                    format="pytest_benchmark",
                    size_bytes=size,
                    item_count=len(bench_tests),
                    relevance="high",
                    adapter="pytest_benchmark",
                    summary=f"{len(bench_tests)} pytest-benchmark test(s)",
                )
            )
            adapter_candidates.append(
                AdapterCandidate(
                    adapter_id="pytest_benchmark",
                    confidence="high",
                    input_paths=[rel],
                    entrypoint=bench_tests[0],
                    constraints=["requires pytest-benchmark plugin or fixture shim"],
                    reason="detected pytest-benchmark tests",
                )
            )
            _add_evidence(
                evidence, rel, "test_file", symbol=bench_tests[0], note="pytest-benchmark"
            )

    if oversized_skipped:
        constraints.append(
            f"skipped {oversized_skipped} file(s) exceeding {MAX_FILE_BYTES} bytes "
            "during AST/JSON scan"
        )

    # Public API entrypoints (AST-only)
    source_py = [
        f
        for f in files
        if f.endswith(".py")
        and (
            any(f.startswith(p + "/") for p in packages)
            or f in top_modules
        )
    ][:MAX_SOURCE_AST_FILES]

    all_exports: set[str] = set()
    raw_entrypoints: list[CandidateEntrypoint] = []
    for rel in source_py:
        text, _, err = _read_text_safe(repo, rel)
        if err == "oversized":
            oversized_skipped += 1
        tree = _parse_ast(text)
        if tree is None:
            continue
        all_exports |= _extract_all(tree)
        mod = _module_name(rel, packages)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("_"):
                    continue
                raw_entrypoints.append(
                    CandidateEntrypoint(
                        module=mod,
                        symbol=node.name,
                        kind="function",
                        source_path=rel,
                        line=node.lineno,
                        signature=_signature(node),
                        relevance="low",
                        reason="public module function",
                    )
                )
            elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                methods = [
                    m
                    for m in node.body
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and (m.name in KEY_METHODS or not m.name.startswith("_"))
                ]
                chosen_methods = [m for m in methods if m.name in KEY_METHODS][:3] or methods[:2]
                raw_entrypoints.append(
                    CandidateEntrypoint(
                        module=mod,
                        symbol=node.name,
                        kind="class",
                        source_path=rel,
                        line=node.lineno,
                        signature=None,
                        relevance="low",
                        reason="public class",
                    )
                )
                for method in chosen_methods:
                    raw_entrypoints.append(
                        CandidateEntrypoint(
                            module=mod,
                            symbol=f"{node.name}.{method.name}",
                            kind="method",
                            source_path=rel,
                            line=method.lineno,
                            signature=_signature(method),
                            relevance="low",
                            reason="public class method",
                        )
                    )

    # Score relevance deterministically
    scored: list[CandidateEntrypoint] = []
    seen_ep: set[tuple[str, str]] = set()
    for ep in raw_entrypoints:
        key = (ep.module, ep.symbol)
        if key in seen_ep:
            continue
        seen_ep.add(key)
        base_sym = ep.symbol.split(".")[0]
        in_bench = base_sym in bench_symbols or ep.symbol in bench_symbols
        in_all = base_sym in all_exports
        in_tests = base_sym in test_symbols or ep.symbol in test_symbols
        if in_bench:
            rel_score: Relevance = "high"
            reason = "referenced by upstream benchmark script"
        elif in_all and in_tests:
            rel_score = "high"
            reason = "exported in __all__ and imported by tests"
        elif in_all or in_tests:
            rel_score = "medium"
            reason = "exported in __all__" if in_all else "imported by tests"
        else:
            rel_score = "low"
            reason = ep.reason
        scored.append(ep.model_copy(update={"relevance": rel_score, "reason": reason}))

    scored.sort(key=lambda e: (RELEVANCE_RANK[e.relevance], e.module, e.symbol))
    entrypoints = (bench_callables[:6] + scored)[:MAX_ENTRYPOINTS]

    for ep in entrypoints:
        if ep.relevance in ("high", "medium") and ep.kind != "benchmark_callable":
            _add_evidence(
                evidence, ep.source_path, "public_api", symbol=ep.symbol, line=ep.line,
                note=ep.reason,
            )  # fmt: skip

    # Final status, confidence, preferred source, unknowns
    has_json_adapter = any(a.adapter_id == "json_case_suite" for a in adapter_candidates)
    script_adapters = [a for a in adapter_candidates if a.adapter_id == "benchmark_script"]
    has_pytest_bench = any(a.adapter_id == "pytest_benchmark" for a in adapter_candidates)

    if has_json_adapter:
        status: Any = "discoverable_adapter"
        preferred_source: Any = "upstream_benchmark_fixture"
        confidence: Relevance = "high"
        summary = (
            f"Found {len(json_bench_paths)} structured JSON benchmark suite(s)"
            + (f" and {len(script_adapters)} benchmark script(s)" if script_adapters else "")
            + "."
        )
    elif script_adapters or has_pytest_bench:
        status = "discoverable_adapter"
        preferred_source = "upstream_benchmark_script"
        unconstrained = any(not a.constraints for a in script_adapters)
        confidence = "high" if (unconstrained or has_pytest_bench) else "medium"
        summary = (
            f"Found {len(script_adapters)} benchmark script(s) and "
            f"{len(pytest_bench_paths)} pytest-benchmark file(s)."
        )
        if script_adapters and not unconstrained:
            unknowns.append(
                "Detected benchmark script(s) have CLI, subprocess, or network constraints; "
                "review before adapting."
            )
    elif entrypoints:
        status = "discoverable_needs_generation"
        preferred_source = "public_api_and_tests"
        matched_tests = any(
            ep.symbol.split(".")[0] in test_symbols or ep.symbol in test_symbols
            for ep in entrypoints
        )
        confidence = "medium" if matched_tests else "low"
        unknowns.append(
            "No upstream benchmark suite or script was found; representative inputs and "
            "repetition counts must be generated or authored."
        )
        summary = (
            f"No upstream benchmark suite found; discovered {len(entrypoints)} public Python "
            f"entrypoint candidate(s) for workload generation."
        )
    else:
        status = "undiscoverable"
        preferred_source = "none"
        confidence = "low"
        unknowns.append(
            "No upstream benchmark suite or public Python API entrypoint was discoverable."
        )
        summary = "No representative workload or public Python entrypoint could be discovered."

    return WorkloadDiscoveryReport(
        repository_id=repo_id,
        revision=revision,
        status=status,
        confidence=confidence,
        preferred_source=preferred_source,
        committed_files_scanned=len(files),
        truncated=truncated,
        entrypoints=entrypoints,
        input_sources=input_sources,
        adapter_candidates=adapter_candidates,
        manifests=manifests,
        docs=docs,
        existing_workloads=existing_workloads,
        constraints=constraints,
        unknowns=unknowns,
        evidence=evidence,
        summary=summary,
    )
