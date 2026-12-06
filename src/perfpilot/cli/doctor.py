"""Read-only prerequisite checks. No pulls, builds, provider calls or ledger writes."""

from __future__ import annotations

import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

from perfpilot.cli.codes import ExitCode
from perfpilot.cli.output import Reporter
from perfpilot.cli.settings import LLM_LEDGER, Paths, credential_presence, resolve_paths
from perfpilot.cli.tasks import TASKS, build_spec


def check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"check": name, "status": status, "detail": detail}


def bundle_check(path: Path) -> dict[str, str]:
    from fastapi import HTTPException

    from perfpilot.api.app import Bundle

    try:
        bundle = Bundle(path)
        for name in bundle.manifest["files"]:
            bundle.read(name)
    except (OSError, ValueError, KeyError, HTTPException) as error:
        return check("evidence bundle", "fail", f"{path}: {type(error).__name__}")
    return check(
        "evidence bundle",
        "ok",
        f"{path}: {len(bundle.runs)} recorded runs, {len(bundle.manifest['files'])} hashed files",
    )


def ledger_check(path: Path = LLM_LEDGER) -> dict[str, str]:
    if not path.is_file():
        return check("LLM ledger", "info", f"{path} absent")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            exposure = db.execute(
                "SELECT coalesce(sum(coalesce(settled,reserved)),0) FROM attempts"
            ).fetchone()[0]
    except sqlite3.Error as error:
        return check("LLM ledger", "warn", f"unreadable read-only: {type(error).__name__}")
    return check("LLM ledger", "info", f"cumulative exposure ${exposure:.4f} of $20 (read-only)")


def writable_root(root: Path) -> dict[str, str]:
    probe = root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    ok = os.access(probe, os.W_OK)
    return check(
        "CLI artifact root",
        "ok" if ok else "fail",
        f"{root} ({'writable' if ok else 'not writable'})",
    )


async def docker_checks(artifacts: Path) -> list[dict[str, str]]:
    import docker
    from docker.errors import DockerException

    from perfpilot.cli.execute import _verification_status

    try:
        with closing(docker.from_env(timeout=10)) as client:
            client.ping()
            version = client.version().get("Version", "unknown")
            leftovers = client.containers.list(
                all=True, filters={"label": "io.perfpilot.environment"}
            )
    except (DockerException, OSError) as error:
        return [check("Docker daemon", "fail", f"unavailable: {type(error).__name__}")]
    rows = [
        check("Docker daemon", "ok", f"reachable, server {version}"),
        check(
            "leftover containers",
            "ok" if not leftovers else "warn",
            f"{len(leftovers)} PerfPilot-labelled container(s)",
        ),
    ]
    for task in TASKS.values():
        spec = build_spec(task.id, artifacts)
        try:
            states = {p: await _verification_status(spec, p) for p in ("verify", "profile")}
        except Exception as error:
            rows.append(check(f"task {task.id}", "warn", f"probe failed: {type(error).__name__}"))
            continue
        if not states["verify"]["original_present"]:
            status = "fail" if task.kind == "local_fixture" else "warn"
            rows.append(
                check(f"task {task.id}", status, f"base image {task.image} absent; no pulls")
            )
            continue
        prepared = [p for p, s in states.items() if s["prepared_present"]]
        missing = [p for p, s in states.items() if not s["prepared_present"]]
        if not missing:
            detail = "base and prepared images present for verify and profile"
        elif task.kind == "local_fixture":
            detail = f"local preparation will run for: {', '.join(missing)} (allowed, no pulls)"
        else:
            detail = f"approval required for new preparation: {', '.join(missing)}"
        rows.append(
            check(
                f"task {task.id}",
                "ok" if not missing or task.kind == "local_fixture" else "warn",
                detail + (f"; ready: {', '.join(prepared)}" if prepared and missing else ""),
            )
        )
    return rows


async def doctor(reporter: Reporter, paths: Paths | None = None) -> int:
    paths = paths or resolve_paths()
    checkout = (paths.root / "pyproject.toml").is_file() and (paths.root / "src/perfpilot").is_dir()
    rows = [
        check(
            "Python",
            "ok" if sys.version_info[:2] == (3, 12) else "fail",
            sys.version.split()[0],
        ),
        check(
            "root",
            "ok" if checkout else "info",
            f"{paths.root}"
            + ("" if checkout else " (not a repository checkout; pass --root or explicit paths)"),
        ),
        check(
            "resolved paths",
            "info",
            f"bundle {paths.bundle} · artifacts {paths.artifacts} · "
            f"settings {paths.settings} · ledger {paths.ledger}",
        ),
        writable_root(paths.artifacts),
        bundle_check(paths.bundle),
        ledger_check(paths.ledger),
    ]
    rows += await docker_checks(paths.artifacts)
    presence = credential_presence(paths.settings)
    rows.append(
        check(
            "credentials (presence only)",
            "info",
            f"from environment and {paths.settings.name}: "
            + ", ".join(f"{k}: {'set' if v else 'absent'}" for k, v in presence.items()),
        )
    )
    rows.append(
        check(
            "live optimization",
            "info",
            "sympy__sympy-26063 only, with an approved single-use authorization manifest",
        )
    )
    failed = any(r["status"] == "fail" for r in rows)
    code = ExitCode.INFRASTRUCTURE if failed else ExitCode.OK
    marks = {"ok": "✓", "warn": "!", "fail": "✗", "info": "·"}
    reporter.section(
        "PerfPilot doctor", [f"{marks[r['status']]} {r['check']}: {r['detail']}" for r in rows]
    )
    payload: dict[str, Any] = {"checks": rows, "healthy": not failed, "paths": paths.describe()}
    reporter.result("doctor", code, payload)
    return code
