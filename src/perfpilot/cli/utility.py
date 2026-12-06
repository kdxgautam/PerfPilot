"""Read-only listing and the localhost evidence viewer."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from perfpilot.cli.codes import ExitCode, UsageError
from perfpilot.cli.output import Reporter
from perfpilot.cli.replay import open_bundle, read

RUN_ID = re.compile(r"^[0-9a-f]{32}$")


def local_runs(root: Path) -> list[dict[str, Any]]:
    """Workflow results written by the CLI. Other result files fail validation and are skipped."""
    from pydantic import ValidationError

    from perfpilot.schemas.optimization import WorkflowResult

    rows = []
    for path in sorted(root.glob("*/*/*/result.json")):
        run = path.parent.name
        if not RUN_ID.fullmatch(run) or path.parent.parent.name != run or path.is_symlink():
            continue
        try:
            result = WorkflowResult.model_validate_json(path.read_text())
        except (OSError, ValidationError, ValueError):
            continue
        rows.append(
            {
                "source": "local_cli_run",
                "run_id": result.run_id,
                "task": path.parent.parent.parent.name,
                "status": result.status,
                "final_verdict": result.final_verdict,
                "final_speedup": result.final_speedup,
                "provider": result.provider,
                "report": str(path),
            }
        )
    return rows


def runs(reporter: Reporter, bundle_path: Path, root: Path) -> int:
    bundle = open_bundle(bundle_path)
    rows = []
    for item in bundle.manifest["runs"]:
        record = read(bundle, f"runs/{item['id']}.json")
        outcome = record.get("outcome") or {}
        rows.append(
            {
                "source": "historical_bundle",
                "run_id": item["id"],
                "task": item["task"],
                "status": record.get("workflow_status"),
                "final_verdict": "accepted" if outcome.get("verified") else None,
                "final_speedup": outcome.get("speedup") if outcome.get("verified") else None,
                "provider": record.get("provider"),
                "report": None,
            }
        )
    rows += local_runs(root)
    reporter.section(
        "Runs (historical bundle runs are recorded evidence; local runs come from artifacts/cli)",
        [
            f"{r['run_id']}  {r['source']:<17} {r['task']:<24} {r['status']:<22} "
            f"final={r['final_verdict'] or '-'}"
            + (f" {r['final_speedup']:.3f}×" if r["final_speedup"] else "")
            for r in rows
        ],
    )
    reporter.result("runs", ExitCode.OK, {"runs": rows})
    return ExitCode.OK


def serve(bundle_path: Path, port: int) -> int:
    if not 1024 <= port <= 65535:
        raise UsageError("Port must be between 1024 and 65535")
    import uvicorn

    from perfpilot.api import create_app

    open_bundle(bundle_path)
    # Localhost only: the viewer serves recorded evidence and must not be exposed by default.
    uvicorn.run(create_app(bundle_path), host="127.0.0.1", port=port)
    return ExitCode.OK
