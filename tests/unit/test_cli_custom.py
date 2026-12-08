"""M15 CLI wiring: --config for verify/profile and the read-only ``repo check``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from perfpilot.cli import app, execute
from perfpilot.cli.codes import ExitCode

IMAGE = "sha256:" + "a" * 64
READY = {
    "original_present": True,
    "original_image_id": IMAGE,
    "prepared_key": "2" * 64,
    "prepared_present": True,
}
MISSING = {**READY, "prepared_present": False}
CONFIG = f"""schema_version = 1

[task]
id = "demo-repo"
repository = "example/demo"
revision = "{"b" * 40}"

[image]
reference = "perfpilot-custom/demo:1"
id = "{IMAGE}"
repository_dir = "/workspace/repo"

[workload]
file = "workload.py"

[correctness]
selections = [["test"]]

[paths]
writable = ["pkg"]
protected = ["test"]
"""
WORKLOAD = "from pkg.core import run\n\n\ndef workload():\n    run()\n"
LOCAL = {
    "id": IMAGE,
    "tags": ["perfpilot-custom/demo:1"],
    "working_dir": "/workspace/repo",
    "volumes": [],
    "onbuild": [],
    "user": "",
}


def forbidden(*args, **kwargs):
    raise AssertionError("engine must not be called")


def config_file(tmp_path: Path, text: str = CONFIG) -> Path:
    directory = tmp_path / "repo-config"
    directory.mkdir(exist_ok=True)
    (directory / "workload.py").write_text(WORKLOAD)
    path = directory / "perfpilot.toml"
    path.write_text(text)
    return path


def runtime(tmp_path: Path, status=READY, image=LOCAL, snapshot=READY):  # noqa: ANN001, ANN201
    async def preparation(spec, purpose):
        return status

    async def snapshot_status(spec, retrieval):
        return snapshot

    return execute.Runtime(
        root=tmp_path / "cli",
        preparation_status=preparation,
        verify_candidate=forbidden,
        profile_workload=forbidden,
        build_index=forbidden,
        make_provider=forbidden,
        run_optimization=forbidden,
        extra={"inspect_image": lambda reference: image, "snapshot_status": snapshot_status},
    )


def run(argv, rt, capsys):  # noqa: ANN001, ANN201
    code = app.main(argv, runtime=rt)
    out, err = capsys.readouterr()
    return code, out, err


def result(out: str) -> dict:
    final = json.loads(out.splitlines()[-1])
    assert final["type"] == "result"
    return final["result"]


@pytest.mark.parametrize("command", [["profile"], ["verify", "--patch", "x.diff"]])
def test_task_and_config_are_mutually_exclusive_and_one_is_required(tmp_path, capsys, command):
    path = config_file(tmp_path)
    rt = runtime(tmp_path)
    both = ["--task", "algorithmic-fixture-v2", "--config", str(path)]
    for extra in ([], both):
        with pytest.raises(SystemExit) as stopped:
            app.main([*command, "--json", *extra], runtime=rt)
        assert stopped.value.code == ExitCode.USAGE


def test_invalid_config_is_a_usage_error_before_any_engine_call(tmp_path, capsys):
    path = config_file(tmp_path, CONFIG.replace('writable = ["pkg"]', 'writable = ["../x"]'))
    code, _, err = run(["profile", "--plain", "--config", str(path)], runtime(tmp_path), capsys)
    assert code == ExitCode.USAGE
    assert "repo-config/perfpilot.toml" in err


def test_custom_id_cannot_shadow_a_registered_task(tmp_path, capsys):
    path = config_file(tmp_path, CONFIG.replace('"demo-repo"', '"algorithmic-fixture-v2"'))
    code, _, err = run(["profile", "--plain", "--config", str(path)], runtime(tmp_path), capsys)
    assert code == ExitCode.USAGE and "collides" in err


def test_custom_preparation_always_needs_an_exact_approval(tmp_path, capsys):
    path = config_file(tmp_path)
    rt = runtime(tmp_path, status=MISSING)
    code, out, _ = run(["profile", "--json", "--config", str(path)], rt, capsys)
    assert code == ExitCode.REFUSED
    request = result(out)["approval_request"]
    assert request["task"] == "demo-repo" and request["purpose"] == "profile"
    assert request["original_image_id"] == IMAGE
    assert request["artifact_root"] == str(tmp_path / "cli" / "custom" / "demo-repo")

    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({**request, "status": "approved", "prepared_key": "9" * 64}))
    argv = ["profile", "--json", "--config", str(path), "--approval", str(approval)]
    code, out, _ = run(argv, rt, capsys)
    assert code == ExitCode.REFUSED and "prepared_key" in out


def test_custom_verify_runs_the_config_spec(tmp_path, capsys):
    path = config_file(tmp_path)
    patch = tmp_path / "candidate.diff"
    patch.write_text("diff --git a/pkg/a.py b/pkg/a.py\n--- a/pkg/a.py\n+++ b/pkg/a.py\n")
    seen = {}

    async def verify_candidate(spec, *args):
        seen["spec"] = spec
        raise RuntimeError("stop after capture")

    rt = runtime(tmp_path)
    rt.verify_candidate = verify_candidate
    code, _, _ = run(
        ["verify", "--plain", "--config", str(path), "--patch", str(patch)], rt, capsys
    )
    assert code == ExitCode.INTERNAL_ERROR
    spec = seen["spec"]
    assert spec.benchmark_id == "demo-repo" and spec.environment.image == IMAGE
    assert spec.environment.artifact_dir == tmp_path / "cli" / "custom" / "demo-repo"


def test_repo_check_reports_identity_and_preparation_without_engines(tmp_path, capsys):
    path = config_file(tmp_path)
    rt = runtime(tmp_path, snapshot=MISSING)
    code, out, _ = run(["repo", "check", "--json", "--config", str(path)], rt, capsys)
    assert code == ExitCode.OK
    payload = result(out)
    assert payload["task"] == "demo-repo" and payload["problems"] == []
    assert payload["preparation"]["verify"]["prepared_present"] is True
    assert payload["preparation"]["snapshot"]["prepared_present"] is False
    assert len(payload["spec_sha256"]) == 64


@pytest.mark.parametrize(
    ("image", "phrase"),
    [
        (None, "not present locally"),
        ({**LOCAL, "id": "sha256:" + "c" * 64}, "not the pinned"),
        ({**LOCAL, "volumes": ["/data"]}, "VOLUME"),
    ],
)
def test_repo_check_refuses_unusable_images(tmp_path, capsys, image, phrase):
    path = config_file(tmp_path)
    rt = runtime(tmp_path, image=image)
    code, _, err = run(["repo", "check", "--plain", "--config", str(path)], rt, capsys)
    assert code == ExitCode.REFUSED and phrase in err


def test_registered_tasks_keep_their_artifact_layout(tmp_path, capsys):
    rt = runtime(tmp_path, status=MISSING)
    code, out, _ = run(["profile", "--json", "--task", "sympy__sympy-26063"], rt, capsys)
    assert code == ExitCode.REFUSED
    assert str(tmp_path / "cli" / "sympy__sympy-26063") in out
