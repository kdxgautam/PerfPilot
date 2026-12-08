"""M15 offline path on real Docker: the fixture image driven through a custom TOML config."""

import json
from pathlib import Path

import pytest
from test_cli_fixture import jsonl, labelled_containers, require_fixture, scripted_patch

from perfpilot.cli import app, execute
from perfpilot.cli.codes import ExitCode

pytestmark = pytest.mark.integration
CONFIG = Path("examples/custom/fixture/perfpilot.toml")


def final(capsys):
    lines = jsonl(capsys.readouterr().out)
    assert lines[-1]["type"] == "result"
    return lines[-1]


def run_approved(tmp_path, runtime, argv, capsys):
    """Run; if refused for preparation, approve exactly the printed request and run again."""
    code = app.main([*argv, "--json"], runtime=runtime)
    result = final(capsys)
    if code != ExitCode.REFUSED:  # prepared image already present from an earlier run
        return code, result
    request = result["result"]["approval_request"]
    assert request["task"] == "custom-fixture"
    approval = tmp_path / f"{request['purpose']}-approval.json"
    approval.write_text(json.dumps({**request, "status": "approved"}))
    code = app.main([*argv, "--json", "--approval", str(approval)], runtime=runtime)
    return code, final(capsys)


def test_custom_config_check_profile_and_verify(tmp_path, capsys):
    require_fixture()
    before = {c.id for c in labelled_containers()}
    runtime = execute.Runtime(root=tmp_path / "cli")

    assert app.main(["repo", "check", "--json", "--config", str(CONFIG)], runtime=runtime) == 0
    check = final(capsys)["result"]
    assert check["problems"] == [] and check["image_id"].startswith("sha256:")

    code, result = run_approved(tmp_path, runtime, ["profile", "--config", str(CONFIG)], capsys)
    assert code == ExitCode.OK, result
    assert result["result"]["status"] == "succeeded"

    patch = scripted_patch(tmp_path)
    verify = ["verify", "--config", str(CONFIG), "--patch", str(patch)]
    code, result = run_approved(tmp_path, runtime, verify, capsys)
    assert code in {ExitCode.OK, ExitCode.NOT_ACCEPTED, ExitCode.INCONCLUSIVE}, result
    payload = result["result"]
    assert payload["baseline"]["valid"] is True
    assert (tmp_path / "cli" / "custom" / "custom-fixture").is_dir()

    assert {c.id for c in labelled_containers()} == before
