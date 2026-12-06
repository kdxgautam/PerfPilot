"""Interactive main menu: a thin presentation layer over the direct commands.

Every action is turned into the same argument list a user could type, reviewed, confirmed
where it runs Docker or a server, and executed through ``perfpilot.cli.app.main``. Command
handlers, rendering, path resolution, authorization checks and interrupt handling are
therefore exactly those of the direct commands. Each operation gets a fresh reporter and
event-loop; signal handlers are restored after every operation.
"""

from __future__ import annotations

import os
import shlex
import signal
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from perfpilot.cli.codes import ExitCode
from perfpilot.cli.settings import resolve_paths
from perfpilot.cli.tasks import TASKS

LIVE_TASK_IDS = ("sympy__sympy-26063",)

BACK = "__back__"
LIVE_ONLY_26063 = "unavailable live: only sympy__sympy-26063 is authorized for live runs"
FIXTURE_ONLY = (
    "unavailable here: scripted responses exist only for the local fixture; "
    "choose Live autonomous optimization for sympy__sympy-26063"
)
MEANINGS = {
    ExitCode.OK: "success",
    ExitCode.INTERNAL_ERROR: "internal error",
    ExitCode.USAGE: "usage or argument error",
    ExitCode.NOT_ACCEPTED: "completed, not accepted",
    ExitCode.INCONCLUSIVE: "inconclusive (reported as measured)",
    ExitCode.REFUSED: "refused before execution",
    ExitCode.INFRASTRUCTURE: "infrastructure or environment failure",
    ExitCode.EVIDENCE_INVALID: "evidence bundle missing or invalid",
    ExitCode.INTERRUPTED: "interrupted",
}


EXIT_STYLES: dict[int, str] = {
    ExitCode.OK: "bold green",
    ExitCode.NOT_ACCEPTED: "bold red",
    ExitCode.INCONCLUSIVE: "bold yellow",
    ExitCode.REFUSED: "bold yellow",
    ExitCode.INTERRUPTED: "bold yellow",
}
PROMPT_STYLE = [
    ("qmark", "fg:#5f87ff bold"),
    ("question", "bold"),
    ("pointer", "fg:#00d7af bold"),
    ("highlighted", "fg:#00d7af bold"),
    ("selected", "fg:#00d7af"),
    ("disabled", "fg:#808080 italic"),
    ("answer", "fg:#00d7af bold"),
]


def prompt_style() -> Any:
    import questionary

    return questionary.Style(PROMPT_STYLE)


@dataclass(frozen=True)
class Option:
    value: str
    label: str
    disabled: str | None = None


class Prompter(Protocol):
    def select(self, message: str, options: Sequence[Option]) -> str | None: ...
    def text(self, message: str, default: str = "") -> str | None: ...
    def confirm(self, message: str, default: bool = True) -> bool | None: ...
    def pause(self) -> None: ...


class QuestionaryPrompter:
    """Arrow-key prompts. Each returns None when the user presses Ctrl+C or Escape."""

    def select(self, message: str, options: Sequence[Option]) -> str | None:
        import questionary

        choices = [questionary.Choice(o.label, o.value, disabled=o.disabled) for o in options]
        value: str | None = questionary.select(message, choices=choices, style=prompt_style()).ask()
        return value

    def text(self, message: str, default: str = "") -> str | None:
        import questionary

        value: str | None = questionary.text(message, default=default, style=prompt_style()).ask()
        return value

    def confirm(self, message: str, default: bool = True) -> bool | None:
        import questionary

        value: bool | None = questionary.confirm(
            message, default=default, style=prompt_style()
        ).ask()
        return value

    def pause(self) -> None:
        import questionary

        discard_pending_input()
        questionary.press_any_key_to_continue("Press any key to return to the main menu").ask()
        discard_pending_input()


def discard_pending_input() -> None:
    """Drop keys typed while a command ran, so they cannot drive or cancel the next prompt.

    POSIX only (``termios``); elsewhere this is a no-op and typed-ahead keys may remain.
    """
    import sys

    try:
        import termios
    except ImportError:
        return
    try:
        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except (OSError, ValueError, termios.error):
        pass


