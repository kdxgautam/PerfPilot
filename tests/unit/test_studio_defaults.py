"""`perfpilot studio` defaults: port 8765, newest valid bundle, explicit overrides kept."""

import shutil
from pathlib import Path

import pytest

from perfpilot.cli import app
from perfpilot.cli.settings import STUDIO_PORT, studio_bundle

ROOT = Path(__file__).resolve().parents[2]


def bundles(root: Path, *names: str) -> None:
    for name in names:
        (root / "demo" / name).mkdir(parents=True)


def test_prefers_the_m19_bundle_when_present_and_valid(tmp_path):
    bundles(tmp_path, "evidence-m19", "evidence")
    assert studio_bundle(tmp_path, valid=lambda p: True) == tmp_path / "demo/evidence-m19"


def test_falls_back_to_demo_evidence_when_m19_is_absent_or_invalid(tmp_path):
    bundles(tmp_path, "evidence")
    assert studio_bundle(tmp_path, valid=lambda p: True) == tmp_path / "demo/evidence"
    bundles(tmp_path, "evidence-m19")
    invalid_m19 = lambda p: p.name != "evidence-m19"  # noqa: E731
    assert studio_bundle(tmp_path, valid=invalid_m19) == tmp_path / "demo/evidence"


def test_no_valid_bundle_resolves_to_the_fallback_so_startup_fails_loudly(tmp_path):
    assert studio_bundle(tmp_path, valid=lambda p: False) == tmp_path / "demo/evidence"


def test_explicit_bundle_is_kept_even_when_m19_exists(tmp_path, monkeypatch):
    bundles(tmp_path, "evidence-m19", "evidence", "custom")
    chosen = studio_bundle(tmp_path, tmp_path / "demo/custom", valid=lambda p: True)
    assert chosen == tmp_path / "demo/custom"
    monkeypatch.chdir(tmp_path)
    assert studio_bundle(tmp_path, Path("demo/evidence"), valid=lambda p: True) == (
        tmp_path / "demo/evidence"
    )


def test_real_checkout_defaults_to_the_validated_m19_bundle():
    assert studio_bundle(ROOT) == ROOT / "demo/evidence-m19"


def test_parser_defaults_and_overrides():
    parser = app.build_parser()
    default = parser.parse_args(["studio"])
    assert default.port == STUDIO_PORT == 8765 and default.bundle is None
    custom = parser.parse_args(["studio", "--port", "9000", "--bundle", "demo/evidence"])
    assert custom.port == 9000 and custom.bundle == Path("demo/evidence")
    assert parser.parse_args(["serve"]).port == 8000  # the read-only viewer is unchanged
    help_text = parser._subparsers._group_actions[0].choices["studio"].format_help()
    assert "8765" in help_text and "evidence-m19" in help_text and "repositories" in help_text


@pytest.fixture
def launched(monkeypatch):
    calls = {}

    def run(asgi, host, port):
        calls.update(app=asgi, host=host, port=port)

    def create_app(paths, port, gate):
        calls.update(paths=paths, created_port=port)
        return "asgi"

    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setattr("perfpilot.studio.app.create_app", create_app)
    return calls


def checkout(tmp_path: Path, *names: str) -> Path:
    for name in names:
        shutil.copytree(ROOT / "demo/evidence-m19", tmp_path / "demo" / name)
    (tmp_path / "frontend/dist").mkdir(parents=True)
    (tmp_path / "frontend/dist/index.html").write_text("<html></html>")
    (tmp_path / "repositories/widget").mkdir(parents=True)
    return tmp_path


def test_bare_command_launches_with_defaults_and_reports_discovery(launched, tmp_path, capsys):
    root = checkout(tmp_path, "evidence-m19", "evidence")
    assert app.main(["studio", "--root", str(root)]) == 0
    assert launched["host"] == "127.0.0.1" and launched["port"] == launched["created_port"] == 8765
    paths = launched["paths"]
    assert paths.bundle == root / "demo/evidence-m19" and paths.root == root
    err = capsys.readouterr().err
    assert "http://127.0.0.1:8765/studio#token=" in err
    assert f"{root / 'repositories'} (1 found)" in err and str(root / "repository_configs") in err


def test_bare_command_falls_back_and_explicit_flags_win(launched, tmp_path):
    root = checkout(tmp_path, "evidence")
    assert app.main(["studio", "--root", str(root)]) == 0
    assert launched["paths"].bundle == root / "demo/evidence"
    shutil.copytree(ROOT / "demo/evidence-m19", root / "demo/evidence-m19")
    assert app.main(["studio", "--root", str(root), "--port", "9123",
                     "--bundle", str(root / "demo/evidence")]) == 0  # fmt: skip
    assert launched["port"] == 9123 and launched["paths"].bundle == root / "demo/evidence"
