"""Mocked platform-compatibility tests. These simulate missing POSIX facilities; they do not
validate native Windows behaviour."""

import asyncio
import io
import sys

import pytest
from rich.console import Console

from perfpilot.cli import app, menu
from perfpilot.cli.interrupts import run_interruptible

FIXTURE = "algorithmic-fixture-v2"


def numbered(lines):
    answers = iter(lines)
    out = []

    def read(prompt):
        out.append(prompt)
        try:
            return next(answers)
        except StopIteration:
            raise EOFError from None

    return menu.NumberedPrompter(read=read, write=out.append), out


def test_discard_pending_input_is_a_no_op_without_termios(monkeypatch):
    monkeypatch.setitem(sys.modules, "termios", None)  # import termios -> ImportError
    menu.discard_pending_input()


def test_numbered_select_skips_disabled_and_invalid_input():
    prompter, out = numbered(["0", "x", "2", "3"])
    options = [
        menu.Option("a", "A"),
        menu.Option("b", "B", "unavailable: reason"),
        menu.Option("c", "C"),
    ]
    assert prompter.select("Pick", options) == "c"
    text = "\n".join(out)
    assert "2. B  [unavailable: reason]" in text
    assert "Choose 1 to 3." in text and "That option is unavailable" in text


def test_numbered_text_confirm_and_cancel():
    prompter, _ = numbered(["", "8123", "maybe", "n", ""])
    assert prompter.text("Port", "8000") == "8000"
    assert prompter.text("Port", "8000") == "8123"
    assert prompter.confirm("Run?", True) is False
    assert prompter.confirm("Run?", True) is True
    assert prompter.select("Pick", [menu.Option("a", "A")]) is None  # end of input


def test_numbered_prompter_treats_ctrl_c_as_cancel():
    def interrupted(prompt):
        raise KeyboardInterrupt

    prompter = menu.NumberedPrompter(read=interrupted, write=lambda text: None)
    assert prompter.select("Pick", [menu.Option("a", "A")]) is None
    assert prompter.confirm("Run?") is None


def test_complete_numbered_menu_workflow_builds_the_same_commands():
    main_values = [o.value for o in menu.MAIN]
    pick = {v: str(main_values.index(v) + 1) for v in main_values}
    tasks = [o.value for o in menu.task_options("optimize")]
    fixture_number = str(tasks.index(FIXTURE) + 1)
    sympy_number = str(tasks.index("sympy__sympy-26063") + 1)
    prompter, out = numbered(
        [
            pick["optimize"],
            "1",  # scripted mode
            sympy_number,  # disabled for scripted runs: explained, not run
            fixture_number,
            "y",
            "",
            pick["doctor"],
            "",
            pick["quit"],
        ]
    )
    calls = []
    screen = menu.Screen(Console(file=io.StringIO(), width=200))
    code = menu.run_menu(prompter, runner=lambda argv: calls.append(argv) or 0, screen=screen)
    assert code == 0
    assert calls == [["optimize", "--task", FIXTURE], ["doctor"]]
    assert "That option is unavailable: unavailable here: scripted responses" in "\n".join(out)


def test_choose_prompter_override_probe_and_fallback():
    prompter, mode = menu.choose_prompter({"PERFPILOT_MENU": "numbered"}, probe=lambda: True)
    assert isinstance(prompter, menu.NumberedPrompter) and "PERFPILOT_MENU" in mode
    prompter, _ = menu.choose_prompter({}, probe=lambda: True)
    assert isinstance(prompter, menu.QuestionaryPrompter)
    prompter, mode = menu.choose_prompter({}, probe=lambda: False)
    assert isinstance(prompter, menu.NumberedPrompter) and "unavailable" in mode


def test_probe_is_false_when_questionary_is_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "questionary", None)
    assert menu.arrow_keys_available() is False


def test_probe_is_false_when_prompt_toolkit_cannot_open_the_terminal(monkeypatch):
    import prompt_toolkit.output.defaults as defaults

    def no_console():
        raise OSError("no console screen buffer")

    monkeypatch.setattr(defaults, "create_output", no_console)
    assert menu.arrow_keys_available() is False


def test_interactive_falls_back_to_numbered_menu(monkeypatch):
    seen = []
    monkeypatch.setattr(menu, "arrow_keys_available", lambda: False)
    monkeypatch.setattr(menu, "run_menu", lambda prompter, screen: seen.append(prompter) or 0)
    assert menu.interactive() == 0
    assert isinstance(seen[0], menu.NumberedPrompter)


def test_direct_commands_work_without_menu_dependencies(monkeypatch, capsys):
    for name in ("questionary", "prompt_toolkit", "termios"):
        monkeypatch.setitem(sys.modules, name, None)
    assert app.main(["tasks", "--json"]) == 0
    assert app.main(["replay", "--task", "sympy__sympy-26710", "--instant", "--json"]) == 0
    capsys.readouterr()


def test_interrupt_runner_without_loop_signal_support(monkeypatch):
    """Event loops without add_signal_handler (for example on Windows) still run commands."""
    real = asyncio.new_event_loop

    def unsupported_loop():
        loop = real()

        def refuse(*args, **kwargs):
            raise NotImplementedError

        loop.add_signal_handler = refuse  # type: ignore[method-assign]
        loop.remove_signal_handler = refuse  # type: ignore[method-assign]
        return loop

    monkeypatch.setattr(asyncio, "new_event_loop", unsupported_loop)

    async def value():
        return 5

    async def broken():
        raise ValueError("engine error")

    assert run_interruptible(value()) == 5
    with pytest.raises(ValueError, match="engine error"):
        run_interruptible(broken())


def test_restore_signals_tolerates_platform_without_sigterm(monkeypatch):
    import signal

    monkeypatch.delattr(signal, "SIGTERM")
    assert menu.restore_signals(lambda: 3) == 3