class NumberedPrompter:
    """Plain numbered prompts using ``input()``, for terminals Questionary cannot drive.

    Ctrl+C or end of input returns None, exactly like the arrow-key prompter.
    """

    def __init__(
        self, read: Callable[[str], str] = input, write: Callable[[str], None] = print
    ) -> None:
        self.read = read
        self.write = write

    def _ask(self, prompt: str) -> str | None:
        try:
            return self.read(prompt)
        except (EOFError, KeyboardInterrupt):
            self.write("")
            return None

    def select(self, message: str, options: Sequence[Option]) -> str | None:
        self.write(message)
        for number, option in enumerate(options, 1):
            suffix = f"  [{option.disabled}]" if option.disabled else ""
            self.write(f"  {number:>2}. {option.label}{suffix}")
        while True:
            answer = self._ask("Enter a number: ")
            if answer is None:
                return None
            answer = answer.strip()
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                option = options[int(answer) - 1]
                if not option.disabled:
                    return option.value
                self.write(f"That option is unavailable: {option.disabled}")
            else:
                self.write(f"Choose 1 to {len(options)}.")

    def text(self, message: str, default: str = "") -> str | None:
        answer = self._ask(f"{message}{f' [{default}]' if default else ''}: ")
        if answer is None:
            return None
        return answer or default

    def confirm(self, message: str, default: bool = True) -> bool | None:
        while True:
            answer = self._ask(f"{message} [{'Y/n' if default else 'y/N'}]: ")
            if answer is None:
                return None
            answer = answer.strip().lower()
            if not answer:
                return default
            if answer in {"y", "yes", "n", "no"}:
                return answer.startswith("y")
            self.write("Answer y or n.")

    def pause(self) -> None:
        self._ask("Press Enter to return to the main menu")


def arrow_keys_available() -> bool:
    """Whether Questionary/prompt_toolkit can drive this terminal. Never raises."""
    try:
        import questionary  # noqa: F401
        from prompt_toolkit.output.defaults import create_output

        create_output()
    except Exception:
        return False
    return True


def choose_prompter(
    environ: dict[str, str] | None = None, probe: Callable[[], bool] | None = None
) -> tuple[Prompter, str]:
    """PERFPILOT_MENU=numbered forces the fallback; otherwise use arrow keys when possible."""
    mode = (environ if environ is not None else dict(os.environ)).get("PERFPILOT_MENU", "")
    if mode == "numbered":
        return NumberedPrompter(), "numbered (PERFPILOT_MENU=numbered)"
    if (probe or arrow_keys_available)():
        return QuestionaryPrompter(), "arrow keys"
    return NumberedPrompter(), "numbered (arrow-key prompts are unavailable in this terminal)"


@dataclass
class State:
    root: Path | None = None
    bundle: Path | None = None
    artifacts: Path | None = None

    def path_args(self, *, bundle: bool, artifacts: bool) -> list[str]:
        args = ["--root", str(self.root)] if self.root else []
        if bundle and self.bundle:
            args += ["--bundle", str(self.bundle)]
        if artifacts and self.artifacts:
            args += ["--artifacts", str(self.artifacts)]
        return args


@dataclass
class Plan:
    title: str
    argv: list[str]
    rows: list[str] = field(default_factory=list)
    confirm: bool = False


def task_options(command: str) -> list[Option]:
    options = []
    for task in TASKS.values():
        if task.kind == "local_fixture":
            label = f"{task.id}  · local fixture, SCRIPTED model responses, real Docker"
            disabled = None
        else:
            label = f"{task.id}  · real SymPy benchmark"
            disabled = FIXTURE_ONLY if command == "optimize" else None
        if command == "live":
            label = (
                f"{task.id}  · LIVE autonomous investigation" if task.id in LIVE_TASK_IDS else label
            )
            disabled = None if task.id in LIVE_TASK_IDS else LIVE_ONLY_26063
        options.append(Option(task.id, label, disabled))
    return [*options, Option(BACK, "← Back")]


def choose_task(prompter: Prompter, command: str) -> str | None:
    value = prompter.select(f"{command}: choose an approved task", task_options(command))
    return None if value in (None, BACK) else value


def approval_args(prompter: Prompter, task: str) -> list[str] | None:
    if TASKS[task].kind == "local_fixture":
        return []
    value = prompter.text(
        "Image-preparation approval file (leave empty if the prepared image exists)"
    )
    if value is None:
        return None
    return ["--approval", value.strip()] if value.strip() else []


