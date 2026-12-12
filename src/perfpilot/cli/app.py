"""Argument parsing and dispatch. Heavy engine modules load only for the commands using them."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from perfpilot.cli.codes import ExitCode, Refused, UsageError
from perfpilot.cli.interrupts import Interrupted
from perfpilot.cli.output import Reporter, choose_mode
from perfpilot.cli.settings import STUDIO_PORT, resolve_paths

INFRASTRUCTURE_ERRORS = {
    "DockerUnavailable",
    "ImagePreparationError",
    "ContainerLifecycleError",
    "InfrastructureExecutionError",
    "InvalidEnvironmentState",
}
EPILOG = """Run `perfpilot` with no arguments in an interactive terminal for the menu.

exit codes:
  0  success: accepted verdict, healthy doctor, completed listing or replay
  1  unexpected internal error, or stdout closed by the reader
  2  usage or argument error
  3  completed, not accepted (rejected, regression, no significant improvement)
  4  inconclusive (unreliable measurement, deadline stop, partial profile)
  5  refused before execution (approval, authorization or prerequisite missing)
  6  infrastructure or environment failure (Docker, invalid baseline, failed profile)
  7  evidence bundle missing or invalid
  130 interrupted (Ctrl+C) after cleanup
"""


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # noqa: D102 - argparse override
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(ExitCode.USAGE)


def positive_speed(value: str) -> float:
    speed = float(value)
    if not 0.1 <= speed <= 1000:
        raise argparse.ArgumentTypeError("speed must be between 0.1 and 1000")
    return speed


def non_negative(value: str) -> float:
    number = float(value)
    if not 0 <= number <= 3600:
        raise argparse.ArgumentTypeError("must be between 0 and 3600 seconds")
    return number


def build_parser() -> argparse.ArgumentParser:
    common = Parser(add_help=False)
    common.add_argument("--json", action="store_true", help="JSONL output on stdout")
    common.add_argument("--plain", action="store_true", help="plain line output (no live display)")
    common.add_argument(
        "--root",
        type=Path,
        help="directory that default paths resolve from (default: current directory)",
    )
    with_bundle = Parser(add_help=False)
    with_bundle.add_argument(
        "--bundle", type=Path, help="evidence bundle (default ROOT/demo/evidence)"
    )
    with_artifacts = Parser(add_help=False)
    with_artifacts.add_argument(
        "--artifacts", type=Path, help="CLI artifact directory (default ROOT/artifacts/cli)"
    )
    parser = Parser(
        prog="perfpilot",
        description="Bounded performance engineering on approved benchmarks.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
    commands.add_parser(
        "doctor",
        parents=[common, with_bundle, with_artifacts],
        help="check local prerequisites (read-only)",
    )
    commands.add_parser("tasks", parents=[common], help="list approved tasks")
    optimize = commands.add_parser(
        "optimize",
        parents=[common, with_artifacts],
        help="run the optimization workflow on an approved task",
    )
    target(optimize)
    optimize.add_argument(
        "--live",
        action="store_true",
        help="live autonomous run (sympy__sympy-26063, or an indexed --config repository); "
        "without --approval, a free preflight that writes an authorization request",
    )
    optimize.add_argument("--approval", type=Path, help="approved live authorization manifest")
    optimize.add_argument(
        "--provider",
        choices=["gemini", "openai", "superlinked"],
        default="gemini",
        help="model provider for a new live authorization request (default gemini)",
    )
    optimize.add_argument(
        "--model-contract",
        type=Path,
        help="operator-approved Superlinked model contract (JSON); required for superlinked",
    )
    optimize.add_argument(
        "--investigation-policy",
        choices=["m18", "m19"],
        help="investigation policy bound to a new live request (default m18)",
    )
    optimize.add_argument(
        "--llm-run-usd",
        type=float,
        help="per-run LLM reservation cap for a new live request (default 2, at most 10)",
    )
    verify = commands.add_parser(
        "verify", parents=[common, with_artifacts], help="verify a patch in isolated containers"
    )
    target(verify)
    verify.add_argument("--patch", required=True, type=Path)
    verify.add_argument("--approval", type=Path, help="operator image-preparation approval")
    verify.add_argument("--refresh-baseline", action="store_true")
    profile = commands.add_parser(
        "profile", parents=[common, with_artifacts], help="profile the baseline workload"
    )
    target(profile)
    profile.add_argument("--approval", type=Path, help="operator image-preparation approval")
    replay = commands.add_parser(
        "replay",
        parents=[common, with_bundle],
        help="play back a recorded investigation (no execution)",
    )
    selector = replay.add_mutually_exclusive_group(required=True)
    selector.add_argument("--run-id")
    selector.add_argument("--task")
    pacing = replay.add_mutually_exclusive_group()
    pacing.add_argument("--speed", type=positive_speed, default=None, help="default 10")
    pacing.add_argument("--instant", action="store_true")
    replay.add_argument("--max-gap", type=non_negative, default=None)
    commands.add_parser(
        "runs", parents=[common, with_bundle, with_artifacts], help="list recorded and local runs"
    )
    serve = commands.add_parser(
        "serve",
        parents=[common, with_bundle],
        help="serve the read-only evidence viewer on 127.0.0.1",
    )
    serve.add_argument("--port", type=int, default=8000)
    studio = commands.add_parser(
        "studio",
        parents=[common, with_artifacts],
        help="serve the authenticated local Studio on 127.0.0.1 (default port 8765)",
        description="Serve the local operator Studio: guided workflow, local repository "
        "onboarding from ROOT/repositories and ROOT/repository_configs, and recorded replay. "
        "Binds 127.0.0.1 only and prints a one-time launch URL.",
    )
    studio.add_argument(
        "--bundle",
        type=Path,
        help="evidence bundle (default: ROOT/demo/evidence-m19 when present and valid, "
        "else ROOT/demo/evidence)",
    )
    studio.add_argument(
        "--port", type=int, default=STUDIO_PORT, help=f"loopback port (default {STUDIO_PORT})"
    )
    repo = commands.add_parser(
        "repo", help="operator-provided Python repositories from a TOML config"
    )
    repo_commands = repo.add_subparsers(dest="repo_command", required=True, parser_class=Parser)
    check = repo_commands.add_parser(
        "check",
        parents=[common, with_artifacts],
        help="validate a config and its locally built image (read-only)",
    )
    check.add_argument("--config", required=True, type=Path)
    index = repo_commands.add_parser(
        "index",
        parents=[common, with_artifacts],
        help="index the source for SIE; without --approval, a free preflight and request",
    )
    index.add_argument("--config", required=True, type=Path)
    index.add_argument("--approval", type=Path, help="approved source-transmission manifest")
    index.add_argument(
        "--image-approval", type=Path, help="operator snapshot image-preparation approval"
    )
    prepare = repo_commands.add_parser(
        "prepare",
        parents=[common, with_artifacts],
        help="prepare the derived verify, profile and snapshot images; each needs an approval",
    )
    prepare.add_argument("--config", required=True, type=Path)
    prepare.add_argument(
        "--approval",
        type=Path,
        action="append",
        default=[],
        help="approved image-preparation request (repeatable, one per purpose)",
    )
    models = commands.add_parser("models", help="operator checks of Superlinked model contracts")
    model_commands = models.add_subparsers(
        dest="models_command", required=True, parser_class=Parser
    )
    smoke = model_commands.add_parser(
        "smoke",
        parents=[common, with_artifacts],
        help="paid synthetic compatibility smoke; without --approval, a free preflight",
    )
    smoke.add_argument(
        "--model-contract",
        type=Path,
        action="append",
        default=[],
        help="model contract to smoke (repeatable, run in the given order)",
    )
    smoke.add_argument("--approval", type=Path, help="approved single-use smoke manifest")
    smoke.add_argument(
        "--candidate-only",
        action="store_true",
        help="smoke candidate generation only, from a fixed synthetic hypothesis",
    )
    smoke.add_argument(
        "--m19-investigation",
        action="store_true",
        help="smoke the investigation phase through the M19 reviewed wire schema",
    )
    report = repo_commands.add_parser(
        "report",
        parents=[common, with_artifacts],
        help="write a standalone evidence report for a completed run (no execution)",
    )
    report.add_argument("--config", required=True, type=Path)
    report.add_argument("--run", required=True, help="workflow run id (32 hex characters)")
    return parser


def target(command: argparse.ArgumentParser) -> None:
    group = command.add_mutually_exclusive_group(required=True)
    group.add_argument("--task", help="registered task id (see `perfpilot tasks`)")
    group.add_argument("--config", type=Path, help="operator repository TOML (perfpilot.toml)")


def tasks(reporter: Reporter) -> int:
    from perfpilot.cli.tasks import TASKS

    rows = [
        {
            "id": t.id,
            "kind": t.kind,
            "image": t.image,
            "offline_optimize": t.offline_optimize,
            "live_optimize": False,
            "note": t.note,
        }
        for t in TASKS.values()
    ]
    reporter.section(
        "Approved tasks",
        [
            f"{r['id']:<24} {r['kind']:<16} offline optimize: "
            f"{'yes' if r['offline_optimize'] else 'no '}  {r['note']}"
            for r in rows
        ],
    )
    reporter.result("tasks", ExitCode.OK, {"tasks": rows})
    return ExitCode.OK


def run_docker(coroutine: Any, reporter: Reporter) -> int:
    from perfpilot.cli.interrupts import run_interruptible

    def notify(message: str) -> None:
        print(f"perfpilot: {message}", file=sys.stderr, flush=True)

    return int(run_interruptible(coroutine, notify=notify, ignore_after_interrupt=True))


def dispatch(
    args: argparse.Namespace, reporter: Reporter, runtime: Any = None, live: Any = None
) -> int:
    paths = resolve_paths(
        args.root, getattr(args, "bundle", None), getattr(args, "artifacts", None)
    )
    if args.command == "tasks":
        return tasks(reporter)
    if args.command == "replay":
        from perfpilot.cli.replay import replay

        return replay(
            reporter,
            bundle_path=paths.bundle,
            run_id=args.run_id,
            task=args.task,
            speed=args.speed or 10.0,
            instant=args.instant,
            max_gap=args.max_gap,
        )
    if args.command == "runs":
        from perfpilot.cli.utility import runs

        return runs(reporter, paths.bundle, runtime.root if runtime else paths.artifacts)
    if args.command == "serve":
        from perfpilot.cli.utility import serve

        return serve(paths.bundle, args.port)
    if args.command == "studio":
        if not 1024 <= args.port <= 65535:
            raise UsageError("Port must be between 1024 and 65535")
        import uvicorn

        from perfpilot.cli.replay import open_bundle
        from perfpilot.cli.settings import studio_bundle
        from perfpilot.studio import local
        from perfpilot.studio.app import create_app
        from perfpilot.studio.security import SessionGate

        paths = dataclasses.replace(paths, bundle=studio_bundle(paths.root, args.bundle))
        open_bundle(paths.bundle)
        static = paths.root / "frontend" / "dist"
        if not (static / "index.html").is_file():
            raise UsageError("Build the Studio frontend first: cd frontend && pnpm build")
        os.environ["PERFPILOT_STATIC_ROOT"] = str(static)
        gate = SessionGate(args.port)
        found = len(local.candidates(paths.root))
        print(
            f"PerfPilot Studio · bundle {paths.bundle} · local repositories "
            f"{paths.root / local.REPOSITORIES} ({found} found) · configurations "
            f"{paths.root / local.CONFIGS}",
            file=sys.stderr,
            flush=True,
        )
        print(
            f"Open http://127.0.0.1:{args.port}/studio#token={gate.launch_token}",
            file=sys.stderr,
            flush=True,
        )
        uvicorn.run(create_app(paths, port=args.port, gate=gate), host="127.0.0.1", port=args.port)
        return ExitCode.OK
    if args.command == "doctor":
        from perfpilot.cli.doctor import doctor

        return run_docker(doctor(reporter, paths), reporter)
    if args.command == "models" and args.models_command == "smoke":
        from perfpilot.cli.smoke import SmokeRuntime, smoke

        return run_docker(
            smoke(
                args.model_contract,
                args.approval,
                reporter,
                live or SmokeRuntime(paths=paths),
                args.candidate_only,
                args.m19_investigation,
            ),
            reporter,
        )
    from perfpilot.cli import execute

    runtime = runtime or execute.Runtime(root=paths.artifacts)
    if args.command == "repo" and args.repo_command == "report":
        from perfpilot.cli.report import write_report
        from perfpilot.cli.tasks import load_target

        summary = write_report(load_target(args.config, paths.artifacts), args.run)
        reporter.section(
            "STANDALONE REPORT (no execution)", [f"{k}: {v}" for k, v in summary.items()]
        )
        reporter.result("repo report", ExitCode.OK, summary)
        return ExitCode.OK
    if args.command == "optimize" and args.config is not None and not args.live:
        raise UsageError("Custom repositories support only `optimize --config F --live`")
    if args.command == "optimize" and (args.live or args.approval):
        from perfpilot.cli.live import LiveRuntime, optimize_live

        if not args.live:
            raise UsageError("--approval for optimize requires --live")
        from perfpilot.cli.live import ModelChoice

        if args.approval is not None and (
            args.model_contract
            or args.llm_run_usd is not None
            or args.investigation_policy is not None
        ):
            raise UsageError(
                "--model-contract, --llm-run-usd and --investigation-policy apply only to a "
                "new preflight"
            )
        choice = ModelChoice(
            args.provider,
            args.model_contract,
            args.llm_run_usd,
            args.investigation_policy or "m18",
        )
        live_runtime = live or LiveRuntime(paths=paths)
        if args.config is not None:
            from perfpilot.cli import custom_live

            return run_docker(
                custom_live.run(
                    "live",
                    args.config,
                    args.approval,
                    reporter,
                    live_runtime,
                    provider=args.provider,
                    choice=choice,
                ),
                reporter,
            )
        return run_docker(
            optimize_live(args.task, args.approval, args.provider, reporter, live_runtime, choice),
            reporter,
        )
    if args.command == "repo" and args.repo_command == "index":
        from perfpilot.cli import custom_live
        from perfpilot.cli.live import LiveRuntime

        return run_docker(
            custom_live.run(
                "index",
                args.config,
                args.approval,
                reporter,
                live or LiveRuntime(paths=paths),
                image_approval=args.image_approval,
            ),
            reporter,
        )
    if args.command == "optimize":
        return run_docker(execute.optimize(args.task, args.live, reporter, runtime), reporter)
    if args.command == "verify":
        return run_docker(
            execute.verify(
                args.task,
                args.patch,
                args.approval,
                args.refresh_baseline,
                reporter,
                runtime,
                config=args.config,
            ),
            reporter,
        )
    if args.command == "profile":
        return run_docker(
            execute.profile(args.task, args.approval, reporter, runtime, config=args.config),
            reporter,
        )
    if args.command == "repo" and args.repo_command == "prepare":
        from perfpilot.cli import custom

        return run_docker(
            custom.prepare(args.config, args.approval, paths, reporter, runtime), reporter
        )
    if args.command == "repo":
        from perfpilot.cli import custom

        return run_docker(custom.check(args.config, paths, reporter, runtime), reporter)
    raise UsageError(f"Unknown command {args.command}")


def _infrastructure(error: BaseException) -> bool:
    return any(
        cls.__name__ in INFRASTRUCTURE_ERRORS or cls.__module__.startswith("docker.errors")
        for cls in type(error).__mro__
    )


def _leftovers(owned: set[str] | None = None) -> tuple[str, list[str]]:
    """Describe containers owned by this run (by label value); never removes anything."""
    try:
        from contextlib import closing

        import docker

        with closing(docker.from_env(timeout=5)) as client:
            labelled = client.containers.list(
                all=True, filters={"label": "io.perfpilot.environment"}
            )
    except Exception:
        return "Docker cleanup state could not be checked; run `perfpilot doctor`.", []
    if owned is None:
        if labelled:
            return (
                f"{len(labelled)} PerfPilot container(s) exist; run `perfpilot doctor`.",
                [str(c.name) for c in labelled],
            )
        return "No PerfPilot containers remain.", []
    mine = [str(c.name) for c in labelled if c.labels.get("io.perfpilot.environment") in owned]
    others = len(labelled) - len(mine)
    text = (
        f"{len(mine)} container(s) owned by this run remain: {', '.join(mine)}."
        if mine
        else f"No containers owned by this run remain ({len(owned)} environment(s) checked)."
    )
    if others:
        text += f" {others} other PerfPilot container(s) exist and were not touched."
    return text, mine


def interrupted_report(reporter: Reporter, command: str, error: Any) -> int:
    owned = set(reporter.environments)
    state, remaining = _leftovers(owned)
    if not error.completed and error.error is None:
        cleanup = "Cleanup did not finish within its time bound."
    elif error.error is not None:
        cleanup = f"Cleanup reported a failure: {type(error.error).__name__}: {error.error}"
    else:
        cleanup = "Cancellation and cleanup completed."
    return fail(
        reporter,
        command,
        ExitCode.INTERRUPTED,
        f"Interrupted ({error.interrupts} interrupt(s)). {cleanup} {state}",
        cleanup_completed=error.completed and not remaining,
        remaining_owned_containers=remaining,
    )


def fail(reporter: Reporter, command: str, code: ExitCode, message: str, **extra: Any) -> int:
    if reporter.mode == "json":
        reporter.result(command, code, {"error": message, **extra})
    else:
        print(f"perfpilot {command}: {message}", file=sys.stderr)
        request = extra.get("approval_request")
        if request:
            print(json.dumps(request, indent=2))
    return code


def interactive_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") != "dumb"


def main(argv: Sequence[str] | None = None, *, runtime: Any = None, live: Any = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw and interactive_terminal():
        from perfpilot.cli.menu import interactive

        return interactive()
    args = build_parser().parse_args(raw)
    reporter = Reporter(choose_mode(args.json, args.plain))
    command = args.command
    if command == "repo":
        command = f"repo {args.repo_command}"
    if command == "models":
        command = f"models {args.models_command}"
    docker_command = command in {
        "optimize",
        "verify",
        "profile",
        "repo check",
        "repo index",
        "repo prepare",
    }
    try:
        return int(dispatch(args, reporter, runtime, live))
    except Interrupted as error:
        reporter.close()
        return interrupted_report(reporter, command, error)
    except BrokenPipeError:
        # The reader closed stdout (for example `| head`); stop quietly.
        reporter.close()
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return ExitCode.INTERNAL_ERROR
    except KeyboardInterrupt:
        reporter.close()
        state = _leftovers()[0] if docker_command else "No execution was running."
        return fail(
            reporter,
            command,
            ExitCode.INTERRUPTED,
            "Interrupted. Running work was cancelled; the workflow records a cancelled result "
            f"and container cleanup runs in shielded handlers. {state}",
        )
    except UsageError as error:
        return fail(reporter, command, ExitCode.USAGE, str(error))
    except Refused as error:
        return fail(reporter, command, ExitCode.REFUSED, str(error), approval_request=error.request)
    except Exception as error:
        reporter.close()
        if type(error).__name__ == "EvidenceInvalid":
            return fail(reporter, command, ExitCode.EVIDENCE_INVALID, str(error))
        if _infrastructure(error):
            return fail(
                reporter, command, ExitCode.INFRASTRUCTURE, f"{type(error).__name__}: {error}"
            )
        return fail(
            reporter, command, ExitCode.INTERNAL_ERROR, f"{type(error).__name__}: {error}"[:500]
        )
