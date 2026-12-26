"""Deterministic one-click orchestration under an approved parent plan (M23).

Usage: ``python -m perfpilot.studio.orchestrate --root R --artifacts A --parent P``

One supervised process runs the existing commands in order and streams perfpilot.cli.v1
JSONL: the build child, ``repo prepare``, ``repo check``, ``repo index``, ``optimize --live``
and the M22.1 report. It approves child manifests only through ``parent.authorize_child``. No
model is called here; the existing live workflow does all model work.

Every stage first enforces the deadline and cancellation, then re-checks that the approved
inputs are unchanged. A failure ends the parent; unused children are invalidated, consumed
reservations are kept, and the final result names the blocker and the recovery action.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from perfpilot.studio import local, parent, repositories

SCHEMA = "perfpilot.cli.v1"
STAGES = ("inputs", "image", "register", "derived", "environment", "index", "preflight",
          "optimization", "report")  # fmt: skip
CHILD_GRACE_SECONDS = 200.0


class Cancelled(parent.ParentError):
    kind = "cancelled"
    recovery = "Cancelled by the operator. Create a new parent plan to run again."


class StageFailed(parent.ParentError):
    kind = "stage_failed"
    recovery = (
        "Fix the reported problem, then create a new parent plan; valid artifacts are reused."
    )


def emit(kind: str, **fields: Any) -> None:
    print(json.dumps({"schema": SCHEMA, "type": kind, **fields}), flush=True)


class Runner:
    """Runs one child command at a time, forwards its JSONL, and passes on SIGINT."""

    def __init__(self) -> None:
        self.cancelled = False
        self.current: subprocess.Popen[bytes] | None = None

    def cancel(self) -> None:
        if not self.cancelled:
            self.cancelled = True
            if self.current is not None and self.current.poll() is None:
                self.current.send_signal(signal.SIGINT)  # the child's own cleanup protocol

    def run(self, argv: Sequence[str], stage: str, deadline: float) -> tuple[int, dict[str, Any]]:
        if self.cancelled:
            raise Cancelled("Cancelled before the next step started")
        proc = subprocess.Popen(  # noqa: S603 - fixed server-built argv, no shell
            list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env={**os.environ, "PYTHONUNBUFFERED": "1", "NO_COLOR": "1"},
        )  # fmt: skip
        self.current = proc
        assert proc.stdout is not None
        result: dict[str, Any] = {}
        buffer = b""
        expired = False
        signalled_at: float | None = None
        try:
            while True:
                now = time.monotonic()
                if now > deadline and not expired and proc.poll() is None:
                    expired = True
                    proc.send_signal(signal.SIGINT)
                    signalled_at = now
                if self.cancelled and signalled_at is None:
                    signalled_at = now
                if signalled_at is not None and now - signalled_at > CHILD_GRACE_SECONDS:
                    proc.kill()  # cleanup window exhausted; reported, never hidden
                ready, _, _ = select.select([proc.stdout], [], [], 0.5)
                if ready:
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    buffer += chunk
                    while b"\n" in buffer:
                        raw, buffer = buffer.split(b"\n", 1)
                        result = self._forward(raw, stage) or result
                elif proc.poll() is not None:
                    break
            code = proc.wait()
        finally:
            self.current = None
        if self.cancelled:
            raise Cancelled(f"Cancelled during {stage}; the child exited {code} after cleanup")
        if expired:
            raise parent.Expired(
                f"The parent deadline passed during {stage}; the child was stopped"
            )
        reported = result.get("exit_code")
        return (reported if isinstance(reported, int) else code), result

    @staticmethod
    def _forward(raw: bytes, stage: str) -> dict[str, Any] | None:
        try:
            line = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(line, dict) or line.get("schema") != SCHEMA:
            return None
        if line.get("type") == "result":
            emit(
                "event",
                source="orchestrator",
                event={
                    "event": "child_result",
                    "stage": stage,
                    "command": line.get("command"),
                    "exit_code": line.get("exit_code"),
                    "at": datetime.now(UTC).isoformat(),
                },
            )
            return line
        if line.get("type") in ("event", "notice"):
            print(json.dumps(line), flush=True)
        return None


def _derived_states(target: Any) -> dict[str, dict[str, Any]]:
    from perfpilot.cli.custom import PURPOSES, preparation_environment

    async def probe() -> dict[str, dict[str, Any]]:
        return {p: await preparation_environment(target, p).preparation_status() for p in PURPOSES}

    return asyncio.run(probe())


class Orchestrator:
    def __init__(
        self,
        root: Path,
        artifacts: Path,
        parent_id: str,
        runner: Runner | None = None,
        *,
        derived_states: Callable[[Any], dict[str, dict[str, Any]]] = _derived_states,
        inspect_image: Callable[[str], dict[str, Any] | None] | None = None,
        cli_prefix: Sequence[str] = (sys.executable, "-m", "perfpilot.cli"),
        build_prefix: Sequence[str] = (sys.executable, "-m", "perfpilot.studio.build"),
        report_builder: Callable[..., dict[str, Any]] | None = None,
        differential_runner: Callable[[Any, str | None], Any] | None = None,
    ) -> None:
        self.root, self.artifacts, self.parent_id = root, artifacts, parent_id
        self.runner = runner or Runner()
        self.derived_states = derived_states
        self.inspect = inspect_image or repositories.inspect_image
        self.cli_prefix, self.build_prefix = list(cli_prefix), list(build_prefix)
        self.report_builder = report_builder
        self.differential_runner = differential_runner
        self.plan: dict[str, Any] = {}
        self.facts: dict[str, Any] = {}
        self.stage = "inputs"

    # ---------- helpers ----------
    def log(self, status: str, **fields: Any) -> None:
        record = {"event": "parent_stage", "stage": self.stage, "status": status,
                  "at": datetime.now(UTC).isoformat(), **fields}  # fmt: skip
        emit("event", source="orchestrator", event=record)
        with (parent.parent_dir(self.artifacts, self.parent_id) / "state.jsonl").open("a") as out:
            out.write(json.dumps(record) + "\n")

    def budget(self) -> dict[str, Any]:
        summary = parent.Ledger(self.artifacts).summary(self.parent_id)
        emit("event", source="orchestrator", event={"event": "parent_budget",
             "at": datetime.now(UTC).isoformat(), **{k: summary[k] for k in ("ceilings",
             "reserved", "remaining")}})  # fmt: skip
        return summary

    def track(self, child: parent.Child) -> None:
        manifest = child.root / "authorizations" / f"{child.authorization_id}.json"
        rel = manifest.resolve().relative_to(self.artifacts.resolve())
        parent.Ledger(self.artifacts).register_child(
            self.parent_id, child.authorization_id, str(rel)
        )
        self.log("child_created", child=child.authorization_id, kind=child.kind)

    def deadline(self) -> float:
        left = (
            datetime.fromisoformat(self.plan["deadline_at"]) - datetime.now(UTC)
        ).total_seconds()
        if left <= 0:
            raise parent.Expired("The parent deadline passed")
        return time.monotonic() + left

    def cli(self, *args: str) -> list[str]:
        return [*self.cli_prefix, *args, "--json", "--root", str(self.root),
                "--artifacts", str(self.artifacts)]  # fmt: skip

    def begin(self, stage: str) -> None:
        self.stage = stage
        if self.runner.cancelled:
            raise Cancelled(f"Cancelled before {stage}")
        self.deadline()
        self.check_inputs()
        self.log("started")

    @property
    def local(self) -> bool:
        return bool(self.plan["source"] == "local")

    def config_path(self) -> Path:
        return self.root / self.plan["config"]

    # ---------- identity of the approved inputs ----------
    def check_inputs(self) -> None:
        plan = self.plan
        wrong: list[str] = []
        if self.local:
            repo = local.source_for(self.root, plan["repository_id"])
            git = local.git_state(repo)
            if git.get("revision") != plan["revision"] or not git.get("clean"):
                wrong.append("repository revision or clean working tree")
            files = local.saved_files(self.root, plan["repository_id"])
            if local.sha(files["dockerfile"]) != plan["files"]["dockerfile_sha256"]:
                wrong.append("Dockerfile")
            if local.sha(files["workload"]) != plan["files"]["workload_sha256"]:
                wrong.append("workload.py")
            config = files["config"] or ""
            allowed = {plan["files"]["config_sha256"]}
            if self.facts.get("image_id"):
                allowed.add(local.sha(local._pin(self.facts["approved_config"],
                                                 self.facts["image_id"])))  # fmt: skip
            if local.sha(config) not in allowed:
                wrong.append("perfpilot.toml")
        else:
            config = self.config_path().read_text()
            if local.sha(config) != plan["files"]["config_sha256"]:
                wrong.append("perfpilot.toml")
        contract = plan["model"].get("contract_path")
        if (
            contract
            and local.sha((self.root / contract).read_text()) != plan["model"]["contract_sha256"]
        ):
            wrong.append("model contract")
        if wrong:
            raise parent.IdentityMismatch(
                "Changed after approval: " + ", ".join(wrong) + ". The run stopped."
            )

    # ---------- stages ----------
    def run(self) -> int:
        self.plan = parent.require_approved(self.artifacts, self.parent_id)
        ledger = parent.Ledger(self.artifacts)
        if ledger.state(self.parent_id) != "approved":
            raise parent.ParentError("This parent plan was already started", 409)
        ledger.set_state(self.parent_id, "running")
        if self.local:
            self.facts["approved_config"] = local.saved_files(
                self.root, self.plan["repository_id"])["config"] or ""  # fmt: skip
        self.begin("inputs")
        self.log("completed")
        self.image()
        self.register()
        target = repositories.load_target(self.root, self.artifacts, self.plan["repository_id"])
        self.derived(target)
        self.environment(target)
        index_id = self.index(target)
        child = self.preflight(target, index_id)
        run_id = self.optimize(child)
        self.differential(run_id)
        return self.report(run_id)

    def image(self) -> None:
        self.begin("image")
        plan, rid = self.plan, self.plan["repository_id"]
        if not self.local:
            pinned = plan["image"]["pinned_id"]
            found = self.inspect(pinned)
            if not found or found.get("id") != pinned:
                raise parent.IdentityMismatch(f"Pinned image {pinned[:19]}… is not present locally")
            self.facts["image_id"] = pinned
            self.log("skipped", reason="operator-built image pinned by immutable ID")
            return
        build = plan["build"]
        reused = self.reusable(build)
        if reused:
            self.facts["image_id"] = reused
            local.set_image_id(self.root, rid, reused)
            self.log("skipped", reason=f"reused {reused[:19]}… (provenance matches)")
            return
        current = local.build_plan(self.root, rid, self.inspect)
        if current["plan_sha256"] != build["plan_sha256"]:
            raise parent.IdentityMismatch("The build plan differs from the approved one")
        code, result = self.runner.run(
            [*self.build_prefix, "--root", str(self.root), "--id", rid, "--plan-sha256",
             build["plan_sha256"]], "image", self.deadline())  # fmt: skip
        if code != 0:
            raise StageFailed(
                "Docker build failed: " + str((result.get("result") or {}).get("error"))[:400]
            )
        provenance = local.read_provenance(self.root, rid) or {}
        image_id = provenance.get("image_id")
        if provenance.get("plan_sha256") != build["plan_sha256"] or not image_id:
            raise parent.IdentityMismatch("Build provenance does not match the approved plan")
        found = self.inspect(image_id)
        if not found or found.get("id") != image_id:
            raise parent.IdentityMismatch("The built image is not present under its recorded ID")
        self.facts["image_id"] = image_id
        self.log("completed", image_id=image_id)

    def reusable(self, build: dict[str, Any]) -> str | None:
        """An existing image is reused only when its provenance (written by the build child)
        matches the approved Dockerfile, snapshot and revision, and the image exists by ID."""
        rid = self.plan["repository_id"]
        provenance = local.read_provenance(self.root, rid)
        identity = local.identity(self.root, rid) or {}
        if not provenance or not build.get("reuse_image_id"):
            return None
        keys = ("dockerfile_sha256", "context_sha256", "revision", "tag")
        if any(provenance.get(k) != build.get(k) for k in keys):
            return None
        image_id = provenance.get("image_id")
        if image_id != build["reuse_image_id"] or identity.get("image_id") != image_id:
            raise parent.IdentityMismatch(
                "The image approved for reuse no longer matches its provenance"
            )
        found = self.inspect(image_id)
        if not found or found.get("id") != image_id:
            raise parent.IdentityMismatch(f"Approved image {image_id[:19]}… is not present by ID")
        return str(image_id)

    def register(self) -> None:
        self.begin("register")
        if not self.local:
            self.log("skipped", reason="built-in configuration")
            return
        state = local.status(self.root, self.plan["repository_id"])
        if not state["registered"]:
            raise StageFailed(
                "The repository did not register: "
                + (
                    state.get("config_error")
                    or (
                        "workload still contains the template marker"
                        if not state["workload_edited"]
                        else "image is not pinned"
                    )
                )  # fmt: skip
            )
        self.log("completed")

    def derived(self, target: Any) -> None:
        from perfpilot.cli.approvals import preparation_request
        from perfpilot.cli.tasks import custom_task

        self.begin("derived")
        if target.image_id != self.facts["image_id"]:
            raise parent.IdentityMismatch("The registered configuration pins a different image")
        states = self.derived_states(target)
        missing = [p for p, s in states.items() if not s.get("prepared_present")]
        allowed = set(self.plan["derived"]["purposes"])
        if not set(missing) <= allowed:
            raise parent.IdentityMismatch("Derived image preparation outside the approved purposes")
        if missing:
            folder = parent.parent_dir(self.artifacts, self.parent_id) / "derived-approvals"
            folder.mkdir(exist_ok=True)
            args: list[str] = []
            for purpose in missing:
                state = states[purpose]
                if state.get("original_image_id") != self.facts["image_id"]:
                    raise parent.IdentityMismatch(
                        f"{purpose} would derive from an unapproved image"
                    )
                request = preparation_request(custom_task(target), purpose, state, self.artifacts)
                path = folder / f"{purpose}.json"
                path.write_text(json.dumps({**request, "status": "approved"}))
                args += ["--approval", str(path)]
            code, result = self.runner.run(self.cli("repo", "prepare", "--config",
                                                    str(target.config_path), *args),
                                           "derived", self.deadline())  # fmt: skip
            if code != 0:
                raise StageFailed(
                    "Derived image preparation failed: "
                    + str((result.get("result") or {}).get("error"))[:400]
                )
            states = self.derived_states(target)
        if not all(s.get("prepared_present") for s in states.values()):
            raise StageFailed("Derived images are still missing after preparation")
        self.facts["prepared_keys"] = {p: s["prepared_key"] for p, s in states.items()}
        self.log("completed" if missing else "skipped",
                 reason="prepared " + ", ".join(missing) if missing else "all present")  # fmt: skip

    def environment(self, target: Any) -> None:
        self.begin("environment")
        argv = self.cli("repo", "check", "--config", str(target.config_path))
        code, result = self.runner.run(argv, "environment", self.deadline())
        payload = result.get("result") or {}
        if code != 0:
            raise StageFailed(
                "Repository check failed: "
                + "; ".join(
                    (payload.get("approval_request") or {}).get("problems")
                    or [str(payload.get("error"))]
                )
            )
        if payload.get("config_sha256") != target.config_sha256:
            raise parent.IdentityMismatch("Repository check ran against a different configuration")
        self.log("completed")

    def _paths(self) -> Any:
        from perfpilot.cli.settings import resolve_paths

        return resolve_paths(self.root, None, self.artifacts)

    def index(self, target: Any) -> str:
        from perfpilot.evaluation.authorization import IndexAuthorization

        self.begin("index")
        if getattr(target, "retrieval_mode", "sie") == "local":
            self.log("skipped", reason="local BM25 retrieval mode ($0)")
            return "local"
        argv = self.cli("repo", "index", "--config", str(target.config_path))
        for attempt in range(2):
            code, result = self.runner.run(argv, "index", self.deadline())
            payload = result.get("result") or {}
            if code == 0 and payload.get("index_id") and payload.get("cache_misses", 1) == 0:
                self.log("completed" if attempt else "skipped", index_id=payload["index_id"],
                         reason="all embeddings cached")  # fmt: skip
                return str(payload["index_id"])
            pending = (payload.get("approval_request") or {}).get("authorization_id")
            if attempt or code != 5 or not pending:
                raise StageFailed("Index readiness failed: " + str(payload.get("error"))[:400])
            artifact_root = Path(target.spec.environment.artifact_dir)
            child = parent.Child(artifact_root, pending, IndexAuthorization, "indexing")
            self.track(child)
            expected = {
                "kind": "perfpilot_index_authorization", "task": target.id,
                "repository": target.spec.repository, "revision": target.spec.revision,
                "config_sha256": target.config_sha256, "spec_sha256": target.spec_sha256,
                "original_image_id": target.image_id,
                "snapshot_image_key": self.facts["prepared_keys"]["snapshot"],
                "artifact_root": str(artifact_root),
                "retrieval_store": str(self._paths().retrieval.resolve()),
                "approved_index_runs": 1,
            }  # fmt: skip
            granted = parent.authorize_child(self.artifacts, self.plan, child, expected,
                                             lambda a: a.max_new_usd)  # fmt: skip
            self.log("authorized", child=pending, reserved_usd=granted["reserved_usd"])
            self.budget()
            try:
                code, result = self.runner.run(
                    self.cli("repo", "index", "--config", str(target.config_path), "--approval",
                             str(granted["manifest"])), "index", self.deadline())  # fmt: skip
            finally:
                parent.settle(self.artifacts, child)
                self.budget()
            if code != 0:
                raise StageFailed(
                    "Paid indexing did not complete: "
                    + str((result.get("result") or {}).get("error"))[:400]
                )
        raise StageFailed("Index is still incomplete after indexing")

    def preflight(self, target: Any, index_id: str) -> parent.Child:
        from perfpilot.evaluation.authorization import (
            MAX_SEARCHES,
            PROVIDER_MODELS,
            CustomLiveAuthorization,
            retrieval_reservation,
        )

        self.begin("preflight")
        model = self.plan["model"]
        remaining = self.budget()["remaining"]["inference_usd"]
        _, retrieval_usd = retrieval_reservation(MAX_SEARCHES)
        llm = float(f"{math.floor((min(remaining, 10.0) - retrieval_usd) * 1e4) / 1e4:.4f}")
        if llm < 0.01:
            raise parent.BudgetExceeded(
                f"Inference ceiling leaves ${remaining:.4f}; the retrieval reservation alone is "
                f"${retrieval_usd:.4f}, so no LLM budget remains"
            )
        args = ["optimize", "--config", str(target.config_path), "--live", "--provider",
                model["provider"], "--investigation-policy", self.plan["policy"],
                "--llm-run-usd", f"{llm:.4f}"]  # fmt: skip
        if model.get("contract_path"):
            args += ["--model-contract", str(self.root / model["contract_path"])]
        code, result = self.runner.run(self.cli(*args), "preflight", self.deadline())
        payload = result.get("result") or {}
        pending = (payload.get("approval_request") or {}).get("authorization_id")
        if code != 5 or not pending:
            raise StageFailed("Live preflight failed: " + str(payload.get("error"))[:400])
        artifact_root = Path(target.spec.environment.artifact_dir)
        child = parent.Child(artifact_root, pending, CustomLiveAuthorization, "inference")
        self.track(child)
        expected: dict[str, Any] = {
            "kind": "perfpilot_custom_live_authorization", "task": target.id,
            "repository": target.spec.repository, "revision": target.spec.revision,
            "workload_sha256": target.workload_sha256, "original_image_id": target.image_id,
            "config_sha256": target.config_sha256, "spec_sha256": target.spec_sha256,
            "image_reference": target.image_reference,
            "retrieval_roots": list(target.retrieval.source_roots),
            "prepared_images": {k: self.facts["prepared_keys"][k] for k in ("verify", "profile")},
            "index_id": index_id, "expected_new_embeddings": 0, "fresh_baseline": True,
            "provider": model["provider"], "investigation_policy": self.plan["policy"],
            "artifact_root": str(artifact_root), "llm_run_usd": llm,
            "retrieval_store": str(self._paths().retrieval.resolve()), "approved_live_runs": 1,
        }  # fmt: skip
        if model.get("contract_path"):
            from perfpilot.agents.model_contract import load_contract

            contract = load_contract(self.root / model["contract_path"])
            expected.update(model=contract.model, model_contract=contract.model_dump(mode="json"))
        else:
            expected.update(model=PROVIDER_MODELS[model["provider"]], model_contract=None)
        granted = parent.authorize_child(
            self.artifacts, self.plan, child, expected,
            lambda a: a.llm_run_usd + retrieval_reservation(a.max_searches)[1],
        )  # fmt: skip
        self.facts["live_manifest"] = granted["manifest"]
        self.log("authorized", child=pending, reserved_usd=granted["reserved_usd"])
        self.budget()
        return child

    def optimize(self, child: parent.Child) -> str:
        self.begin("optimization")
        try:
            code, result = self.runner.run(
                self.cli("optimize", "--config", str(self.config_path_for_task()), "--live",
                         "--approval", str(self.facts["live_manifest"])),
                "optimization", self.deadline())  # fmt: skip
        finally:
            parent.settle(self.artifacts, child)
            self.budget()
        payload = result.get("result") or {}
        run_id = payload.get("run_id")
        if code not in (0, 3, 4) or not run_id:
            detail = (
                payload.get("error")
                or payload.get("error_message")
                or payload.get("status")
                or "no error detail"
            )
            suffix = f" (run_id={run_id})" if run_id else ""
            raise StageFailed(
                f"The investigation ended without a completed run (exit {code}){suffix}: "
                + str(detail)[:400]
            )
        self.log("completed", run_id=run_id, final_verdict=payload.get("final_verdict"))
        return str(run_id)

    def config_path_for_task(self) -> Path:
        return repositories.load_target(
            self.root, self.artifacts, self.plan["repository_id"]
        ).config_path  # type: ignore[no-any-return]

    def differential(self, run_id: str) -> None:
        from perfpilot.differential.gate import run_post_confirmation_differential

        target = repositories.load_target(self.root, self.artifacts, self.plan["repository_id"])
        policy = target.config.verification.differential_policy
        if policy == "off" and target.config.differential is None:
            return
        self.stage = "differential"
        self.log("started", policy=policy)
        repo_root = local.source_for(self.root, self.plan["repository_id"]) if self.local else None
        decision = run_post_confirmation_differential(
            target,
            run_id,
            runner_factory=self.differential_runner,
            repo_root=repo_root,
        )
        if decision is None:
            self.log("skipped", reason="run not accepted by host verification")
            return
        self.log(
            "completed",
            run_id=run_id,
            effective_verdict=decision.effective_verdict,
            confirmation_level=decision.confirmation_level,
            export_allowed=decision.export_allowed,
        )

    def report(self, run_id: str) -> int:
        from perfpilot.studio import reports

        self.stage = "report"
        self.log("started")
        build = self.report_builder or reports.build
        data = build(self.root, self.artifacts, self.plan["repository_id"], run_id)
        summary = data["summary"]
        self.log("completed", run_id=run_id, verified=summary["independently_verified"])
        parent.finish(self.artifacts, self.parent_id, "succeeded")
        emit("result", command="studio optimize", exit_code=0, result={
            "status": "completed", "parent_id": self.parent_id, "run_id": run_id,
            "repository_id": self.plan["repository_id"], "stage": "report",
            "final_verdict": summary["host_verdict"],
            "final_speedup": summary["confirmed_speedup"],
            "independently_verified": summary["independently_verified"],
        })  # fmt: skip
        return 0


EXIT = {"identity_mismatch": 5, "budget_exceeded": 5, "deadline_expired": 4, "cancelled": 130}


def main(argv: list[str] | None = None) -> int:
    args = argparse.ArgumentParser(prog="perfpilot.studio.orchestrate")
    args.add_argument("--root", type=Path, required=True)
    args.add_argument("--artifacts", type=Path, required=True)
    args.add_argument("--parent", required=True)
    ns = args.parse_args(argv)
    orchestrator = Orchestrator(ns.root.resolve(), ns.artifacts.resolve(), ns.parent)
    signal.signal(signal.SIGINT, lambda *_: orchestrator.runner.cancel())
    signal.signal(signal.SIGTERM, lambda *_: orchestrator.runner.cancel())
    return execute(orchestrator)


def execute(orchestrator: Orchestrator) -> int:
    artifacts, parent_id = orchestrator.artifacts, orchestrator.parent_id
    try:
        with parent.run_lock(artifacts, parent_id):
            try:
                return orchestrator.run()
            except parent.ParentError as error:
                return fail(orchestrator, error)
            except Exception as error:  # infrastructure: report, never hide
                failure = StageFailed(f"{type(error).__name__}: {str(error)[:400]}")
                return fail(orchestrator, failure)
    except parent.ParentError as error:  # already running
        emit("result", command="studio optimize", exit_code=5,
             result={"error": str(error), "kind": error.kind, "parent_id": parent_id})  # fmt: skip
        return 5


def fail(orchestrator: Orchestrator, error: parent.ParentError) -> int:
    state = {"cancelled": "cancelled", "deadline_expired": "expired"}.get(error.kind, "failed")
    try:
        orchestrator.log("failed", reason=str(error)[:400], kind=error.kind)
    except Exception:
        pass
    try:
        parent.finish(orchestrator.artifacts, orchestrator.parent_id, state)
    except Exception as cleanup:  # recovery sweep will retry; say so
        emit("notice", message=f"Parent cleanup deferred to recovery: {type(cleanup).__name__}")
    emit("result", command="studio optimize", exit_code=EXIT.get(error.kind, 6), result={
        "status": state, "error": str(error)[:600], "kind": error.kind, "recovery": error.recovery,
        "stage": orchestrator.stage, "parent_id": orchestrator.parent_id,
        "repository_id": orchestrator.plan.get("repository_id"),
    })  # fmt: skip
    return EXIT.get(error.kind, 6)


if __name__ == "__main__":
    sys.exit(main())