def plan_optimize(prompter: Prompter, state: State) -> Plan | None:
    mode = prompter.select(
        "Optimize a workload: choose the execution mode",
        [
            Option("scripted", "Scripted fixture · SCRIPTED model responses, real Docker"),
            Option("live", "Live autonomous optimization · LIVE paid inference (needs approval)"),
            Option(BACK, "← Back"),
        ],
    )
    if mode in (None, BACK):
        return None
    if mode == "live":
        return plan_live(prompter, state)
    task = choose_task(prompter, "optimize")
    if task is None:
        return None
    return Plan(
        "Offline optimization (scripted fixture)",
        ["optimize", "--task", task, *state.path_args(bundle=False, artifacts=True)],
        [
            "Model responses: SCRIPTED fixture responses; no live inference or provider call",
            "Real: Docker baseline, profiling, retrieval, patch validation, verification",
            "Host verdict is authoritative; nothing is applied to the host repository",
            "About 1.5 minutes. Inconclusive (exit 4) is a valid, honestly reported outcome",
            "Ctrl+C cancels and removes this run's containers",
        ],
        confirm=True,
    )


def authorization_options(state: State) -> list[Option]:
    """Manifests under the artifact directory: approved and unconsumed ones are selectable."""
    from perfpilot.evaluation.authorization import load_authorization

    paths = resolve_paths(state.root, state.bundle, state.artifacts)
    folder = paths.artifacts / "authorizations"
    options = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        if path.name.endswith((".consumed.json", ".outcome.json")):
            continue
        try:
            auth = load_authorization(path)
        except ValueError:
            options.append(
                Option(str(path), f"{path.name} · invalid", "unavailable: invalid manifest")
            )
            continue
        label = (
            f"{auth.authorization_id[:8]} · {auth.provider} {auth.model} · "
            f"LLM ≤ ${auth.llm_run_usd:.2f} · prepared {auth.prepared_at[:16]}"
        )
        if auth.consumption_path(paths.artifacts).exists():
            disabled: str | None = "unavailable: already consumed (single use)"
        elif auth.authorization_status != "approved":
            disabled = f"unavailable: pending operator approval; edit {path}"
        else:
            disabled = None
        options.append(Option(str(path), label, disabled))
    return options


def plan_live(prompter: Prompter, state: State) -> Plan | None:
    task = choose_task(prompter, "live")
    if task is None:
        return None
    choice = prompter.select(
        "Live authorization manifest",
        [
            *authorization_options(state),
            Option("prepare", "Prepare a new authorization request (free preflight, no inference)"),
            Option("path", "Enter a manifest path"),
            Option(BACK, "← Back"),
        ],
    )
    if choice in (None, BACK):
        return None
    paths_args = state.path_args(bundle=False, artifacts=True)
    if choice == "prepare":
        provider = prompter.select(
            "Provider for the authorization request",
            [
                Option("gemini", "Gemini gemini-4-neon (default)"),
                Option("openai", "OpenAI gpt-6.2-sol"),
                Option(BACK, "← Back"),
            ],
        )
        if provider in (None, BACK):
            return None
        return Plan(
            "Live preflight (no paid inference)",
            ["optimize", "--task", task, "--live", "--provider", provider, *paths_args],
            [
                "Checks prepared images (never builds), SIE model metadata (no inference)",
                "Exports the source snapshot in Docker and links cached embeddings only",
                "Writes a pending authorization manifest and exits 5 (refused until approved)",
            ],
            confirm=True,
        )
    if choice == "path":
        entered = prompter.text("Path to an approved live authorization manifest")
        if entered is None or not entered.strip():
            return None
        choice = entered.strip()
    return Plan(
        "LIVE autonomous optimization (paid inference)",
        ["optimize", "--task", task, "--live", "--approval", choice, *paths_args],
        [
            *live_review(choice, state),
            "All identity and budget checks run again; any failure refuses before payment",
            "The authorization is consumed before dispatch and cannot be reused",
            "Ctrl+C cancels and removes this run's containers; spent reservations remain",
        ],
        confirm=True,
    )


def live_review(path: str, state: State) -> list[str]:
    from perfpilot.cli.live import manifest_rows
    from perfpilot.evaluation.authorization import (
        llm_exposure,
        load_authorization,
        sie_budget_readonly,
    )

    paths = resolve_paths(state.root, state.bundle, state.artifacts)
    try:
        auth = load_authorization(Path(path))
        sie = sie_budget_readonly(paths.retrieval)
        llm = llm_exposure(paths.ledger)
    except (OSError, ValueError) as error:
        return [f"manifest could not be reviewed: {str(error)[:200]}"]
    return manifest_rows(auth, sie, llm)


