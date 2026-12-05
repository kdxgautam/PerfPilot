"""Standalone trusted profiling runner, compatible with container Python 3.10."""

from __future__ import annotations

import cProfile
import gc
import importlib.util
import inspect
import os
import stat
import sys
import sysconfig
import time
import traceback
from pathlib import Path
from typing import Any


def runtime_paths(root: str) -> dict[str, list[str]]:
    paths = sysconfig.get_paths()
    return {
        "repository": [root],
        "trusted": [str(Path(__file__).parent)],
        "third_party": sorted({paths[k] for k in ("purelib", "platlib") if paths.get(k)}),
        "standard_library": sorted({paths[k] for k in ("stdlib", "platstdlib") if paths.get(k)}),
    }


def under(path: Path, roots: list[str]) -> bool:
    return any(path.is_relative_to(Path(root)) for root in roots)


def resolve_source(
    filename: str, paths: dict[str, list[str]], settings: dict[str, Any], policy: Any
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "repository_path": None,
        "source_kind": "unknown_dynamic",
        "resolved": False,
        "potentially_editable": False,
        "resolution_reason": "unresolved runtime filename",
    }
    if filename == "~":
        return {**result, "source_kind": "builtin_native", "resolution_reason": "native symbol"}
    if (
        not filename
        or filename.startswith("<")
        or "\x00" in filename
        or "\\" in filename
        or ".." in Path(filename).parts
    ):
        return result
    root = Path(paths["repository"][0])
    path = Path(filename) if Path(filename).is_absolute() else root / filename
    relative = path.relative_to(root).as_posix() if path.is_relative_to(root) else None
    if relative is not None:
        protected = policy.matches(
            relative, [".git", *settings["protected_paths"], *settings["inaccessible_paths"]]
        )
        result["source_kind"] = "repository_protected" if protected else "repository_source"
    try:
        if relative is not None:
            policy.check_policy(relative, settings)
        # No file contents are read. Every ancestor and the leaf must be non-symlinks.
        fd = policy.open_relative("/", str(path).lstrip("/"))
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Source is not a regular single-link file")
        finally:
            os.close(fd)
    except (OSError, ValueError):
        result["resolution_reason"] = "missing, inaccessible or unsafe source path"
        return result
    result.update(resolved=True, resolution_reason="resolved container file")
    if relative is not None:
        result["repository_path"] = relative
        try:
            policy.check_policy(relative, settings, write=True)
            result["potentially_editable"] = True
        except ValueError:
            pass
    elif under(path, paths["trusted"]):
        result["source_kind"] = "trusted_infrastructure"
    elif under(path, paths["third_party"]):
        result["source_kind"] = "third_party"
    elif under(path, paths["standard_library"]):
        result["source_kind"] = "standard_library"
    else:
        result.update(resolved=False, resolution_reason="outside known source roots")
    return result


def profile_stats(profile: cProfile.Profile) -> dict[tuple[str, int, str], Any]:
    """Build pstats-format statistics from raw cProfile entries.

    ``snapshot_stats`` assigns one row per ``(file, line, name)`` label, so code objects
    sharing a label (e.g. two lambdas on one line) overwrite each other while their
    caller edges are summed. Here colliding rows and edges are summed, as ``pstats``
    ``add`` does for identical labels.
    """
    entries = profile.getstats()
    profiled = {id(entry.code) for entry in entries}
    stats: dict[tuple[str, int, str], Any] = {}
    for entry in entries:
        func = cProfile.label(entry.code)
        nc = entry.callcount
        cc = nc - entry.reccallcount
        if func in stats:
            prev = stats[func]
            stats[func] = (
                prev[0] + cc,
                prev[1] + nc,
                prev[2] + entry.inlinetime,
                prev[3] + entry.totaltime,
                prev[4],
            )
        else:
            stats[func] = cc, nc, entry.inlinetime, entry.totaltime, {}
    for entry in entries:
        func = cProfile.label(entry.code)
        for subentry in entry.calls or ():
            if id(subentry.code) not in profiled:
                continue
            callers = stats[cProfile.label(subentry.code)][4]
            nc = subentry.callcount
            values = nc, nc - subentry.reccallcount, subentry.inlinetime, subentry.totaltime
            if func in callers:
                values = tuple(a + b for a, b in zip(callers[func], values))
            callers[func] = values
    return stats


def main() -> None:
    import json

    import measurement_runner  # type: ignore[import-not-found]
    import profile_analysis  # type: ignore[import-not-found]
    import source_policy  # type: ignore[import-not-found]

    settings = json.loads(Path(__file__).with_name("settings.json").read_text())
    config = settings["profile"]
    paths = runtime_paths(os.getcwd())
    report: dict[str, Any] = {
        "protocol": "m3-profile-v1",
        "report_complete": True,
        "workload_completed": False,
        "profile_started": False,
        "requested_invocations": config["invocations"],
        "completed_invocations": 0,
        "conditions": {},
        "runtime_paths": paths,
        "profiler": {
            "name": "cProfile",
            "timer": "default elapsed high-resolution timer",
            "builtins": True,
            "subcalls": True,
            "thread_scope": "calling_thread",
            "gc_enabled": settings["gc_enabled"],
            "python_version": sys.version,
        },
        "import_seconds": 0.0,
        "profile_elapsed_seconds": 0.0,
        "setup_seconds": 0.0,
        "analysis_seconds": 0.0,
        "report_bytes": 0,
        "error": None,
    }
    profile = cProfile.Profile(subcalls=True, builtins=True)
    previous_gc = gc.isenabled()
    start = time.perf_counter()
    try:
        report["conditions"] = measurement_runner.conditions(settings["environment"])
        sys.path.insert(1, os.getcwd())
        spec = importlib.util.spec_from_file_location(
            "perfpilot_workload", Path(__file__).with_name("workload.py")
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        function = getattr(module, settings["callable"])
        if (
            not callable(function)
            or inspect.iscoroutinefunction(function)
            or inspect.isasyncgenfunction(function)
        ):
            raise ValueError("Profiling requires a synchronous callable")
        report["import_seconds"] = time.perf_counter() - start
        gc.enable() if settings["gc_enabled"] else gc.disable()
        report["profile_started"] = True
        start = time.perf_counter()
        try:
            profile.enable()
            for _ in range(config["invocations"]):
                profile.disable()
                if settings.get("setup_callable"):
                    setup_start = time.perf_counter()
                    getattr(module, settings["setup_callable"])()
                    report["setup_seconds"] += time.perf_counter() - setup_start
                profile.enable()
                function()
                report["completed_invocations"] += 1
        finally:
            profile.disable()
            report["profile_elapsed_seconds"] = (
                time.perf_counter() - start - report["setup_seconds"]
            )
        report["workload_completed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()[-4096:]
        if not report["profile_started"]:
            report["import_seconds"] = time.perf_counter() - start
    finally:
        profile.disable()
        gc.enable() if previous_gc else gc.disable()
    start = time.perf_counter()
    stats = profile_stats(profile) if report["profile_started"] else {}
    locations = {
        key[0]: resolve_source(key[0], paths, settings["policy"], source_policy) for key in stats
    }
    report.update(profile_analysis.convert_stats(stats, locations))
    # Include graph conversion/retention time; final encoding and writing remain in command time.
    original = dict(report)
    profile_analysis.bounded_report(dict(original), config)
    report["analysis_seconds"] = time.perf_counter() - start
    data = profile_analysis.bounded_report(report, config)
    with open(sys.argv[1], "wb") as stream:
        stream.write(data)
    if not report["workload_completed"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
