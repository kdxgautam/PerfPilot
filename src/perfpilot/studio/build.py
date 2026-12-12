"""Build one reviewed local-repository image as a supervised Studio child (M22).

Usage: ``python -m perfpilot.studio.build --root R --id ID --plan-sha256 S``

The plan is recomputed from the saved files and the pinned Git snapshot and must match the
SHA-256 the operator approved. The context is exactly the Dockerfile plus ``source/`` from
``git archive``. The classic build API is used without build arguments, secrets, mounts or
privileged mode. Output is perfpilot.cli.v1 JSONL so Studio streams it like any CLI job.
Exit codes follow the CLI: 0 built, 5 refused, 6 build or Docker failure, 130 cancelled.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from perfpilot.studio import local

SCHEMA = "perfpilot.cli.v1"
MAX_EVENTS = 400


def emit(kind: str, **fields: Any) -> None:
    print(json.dumps({"schema": SCHEMA, "type": kind, **fields}), flush=True)


def stage(status: str, **fields: Any) -> None:
    emit("event", source="cli", event={"event": "command_stage", "stage": "image_build",
         "status": status, "at": datetime.now(UTC).isoformat(), **fields})  # fmt: skip


def result(code: int, **payload: Any) -> int:
    emit("result", command="studio build", exit_code=code, result=payload)
    return code


def _inspect(reference: str) -> dict[str, Any] | None:
    from perfpilot.studio.repositories import inspect_image

    return inspect_image(reference)


def run(root: Path, repo_id: str, plan_sha256: str, client_factory: Any = None) -> int:
    try:
        plan = local.build_plan(root, repo_id, _inspect)
    except local.OnboardingError as error:
        return result(5, error=f"Build refused: {error}")
    if plan["plan_sha256"] != plan_sha256:
        return result(5, error="Build refused: the plan changed after review; review it again")
    context, _ = local.build_context(root, repo_id)
    emit("notice", message=f"Building {plan['tag']} from {plan['source']} @ {plan['revision'][:12]}"
         f" ({plan['context_files']} files, {plan['context_bytes']:,} bytes)")  # fmt: skip
    stage("started", reason=plan["tag"])
    if client_factory is None:
        import docker

        def client_factory() -> Any:
            return docker.from_env(timeout=local.BUILD_TIMEOUT)

    deadline = time.monotonic() + local.BUILD_TIMEOUT
    tail = ""
    events = 0
    try:
        with closing(client_factory()) as client:
            stream = client.api.build(
                fileobj=io.BytesIO(context),
                custom_context=True,
                tag=plan["tag"],
                rm=True,
                forcerm=True,
                pull=False,
                decode=True,
                timeout=local.BUILD_TIMEOUT,
                container_limits={"memory": local.BUILD_MEMORY, "memswap": local.BUILD_MEMORY},
                labels={
                    "io.perfpilot.local-build": repo_id,
                    "io.perfpilot.revision": plan["revision"],
                },
            )
            for message in stream:
                text = str(message.get("stream") or message.get("status") or "")
                tail = (tail + text)[-4096:]
                line = text.strip()
                if line and events < MAX_EVENTS and line.startswith("Step "):
                    events += 1
                    stage("progress", reason=line[:200])
                if "error" in message:
                    stage("failed", reason=str(message["error"])[:300])
                    return result(6, error="Docker build failed: " + str(message["error"])[:500],
                                  log_tail=tail[-2000:])  # fmt: skip
                if time.monotonic() > deadline:
                    stage("failed", reason="timeout")
                    return result(6, error=f"Build exceeded {local.BUILD_TIMEOUT} s; stopped",
                                  log_tail=tail[-2000:])  # fmt: skip
            image_id = str(client.images.get(plan["tag"]).id)
    except KeyboardInterrupt:
        stage("failed", reason="cancelled")
        return result(
            130,
            error="Build cancelled. Closing the build connection stops the classic builder; "
            "intermediate containers are removed (forcerm). Run `perfpilot doctor` to confirm.",
        )
    except Exception as error:  # Docker unavailable, context rejected, and similar
        stage("failed", reason=type(error).__name__)
        return result(6, error=f"{type(error).__name__}: {str(error)[:400]}", log_tail=tail[-2000:])
    before = local.saved_files(root, repo_id)["config"] or ""
    local.set_image_id(root, repo_id, image_id)
    after = local.saved_files(root, repo_id)["config"] or ""
    local.write_provenance(root, repo_id, {
        "image_id": image_id,
        "plan_sha256": plan["plan_sha256"],
        "context_sha256": plan["context_sha256"],
        "dockerfile_sha256": plan["dockerfile_sha256"],
        "revision": plan["revision"],
        "tag": plan["tag"],
        "config_sha256_before": hashlib.sha256(before.encode()).hexdigest(),
        "config_sha256_after": hashlib.sha256(after.encode()).hexdigest(),
        "built_at": datetime.now(UTC).isoformat(),
    })  # fmt: skip
    stage("completed", reason=image_id[:19])
    return result(0, status="built", image_id=image_id, tag=plan["tag"], log_tail=tail[-2000:])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="perfpilot.studio.build")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--id", required=True)
    parser.add_argument("--plan-sha256", required=True)
    args = parser.parse_args(argv)
    return run(args.root.resolve(), args.id, args.plan_sha256)


if __name__ == "__main__":
    sys.exit(main())