def plan_verify(prompter: Prompter, state: State) -> Plan | None:
    task = choose_task(prompter, "verify")
    if task is None:
        return None
    patch = prompter.text("Path to the unified diff to verify")
    if patch is None or not patch.strip():
        return None
    approval = approval_args(prompter, task)
    if approval is None:
        return None
    refresh = prompter.confirm("Measure a fresh baseline instead of reusing the cache?", False)
    if refresh is None:
        return None
    return Plan(
        "Patch verification (M2, host verdict)",
        [
            "verify",
            "--task",
            task,
            "--patch",
            patch.strip(),
            *approval,
            *(["--refresh-baseline"] if refresh else []),
            *state.path_args(bundle=False, artifacts=True),
        ],
        [
            "Applies the patch only inside disposable containers",
            "Correctness tests, then timing against the 1.05× threshold and 5% variability",
            "A single verify is not independent confirmation",
            "SymPy tasks without a prepared image are refused unless an approval matches",
        ],
        confirm=True,
    )


def plan_profile(prompter: Prompter, state: State) -> Plan | None:
    task = choose_task(prompter, "profile")
    if task is None:
        return None
    approval = approval_args(prompter, task)
    if approval is None:
        return None
    return Plan(
        "Baseline profiling (diagnostic, no verdict)",
        ["profile", "--task", task, *approval, *state.path_args(bundle=False, artifacts=True)],
        ["Runs cProfile on the untouched workload in Docker", "Produces hotspots, not a verdict"],
        confirm=True,
    )


def recorded_options(state: State) -> list[Option] | str:
    from perfpilot.cli.replay import EvidenceInvalid, open_bundle, read

    paths = resolve_paths(state.root, state.bundle, state.artifacts)
    try:
        bundle = open_bundle(paths.bundle)
        options = []
        for item in bundle.manifest["runs"]:
            outcome = read(bundle, f"runs/{item['id']}.json").get("outcome") or {}
            verdict = (
                f"independently verified {outcome['speedup']:.2f}×"
                if outcome.get("verified")
                else f"not verified ({outcome.get('termination_reason')})"
            )
            options.append(
                Option(
                    item["id"],
                    f"RECORDED autonomous investigation · {item['task']} · {verdict}",
                )
            )
    except EvidenceInvalid as error:
        return str(error)
    return [*options, Option(BACK, "← Back")]


PACING = {
    "fast": ["--speed", "20", "--max-gap", "2"],
    "recorded": ["--speed", "1"],
    "instant": ["--instant"],
}


def plan_replay(prompter: Prompter, state: State, notice: Callable[[str], None]) -> Plan | None:
    options = recorded_options(state)
    if isinstance(options, str):
        notice(options)
        return None
    run = prompter.select("Replay which recorded investigation?", options)
    if run in (None, BACK):
        return None
    pacing = prompter.select(
        "Playback pace",
        [
            Option("fast", "20× recorded pace, waits capped at 2 s"),
            Option("recorded", "Original recorded pace"),
            Option("instant", "Instant"),
            Option(BACK, "← Back"),
        ],
    )
    if pacing in (None, BACK):
        return None
    return Plan(
        "Historical replay (recorded, not live)",
        [
            "replay",
            "--run-id",
            run,
            *PACING[pacing],
            *state.path_args(bundle=True, artifacts=False),
        ],
        ["Plays recorded events only; starts no Docker, provider or inference"],
    )


def plan_serve(prompter: Prompter, state: State) -> Plan | None:
    port = prompter.text("Port for the read-only viewer on 127.0.0.1", "8000")
    if port is None or not port.strip().isdigit():
        return None
    return Plan(
        "Read-only evidence viewer",
        ["serve", "--port", port.strip(), *state.path_args(bundle=True, artifacts=False)],
        ["Binds to 127.0.0.1 only", "Press Ctrl+C to stop the server and return to the menu"],
        confirm=True,
    )


def edit_settings(prompter: Prompter, state: State, show: Callable[[list[str]], None]) -> None:
    while True:
        paths = resolve_paths(state.root, state.bundle, state.artifacts)
        show([f"{name}: {value}" for name, value in paths.describe().items()])
        choice = prompter.select(
            "Configuration",
            [
                Option("root", f"Root (default paths resolve from it): {paths.root}"),
                Option("bundle", f"Evidence bundle: {paths.bundle}"),
                Option("artifacts", f"CLI artifact directory: {paths.artifacts}"),
                Option("reset", "Reset to the current directory defaults"),
                Option(BACK, "← Back"),
            ],
        )
        if choice in (None, BACK):
            return
        if choice == "reset":
            state.root = state.bundle = state.artifacts = None
            continue
        value = prompter.text(f"New {choice} path (empty keeps the default)")
        if value is None:
            continue
        setattr(state, choice, Path(value.strip()).expanduser() if value.strip() else None)


