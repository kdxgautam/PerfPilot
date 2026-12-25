"""Trusted container runner. Standard library except pytest during correctness execution.

This protects files, not execution integrity against arbitrary malicious imported Python.
"""

from __future__ import annotations

import gc
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import timeit
import traceback
from pathlib import Path
from typing import Any

PROTOCOL = "m2-v1"
_OUTCOME_SEVERITY = {"pass": 0, "skip": 1, "xfail": 2, "xpass": 3, "fail": 4, "error": 5}


def conditions(expected: dict[str, str]) -> dict[str, Any]:
    actual = {key: os.environ.get(key) for key in expected}
    if (
        actual != expected
        or sys.flags.ignore_environment
        or sys.flags.isolated
        or sys.flags.optimize
    ):
        raise ValueError("Interpreter did not honor the configured environment")
    probe = 'print(hash("perfpilot-seed-probe"))'
    child = subprocess.check_output([sys.executable, "-B", "-s", "-c", probe], text=True)
    if int(child.strip()) != hash("perfpilot-seed-probe"):
        raise ValueError("Hash seed was not honored")
    return {
        "python": sys.version,
        "executable": sys.executable,
        "flags": {
            name: getattr(sys.flags, name)
            for name in ("ignore_environment", "isolated", "no_user_site", "dont_write_bytecode")
        },
        "environment": actual,
        "hash_probe": int(child.strip()),
    }


class Reporter:
    def __init__(self, pytest: Any) -> None:
        self.collected: list[str] = []
        self.events: list[dict[str, Any]] = []
        self.collection_errors: list[str] = []
        self.deselected: list[str] = []
        self.finished = False
        self.exit_code: int | None = None
        # Fold repeated call reports from unittest.TestCase.subTest conservatively.
        self._call_index: dict[str, int] = {}
        # Register a hookwrapper without requiring pytest for performance runs.
        pytest.hookimpl(hookwrapper=True)(type(self).make_report)
        self.pytest_runtest_makereport = self.make_report

    def make_report(self, item: Any, call: Any) -> Any:
        result = yield
        report = result.get_result()
        kind = report.outcome
        fingerprint = None
        if hasattr(report, "wasxfail"):
            kind = "xfail" if report.skipped else "xpass"
        elif report.failed and str(report.longrepr).startswith("[XPASS(strict)]"):
            kind = "xpass"
        elif report.failed:
            kind = (
                "fail"
                if call.when == "call"
                and call.excinfo is not None
                and isinstance(call.excinfo.value, AssertionError)
                else "error"
            )
            if call.excinfo is not None:
                message = type(call.excinfo.value).__name__ + ":" + str(call.excinfo.value)
                message = re.sub(r"0x[0-9a-fA-F]+", "0xADDRESS", message)
                fingerprint = hashlib.sha256(message.encode()).hexdigest()
        elif report.passed:
            kind = "pass"
        elif report.skipped:
            kind = "skip"
        event = {
            "node_id": report.nodeid,
            "phase": call.when,
            "outcome": kind,
            "fingerprint": fingerprint,
            "detail": str(report.longrepr or "")[:8192],
        }
        if call.when == "call" and report.nodeid in self._call_index:
            idx = self._call_index[report.nodeid]
            existing = self.events[idx]
            if _OUTCOME_SEVERITY.get(kind, 5) > _OUTCOME_SEVERITY.get(existing["outcome"], 5):
                self.events[idx] = event
        else:
            if call.when == "call":
                self._call_index[report.nodeid] = len(self.events)
            self.events.append(event)

    def pytest_collection_finish(self, session: Any) -> None:
        self.collected = [item.nodeid for item in session.items]

    def pytest_collectreport(self, report: Any) -> None:
        if report.failed:
            self.collection_errors.append(str(report.longrepr)[:8192])

    def pytest_deselected(self, items: Any) -> None:
        self.deselected.extend(item.nodeid for item in items)

    def pytest_sessionfinish(self, session: Any, exitstatus: Any) -> None:
        self.finished = True
        self.exit_code = int(exitstatus)


def main() -> None:
    mode, report_path, selection = sys.argv[1:4]
    settings = json.loads(Path(__file__).with_name("settings.json").read_text())
    evidence: dict[str, Any] = {"protocol": PROTOCOL, "mode": mode, "complete": False}
    # Explicit repository imports while keeping the trusted runner first in sys.path.
    sys.path.insert(1, os.getcwd())
    try:
        evidence["conditions"] = conditions(settings["environment"])
        if mode == "correctness":
            import pytest

            reporter = Reporter(pytest)
            code = pytest.main(
                [
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "-o",
                    "addopts=",
                    *settings["tests"][int(selection)],
                ],
                plugins=[reporter],
            )
            evidence.update(
                collected=reporter.collected,
                events=reporter.events,
                collection_errors=reporter.collection_errors,
                deselected=reporter.deselected,
                exit_code=int(code),
                complete=reporter.finished and reporter.exit_code == int(code),
            )
        elif mode == "performance":
            performance = settings["performance"]
            if performance["method"] == "callable":
                spec = importlib.util.spec_from_file_location(
                    "perfpilot_workload", Path(__file__).with_name("workload.py")
                )
                assert spec is not None and spec.loader is not None
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                function = getattr(module, settings["callable"])
                setup_name = settings.get("setup_callable")
                gc.enable() if performance["gc_enabled"] else gc.disable()
                if setup_name:
                    setup = getattr(module, setup_name)
                    setup_seconds = 0.0
                    aggregate = 0.0
                    completed = 0
                    for index in range(performance["iterations"]):
                        if index == 0 or performance.get("setup_each_iteration", False):
                            started = time.perf_counter()
                            setup()
                            setup_seconds += time.perf_counter() - started
                        started = time.perf_counter()
                        function()
                        aggregate += time.perf_counter() - started
                        completed += 1
                    elapsed = aggregate / completed
                    evidence.update(
                        setup_callable=setup_name,
                        setup_each_iteration=performance.get("setup_each_iteration", False),
                        setup_seconds=setup_seconds,
                        aggregate_seconds=aggregate,
                        completed_invocations=completed,
                    )
                else:
                    # timeit disables GC while timing; its untimed setup re-enables it when the
                    # configuration requests GC, so the reported condition matches execution.
                    aggregate = timeit.Timer(
                        function, setup=gc.enable if performance["gc_enabled"] else "pass"
                    ).timeit(number=performance["iterations"])
                    elapsed = aggregate / performance["iterations"]
                    evidence.update(
                        setup_seconds=0.0,
                        aggregate_seconds=aggregate,
                        completed_invocations=performance["iterations"],
                    )
            else:
                start = time.perf_counter()
                subprocess.run(settings["command"], check=True)
                elapsed = time.perf_counter() - start
            evidence.update(
                seconds=elapsed,
                complete=True,
                method=performance["method"],
                iterations=performance["iterations"],
                gc_enabled=performance["gc_enabled"]
                if performance["method"] == "callable"
                else None,
            )
        else:
            raise ValueError("Unknown runner mode")
    except BaseException:
        evidence["error"] = traceback.format_exc()[-8192:]
    # Host precreates this bounded-retrieval file; no replacement or rename.
    with open(report_path, "w") as stream:
        json.dump(evidence, stream, allow_nan=False)
    if evidence.get("error"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
