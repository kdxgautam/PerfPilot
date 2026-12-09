"""M19 investigation policy bound to single-use live manifests (registered and custom tasks).
Every external effect is faked."""

import asyncio
import json
from pathlib import Path

import pytest
from test_cli_custom_live import Custom
from test_cli_custom_live import approve as approve_custom
from test_cli_live import TASK, Harness

from perfpilot.cli import live as live_module
from perfpilot.cli.codes import ExitCode
from perfpilot.evaluation.authorization import LiveAuthorization, load_custom_authorization

ROOT = Path(__file__).resolve().parents[2]


def preflight(harness, capsys, *extra):
    code = harness.main(
        ["optimize", "--task", TASK, "--live", "--provider", "openai", *extra, "--json"]
    )
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]
    return code, lines[-1]["result"]


def test_new_manifests_bind_the_selected_policy(tmp_path, capsys):
    harness = Harness(tmp_path)
    code, out = preflight(harness, capsys, "--investigation-policy", "m19")
    assert code == ExitCode.REFUSED
    auth = LiveAuthorization.model_validate_json(
        Path(out["approval_request"]["manifest"]).read_text()
    )
    assert auth.investigation_policy == "m19" and harness.paid() == []
    (tmp_path / "default").mkdir()
    default = Harness(tmp_path / "default")
    _, out = preflight(default, capsys)
    data = json.loads(Path(out["approval_request"]["manifest"]).read_text())
    assert data["investigation_policy"] == "m18"


def test_approved_policy_reaches_the_workflow_and_old_manifests_stay_m18(
    tmp_path, capsys, monkeypatch
):
    configs = []

    async def run_optimization(spec, index, model, config, retrieval, live_approved):
        configs.append(config.investigation_policy)
        raise RuntimeError("stop after configuration")

    monkeypatch.setattr("perfpilot.agents.workflow.run_optimization", run_optimization)
    harness = Harness(tmp_path)
    _, out = preflight(harness, capsys, "--investigation-policy", "m19")
    data = json.loads(Path(out["approval_request"]["manifest"]).read_text())
    for policy in ("m19", None):
        if policy is None:
            data.pop("investigation_policy")  # a manifest written before M19
        auth = LiveAuthorization.model_validate(data)
        with pytest.raises(RuntimeError):
            asyncio.run(live_module._run(None, None, None, None, auth))
    assert configs == ["m19", "m18"]


def test_policy_flag_is_refused_with_an_approval(tmp_path, capsys):
    harness = Harness(tmp_path)
    code, _ = preflight(
        harness, capsys, "--approval", str(tmp_path / "a.json"), "--investigation-policy", "m19"
    )
    assert code == ExitCode.USAGE and harness.paid() == []


def test_custom_manifests_bind_the_policy(tmp_path, capsys):
    h = Custom(tmp_path)
    code, out = h.live(capsys, "--provider", "openai", "--investigation-policy", "m19")
    assert code == ExitCode.REFUSED, out
    manifest = Path(out["approval_request"]["manifest"])
    assert load_custom_authorization(manifest).investigation_policy == "m19"
    approve_custom(manifest)
    code, result = h.live(capsys, "--approval", str(manifest))
    assert code == ExitCode.OK, result


def test_historical_m18_manifests_load_as_m18():
    paths = sorted(ROOT.glob("docs/milestones/M18-evidence/e*-*/authorization.json"))
    assert len(paths) == 3
    for path in paths:
        auth = LiveAuthorization.model_validate_json(path.read_text())
        assert auth.investigation_policy == "m18"
        assert "investigation_policy" not in json.loads(path.read_text())


def test_historical_evidence_checksums_verify():
    import hashlib

    checked = 0
    for sums in sorted(ROOT.glob("docs/milestones/M1[78]-evidence/**/SHA256SUMS")):
        for line in sums.read_text().splitlines():
            digest, name = line.split(maxsplit=1)
            data = (sums.parent / name.strip()).read_bytes()
            assert hashlib.sha256(data).hexdigest() == digest, (sums, name)
            checked += 1
    assert checked >= 40