MAIN = [
    Option("optimize", "Optimize a workload · SCRIPTED fixture or LIVE autonomous"),
    Option("replay", "Replay · RECORDED autonomous SymPy investigations"),
    Option("verify", "Verify a patch (isolated containers, host verdict)"),
    Option("profile", "Profile a task baseline"),
    Option("runs", "List recorded and local runs"),
    Option("doctor", "Doctor · check prerequisites (read-only)"),
    Option("serve", "Serve the read-only evidence viewer"),
    Option("settings", "Review or change configuration paths"),
    Option("quit", "Quit"),
]


def restore_signals(operation: Callable[[], int]) -> int:
    """Command runs may leave SIGINT ignored while reporting; the menu must not inherit it."""
    names = (signal.SIGINT, getattr(signal, "SIGTERM", None))
    previous = {s: signal.getsignal(s) for s in names if s is not None}
    try:
        return operation()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def default_runner(argv: list[str]) -> int:
    from perfpilot.cli.app import main

    def operation() -> int:
        try:
            return main(argv)
        except SystemExit as stop:  # argparse rejected an argument; stay in the menu
            return int(stop.code) if isinstance(stop.code, int) else ExitCode.USAGE

    return restore_signals(operation)


class Screen:
    """Small Rich output helper for the menu's own text (not command output)."""

    def __init__(self, console: Any = None) -> None:
        if console is None:
            from rich.console import Console

            console = Console(highlight=False)
        self.console = console

    def rows(self, title: str, rows: list[str]) -> None:
        self.console.print(title, style="bold cyan", markup=False)
        for row in rows:
            style = "dim" if row.startswith("Command:") else None
            self.console.print("  " + row, style=style, markup=False)

    def note(self, text: str, style: str | None = None) -> None:
        self.console.print(text, style=style, markup=False)


def run_menu(
    prompter: Prompter,
    *,
    runner: Callable[[list[str]], int] = default_runner,
    screen: Screen | None = None,
    state: State | None = None,
) -> int:
    screen = screen or Screen()
    state = state or State()
    screen.note(
        "PerfPilot interactive menu. Each action runs the same command shown before it; "
        "use direct commands with --json for scripting.",
        "bold cyan",
    )
    while True:
        choice = prompter.select("PerfPilot — main menu", MAIN)
        if choice == "quit":
            return ExitCode.OK
        if choice is None:
            # Ctrl+C or Escape: confirm, so a stray keypress after a run cannot end the session.
            if prompter.confirm("Quit PerfPilot?", True):
                return ExitCode.OK
            screen.note("Choose Quit to exit.")
            continue
        if choice == "settings":
            edit_settings(prompter, state, lambda rows: screen.rows("Resolved paths", rows))
            continue
        plan: Plan | None
        if choice == "optimize":
            plan = plan_optimize(prompter, state)
        elif choice == "verify":
            plan = plan_verify(prompter, state)
        elif choice == "profile":
            plan = plan_profile(prompter, state)
        elif choice == "replay":
            plan = plan_replay(prompter, state, screen.note)
        elif choice == "serve":
            plan = plan_serve(prompter, state)
        elif choice in ("runs", "doctor"):
            extra = state.path_args(bundle=True, artifacts=True)
            plan = Plan(choice.capitalize(), [choice, *extra], ["Read-only"])
        else:
            continue
        if plan is None:
            continue
        screen.rows(plan.title, [*plan.rows, "Command: perfpilot " + shlex.join(plan.argv)])
        if plan.confirm and not prompter.confirm("Run this now?", True):
            continue
        code = runner(plan.argv)
        meaning = MEANINGS.get(code, "unknown")  # type: ignore[call-overload]
        screen.note(f"Finished: exit {code} ({meaning}).", EXIT_STYLES.get(code, "bold red"))
        prompter.pause()


def interactive() -> int:
    prompter, mode = choose_prompter()
    screen = Screen()
    if not isinstance(prompter, QuestionaryPrompter):
        screen.note(f"Menu input: {mode}.", "dim")
    return run_menu(prompter, screen=screen)
