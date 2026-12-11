"""M20: `perfpilot replay` can play the live demonstrations, selected by run id only."""

from pathlib import Path

from perfpilot.cli import main

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "demo/evidence-m19"
M19 = "a37e969c8b0b45e09cc0274977a7bc9f"


def test_replay_plays_a_demonstration_by_run_id(capsys):
    code = main(["replay", "--bundle", str(BUNDLE), "--run-id", M19, "--instant", "--plain"])
    out = capsys.readouterr().out
    assert code == 0
    assert "HISTORICAL REPLAY" in out and M19 in out
    assert "independent confirmation: accepted" in out and "2.106" in out
    assert "No Docker, retrieval provider or inference is started" in out


def test_task_still_selects_only_the_evaluation_run(capsys):
    code = main(
        ["replay", "--bundle", str(BUNDLE), "--task", "sympy__sympy-26063", "--instant", "--plain"]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "54de8f1810c8407a857af5d24ebda584" in out and M19 not in out


def test_unknown_run_lists_demonstrations(capsys):
    code = main(["replay", "--bundle", str(BUNDLE), "--run-id", "0" * 32, "--instant", "--plain"])
    err = capsys.readouterr().err
    assert code == 2
    assert M19 in err and "demonstration" in err
