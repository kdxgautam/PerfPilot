import io
import signal
import threading

import pytest
from rich.console import Console

from perfpilot.cli import app, menu
from perfpilot.cli.codes import ExitCode
from perfpilot.execution.artifacts import _observer

FIXTURE = "algorithmic-fixture-v2"
RUN_26063 = "54de8f1810c8407a857af5d24ebda584"


class Scripted:
    """Deterministic prompter: replays answers and records every prompt it was shown."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.shown = []
        self.pauses = 0

    def _next(self, kind, message, payload=None):
        self.shown.append((kind, message, payload))
        assert self.answers, f"unexpected prompt: {message}"
        return self.answers.pop(0)

    def select(self, message, options):
        value = self._next("select", message, list(options))
        enabled = {o.value for o in options if not o.disabled}
        assert value is None or value in enabled, f"{value!r} is not selectable"
        return value

    def text(self, message, default=""):
        return self._next("text", message)

    def confirm(self, message, default=True):
        return self._next("confirm", message)

    def pause(self):
        self.pauses += 1


def screen():
    return menu.Screen(Console(file=io.StringIO(), width=200))


def drive(answers, runner=None, state=None):
    calls = []
    prompter = Scripted(answers)
    out = screen()

    def record(argv):
        calls.append(argv)
        return 0

    code = menu.run_menu(prompter, runner=runner or record, screen=out, state=state)
    assert not prompter.answers, "unused scripted answers"
    return code, calls, prompter, out.console.file.getvalue()


def test_main_menu_lists_every_capability():
    code, calls, prompter, _ = drive(["quit"])
    options = {o.value: o for o in prompter.shown[0][2]}
    assert code == 0 and calls == []
    assert set(options) == {
        "optimize",
        "replay",
        "verify",
        "profile",
        "runs",
        "doctor",
        "serve",
        "settings",
        "quit",
    }
    assert "SCRIPTED" in options["optimize"].label and "LIVE" in options["optimize"].label
    assert "RECORDED" in options["replay"].label


def test_cancel_at_main_menu_asks_before_quitting():
    assert drive([None, True])[0] == 0
    code, calls, _, out = drive([None, None, None, False, "doctor", "quit"])
    assert code == 0 and calls == [["doctor"]]
    assert out.count("Choose Quit to exit.") == 2


def test_optimize_offers_only_the_fixture_and_requires_confirmation():
    code, calls, prompter, out = drive(["optimize", "scripted", FIXTURE, True, "quit"])
    tasks = {o.value: o for o in prompter.shown[2][2]}
    assert calls == [["optimize", "--task", FIXTURE]]
    assert tasks[FIXTURE].disabled is None
    assert all(tasks[t].disabled for t in tasks if t.startswith("sympy__"))
    assert "SCRIPTED fixture responses" in out and "perfpilot optimize --task" in out
    assert prompter.pauses == 1


def test_declined_confirmation_and_back_run_nothing():
    _, calls, _, _ = drive(["optimize", "scripted", FIXTURE, False, "optimize", menu.BACK, "quit"])
    assert calls == []


def test_disabled_choices_cannot_be_selected():
    with pytest.raises(AssertionError, match="not selectable"):
        drive(["optimize", "scripted", "sympy__sympy-26063"])
    with pytest.raises(AssertionError, match="not selectable"):
        drive(["optimize", "live", FIXTURE])


def test_verify_collects_patch_approval_and_refresh(tmp_path):
    patch = str(tmp_path / "c.diff")
    approval = str(tmp_path / "a.json")
    _, calls, _, out = drive(["verify", "sympy__sympy-26063", patch, approval, True, True, "quit"])
    assert calls == [
        [
            "verify",
            "--task",
            "sympy__sympy-26063",
            "--patch",
            patch,
            "--approval",
            approval,
            "--refresh-baseline",
        ]
    ]
    assert "not independent confirmation" in out
    _, calls, prompter, _ = drive(["verify", FIXTURE, patch, False, True, "quit"])
    assert calls == [["verify", "--task", FIXTURE, "--patch", patch]]
    assert not any("approval" in m.lower() for k, m, _ in prompter.shown if k == "text")


def test_profile_and_doctor_and_runs():
    _, calls, _, _ = drive(["profile", FIXTURE, True, "doctor", "runs", "quit"])
    assert calls == [["profile", "--task", FIXTURE], ["doctor"], ["runs"]]


def test_replay_lists_recorded_runs_with_labels_and_pacing():
    _, calls, prompter, out = drive(["replay", RUN_26063, "fast", "quit"])
    runs = prompter.shown[1][2]
    assert len([o for o in runs if o.value != menu.BACK]) == 3
    assert all("RECORDED autonomous investigation" in o.label for o in runs[:3])
    assert any("independently verified 1.97×" in o.label for o in runs)
    assert calls == [["replay", "--run-id", RUN_26063, "--speed", "20", "--max-gap", "2"]]
    assert "starts no Docker" in out


def test_replay_with_missing_bundle_reports_and_returns(tmp_path):
    state = menu.State(bundle=tmp_path / "missing")
    _, calls, _, out = drive(["replay", "quit"], state=state)
    assert calls == [] and "missing or invalid" in out


def test_settings_changes_paths_for_later_commands(tmp_path):
    root = tmp_path / "repo"
    answers = [
        "settings",
        "root",
        str(root),
        "artifacts",
        str(tmp_path / "out"),
        menu.BACK,
        "optimize",
        "scripted",
        FIXTURE,
        True,
        "doctor",
        "settings",
        "reset",
        menu.BACK,
        "runs",
        "quit",
    ]
    _, calls, _, out = drive(answers)
    assert calls[0] == [
        "optimize",
        "--task",
        FIXTURE,
        "--root",
        str(root),
        "--artifacts",
        str(tmp_path / "out"),
    ]
    assert calls[1] == ["doctor", "--root", str(root), "--artifacts", str(tmp_path / "out")]
    assert calls[2] == ["runs"]
    assert f"root: {root}" in out


def test_serve_validates_port():
    _, calls, _, _ = drive(["serve", "abc", "serve", "8123", True, "quit"])
    assert calls == [["serve", "--port", "8123"]]


def test_exit_codes_are_explained():
    _, _, _, out = drive(["doctor", "quit"], runner=lambda argv: ExitCode.INCONCLUSIVE)
    assert "exit 4 (inconclusive (reported as measured))" in out


def test_default_runner_uses_direct_command_and_restores_signals(monkeypatch, capsys):
    seen = []

    def fake_main(argv):
        seen.append(argv)
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # as an interrupted command leaves it
        raise SystemExit(2)

    before = signal.getsignal(signal.SIGINT)
    monkeypatch.setattr(app, "main", fake_main)
    assert menu.default_runner(["runs"]) == 2
    assert seen == [["runs"]]
    assert signal.getsignal(signal.SIGINT) == before


def test_repeated_real_operations_leave_no_observer_threads_or_state(capsys):
    def renderers():
        return [t for t in threading.enumerate() if t.name == "perfpilot-render"]

    existing = set(renderers())
    answers = []
    for _ in range(3):
        answers += ["replay", RUN_26063, "instant", "runs"]
    code, _, prompter, _ = drive([*answers, "quit"], runner=menu.default_runner)
    assert code == 0 and prompter.pauses == 6
    output = capsys.readouterr().out
    assert output.count("HISTORICAL REPLAY") == 3
    assert [t for t in renderers() if t not in existing] == []
    assert _observer.get() is None
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_no_arguments_without_a_terminal_keeps_usage_error(monkeypatch):
    monkeypatch.setattr(app, "interactive_terminal", lambda: False)
    with pytest.raises(SystemExit) as raised:
        app.main([])
    assert raised.value.code == ExitCode.USAGE


def test_no_arguments_in_a_terminal_opens_the_menu(monkeypatch):
    monkeypatch.setattr(app, "interactive_terminal", lambda: True)
    monkeypatch.setattr(menu, "interactive", lambda: 42)
    assert app.main([]) == 42
    assert app.main(["tasks", "--json"]) == 0  # direct commands are unaffected


def test_interactive_terminal_requires_both_streams_and_a_real_term(monkeypatch):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdin", Tty())
    monkeypatch.setattr("sys.stdout", Tty())
    monkeypatch.setenv("TERM", "xterm-256color")
    assert app.interactive_terminal() is True
    monkeypatch.setenv("TERM", "dumb")
    assert app.interactive_terminal() is False
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr("sys.stdout", io.StringIO())
    assert app.interactive_terminal() is False


def test_menu_import_does_not_load_engine_or_providers():
    import subprocess
    import sys

    script = (
        "import sys, perfpilot.cli.menu\n"
        "heavy = [m for m in ('docker', 'openai', 'google.genai', 'langgraph', 'questionary') "
        "if m in sys.modules]\n"
        "assert not heavy, heavy\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def write_manifest(folder, auth_id, status, consumed=False):
    from perfpilot.evaluation.authorization import LiveAuthorization

    auth = LiveAuthorization(
        authorization_id=auth_id,
        authorization_status=status,
        task="sympy__sympy-26063",
        repository="sympy/sympy",
        revision="0" * 40,
        workload_sha256="0" * 64,
        original_image_id="sha256:" + "1" * 64,
        prepared_images={"verify": "2" * 64, "profile": "3" * 64},
        snapshot_id="4" * 64,
        index_id="5" * 64,
        chunks=3,
        representation_hashes_sha256="6" * 64,
        sie_model_key="7" * 64,
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_revision="r1",
        reranking_model="Qwen/Qwen3-Reranker-4B",
        reranking_revision="r2",
        provider="openai",
        model="gpt-6.2-sol",
        llm_run_usd=2,
        llm_cumulative_usd=20,
        sie_cumulative_usd=5,
        sie_token_limit=100_000_000,
        sie_request_limit=3000,
        artifact_root=str(folder.parent),
        prepared_at="2026-12-06T12:00:00+00:00",
    )
    path = folder / f"{auth_id}.json"
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(auth.model_dump_json())
    if consumed:
        (folder / f"{auth_id}.consumed.json").write_text("{}")
    return path


def _stub_ledgers(monkeypatch: pytest.MonkeyPatch) -> None:
    from perfpilot.evaluation import authorization

    monkeypatch.setattr(
        authorization,
        "sie_budget_readonly",
        lambda _store: {
            "settled_plus_reserved_usd": 0.0,
            "conservative_input_tokens": 0,
            "http_attempts": 0,
            "unknown_charges": 0,
        },
    )
    monkeypatch.setattr(authorization, "llm_exposure", lambda _ledger: 0.0)


def test_live_journey_reviews_the_approved_manifest_before_running(tmp_path, monkeypatch):
    _stub_ledgers(monkeypatch)
    folder = tmp_path / "authorizations"
    approved = write_manifest(folder, "a" * 32, "approved")
    write_manifest(folder, "b" * 32, "pending_operator_approval")
    write_manifest(folder, "c" * 32, "approved", consumed=True)
    state = menu.State(artifacts=tmp_path)
    code, calls, prompter, out = drive(
        ["optimize", "live", "sympy__sympy-26063", str(approved), True, "quit"], state=state
    )
    assert calls == [
        [
            "optimize",
            "--task",
            "sympy__sympy-26063",
            "--live",
            "--approval",
            str(approved),
            "--artifacts",
            str(tmp_path),
        ]
    ]
    modes = {o.value: o for o in prompter.shown[1][2]}
    assert "LIVE" in modes["live"].label and "SCRIPTED" in modes["scripted"].label
    tasks = {o.value: o for o in prompter.shown[2][2]}
    assert tasks["sympy__sympy-26063"].disabled is None
    assert all(tasks[t].disabled for t in tasks if t not in {"sympy__sympy-26063", menu.BACK})
    manifests = {o.value: o for o in prompter.shown[3][2]}
    assert manifests[str(approved)].disabled is None
    assert "pending operator approval" in manifests[str(folder / ("b" * 32 + ".json"))].disabled
    assert "already consumed" in manifests[str(folder / ("c" * 32 + ".json"))].disabled
    assert "openai gpt-6.2-sol" in out and "maximum new LLM charge: $2.00" in out
    assert "consumed before dispatch" in out
    assert [k for k, m, _ in prompter.shown if k == "confirm"] == ["confirm"]


def test_live_journey_can_prepare_an_authorization_request(tmp_path):
    state = menu.State(artifacts=tmp_path)
    _, calls, _, out = drive(
        ["optimize", "live", "sympy__sympy-26063", "prepare", "gemini", True, "quit"], state=state
    )
    assert calls == [
        [
            "optimize",
            "--task",
            "sympy__sympy-26063",
            "--live",
            "--provider",
            "gemini",
            "--artifacts",
            str(tmp_path),
        ]
    ]
    assert "no paid inference" in out.lower()


def test_live_journey_declined_confirmation_runs_nothing(tmp_path, monkeypatch):
    _stub_ledgers(monkeypatch)
    approved = write_manifest(tmp_path / "authorizations", "a" * 32, "approved")
    state = menu.State(artifacts=tmp_path)
    _, calls, _, _ = drive(
        ["optimize", "live", "sympy__sympy-26063", str(approved), False, "quit"], state=state
    )
    assert calls == []
