"""M24.3 pre-freeze workload validation tests (100% offline, fake container smoke runner)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from perfpilot.api.app import create_app as create_public_app
from perfpilot.cli.settings import resolve_paths
from perfpilot.schemas.workload_discovery import ContainerSmokeResult
from perfpilot.studio import local, oneclick, parent, workload_validate
from perfpilot.studio.app import create_app
from perfpilot.studio.security import SessionGate
from perfpilot.studio.supervisor import RunSupervisor

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "sha256:" + "a" * 64


def _git(repo: Path, *args: str) -> str:
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def _make_saved_repo(tmp_path: Path, *, with_image: bool = True) -> tuple[str, dict[str, str]]:
    repo = tmp_path / "repositories" / "widget"
    (repo / "widget").mkdir(parents=True)
    (repo / "widget/__init__.py").write_text("def work(n):\n    return sum(range(n))\n")
    (repo / "tests").mkdir()
    (repo / "tests/test_widget.py").write_text(
        "from widget import work\ndef test_work():\n    assert work(4) == 6\n"
    )
    (repo / "pyproject.toml").write_text('[project]\nname = "widget"\n')
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")

    rid = local.local_id("widget")
    analysis = local.analyze(tmp_path, rid)
    proposal = analysis["proposal"]
    workload = (
        "from widget import work\n\n"
        "REPETITIONS = 10\n\n"
        "def setup():\n    pass\n\n"
        "def workload():\n    return [work(50) for _ in range(REPETITIONS)]\n"
    )
    files = {
        "dockerfile": proposal["dockerfile"],
        "workload": workload,
        "config": proposal["config"],
    }
    local.save(tmp_path, rid, files)
    if with_image:
        local.set_image_id(tmp_path, rid, IMAGE)
        files = {k: v or "" for k, v in local.saved_files(tmp_path, rid).items()}
    return rid, files


def _good_smoke(median: float = 0.85, cv: float = 0.01) -> ContainerSmokeResult:
    return ContainerSmokeResult(
        executed=True,
        setup_ok=True,
        workload_ok=True,
        repeatable=True,
        output_digest="b" * 64,
        sample_seconds=[median, median, median],
        median_seconds=median,
        cv=cv,
        stable=cv <= 0.05,
        profile_signal_ok=True,
        baseline_tests_ok=True,
        problems=[],
    )


def test_static_check_catches_disallowed_patterns():
    ok = (
        "from widget import work\n\n"
        "def setup():\n    pass\n\n"
        "def workload():\n    return work(10)\n"
    )
    assert workload_validate.static_check(ok).valid is True

    cases = [
        ("def setup(:\n", "syntax error"),
        ("def setup():\n    pass\n", "missing top-level def workload()"),
        ("def workload():\n    pass\n", "missing top-level def setup()"),
        (
            f"# {local.TEMPLATE_MARKER}\ndef setup(): pass\ndef workload(): pass\n",
            "template marker",
        ),
        (
            "import time\ndef setup(): pass\ndef workload(): time.sleep(1)\n",
            "time.sleep",
        ),
        (
            "import requests\ndef setup(): pass\ndef workload(): pass\n",
            "requests",
        ),
        (
            "import subprocess\ndef setup(): pass\ndef workload(): pass\n",
            "subprocess",
        ),
        (
            'def setup(): pass\ndef workload(): open("out.txt", "w")\n',
            "disallowed file write mode",
        ),
    ]
    for src, expected in cases:
        res = workload_validate.static_check(src)
        assert not res.valid and any(expected in p for p in res.problems), (src, res.problems)

    oversized = workload_validate.static_check(ok, max_bytes=10)
    assert not oversized.valid and any("exceeds" in p for p in oversized.problems)


def test_calibrate_repetitions_is_deterministic():
    src = "REPETITIONS = 10\ndef setup(): pass\ndef workload(): pass\n"
    # Already in band [0.5, 3.0]
    same, cal_same = workload_validate.calibrate_repetitions(src, 1.0)
    assert same == src and not cal_same.applied and cal_same.calibrated_repetitions == 10

    # Too fast -> scales up toward 1.0 s
    fast_src, cal_fast = workload_validate.calibrate_repetitions(src, 0.1)
    assert cal_fast.applied and cal_fast.calibrated_repetitions == 100
    assert "REPETITIONS = 100" in fast_src

    # Too slow -> scales down toward 1.5 s
    slow_src, cal_slow = workload_validate.calibrate_repetitions(src, 6.0)
    assert cal_slow.applied and cal_slow.calibrated_repetitions == 3
    assert "REPETITIONS = 3" in slow_src

    # No REPETITIONS constant
    no_reps = "def setup(): pass\ndef workload(): pass\n"
    out, cal_none = workload_validate.calibrate_repetitions(no_reps, 0.05)
    assert out == no_reps and not cal_none.applied and cal_none.initial_repetitions is None


def test_validate_workload_smoke_gates_and_missing_image(tmp_path):
    artifacts = tmp_path / "artifacts" / "cli"
    rid_no_img, _ = _make_saved_repo(tmp_path, with_image=False)
    rec = workload_validate.validate_workload(
        tmp_path, artifacts, rid_no_img, smoke_runner=lambda t, s: _good_smoke()
    )
    assert not rec.valid and rec.smoke is None
    assert any("Docker image" in p for p in rec.problems)

    # Now pin image and verify pass + failure gates
    local.set_image_id(tmp_path, rid_no_img, IMAGE)
    ok = workload_validate.validate_workload(
        tmp_path, artifacts, rid_no_img, smoke_runner=lambda t, s: _good_smoke(median=0.1)
    )
    assert ok.valid is True
    assert ok.calibration is not None and ok.calibration.calibrated_repetitions == 100

    # Non-repeatable
    bad_rep = workload_validate.validate_workload(
        tmp_path,
        artifacts,
        rid_no_img,
        smoke_runner=lambda t, s: _good_smoke().model_copy(update={"repeatable": False}),
    )
    assert not bad_rep.valid and any("repeatable" in p for p in bad_rep.problems)

    # Unstable CV > 0.05
    bad_cv = workload_validate.validate_workload(
        tmp_path,
        artifacts,
        rid_no_img,
        smoke_runner=lambda t, s: _good_smoke(cv=0.08),
    )
    assert not bad_cv.valid and any("CV exceeds" in p for p in bad_cv.problems)

    # Failing baseline tests
    bad_tests = workload_validate.validate_workload(
        tmp_path,
        artifacts,
        rid_no_img,
        smoke_runner=lambda t, s: _good_smoke().model_copy(update={"baseline_tests_ok": False}),
    )
    assert not bad_tests.valid and any("correctness tests" in p for p in bad_tests.problems)


def test_digest_binding_stale_invalidation_and_oneclick_blocking(tmp_path, monkeypatch):
    artifacts = tmp_path / "artifacts" / "cli"
    rid, files = _make_saved_repo(tmp_path, with_image=True)
    monkeypatch.setattr(
        "perfpilot.studio.repositories.inspect_image", lambda ref: {"id": IMAGE}
    )

    rec = workload_validate.validate_workload(
        tmp_path, artifacts, rid, smoke_runner=lambda t, s: _good_smoke()
    )
    assert rec.valid is True
    st = workload_validate.validation_status(tmp_path, rid)
    assert st["state"] == "valid"

    req = SimpleNamespace(
        provider="gemini",
        policy="m18",
        contract_id=None,
        indexing_usd=0.25,
        inference_usd=0.50,
        combined_usd=0.75,
        deadline_minutes=30,
        dockerfile=files["dockerfile"],
        workload=files["workload"],
        config=files["config"],
    )
    plan = oneclick.create(tmp_path, artifacts, rid, req)
    assert plan["files"]["workload_validation_sha256"] == st["validation_sha256"]

    # Editing workload.py makes validation stale and blocks oneclick.create
    edited_req = SimpleNamespace(
        **{
            **req.__dict__,
            "workload": files["workload"] + "\n# edited\n",
        }
    )
    with pytest.raises(parent.ParentError, match="failed or stale") as exc:
        oneclick.create(tmp_path, artifacts, rid, edited_req)
    assert exc.value.status == 422
    assert workload_validate.validation_status(tmp_path, rid)["state"] == "stale"

    # Failed validation also blocks oneclick.create
    workload_validate.validate_workload(
        tmp_path,
        artifacts,
        rid,
        smoke_runner=lambda t, s: _good_smoke(cv=0.12),
    )
    with pytest.raises(parent.ParentError, match="failed or stale") as exc2:
        oneclick.create(tmp_path, artifacts, rid, edited_req)
    assert exc2.value.status == 422


def test_repair_budget_is_capped(tmp_path):
    artifacts = tmp_path / "artifacts" / "cli"
    rid, _ = _make_saved_repo(tmp_path, with_image=True)
    r1 = workload_validate.validate_workload(
        tmp_path,
        artifacts,
        rid,
        smoke_runner=lambda t, s: _good_smoke(cv=0.10),
        max_repair_attempts=2,
        record_repair_attempt=True,
    )
    assert r1.repair_attempts == 1
    r2 = workload_validate.validate_workload(
        tmp_path,
        artifacts,
        rid,
        smoke_runner=lambda t, s: _good_smoke(cv=0.10),
        max_repair_attempts=2,
        record_repair_attempt=True,
    )
    assert r2.repair_attempts == 2
    with pytest.raises(local.OnboardingError, match="Repair budget exhausted") as exc:
        workload_validate.validate_workload(
            tmp_path,
            artifacts,
            rid,
            smoke_runner=lambda t, s: _good_smoke(cv=0.10),
            max_repair_attempts=2,
            record_repair_attempt=True,
        )
    assert exc.value.status == 422
    saved_json = json.loads(
        (local.config_dir(tmp_path, rid) / "workload.validation.json").read_text()
    )
    assert saved_json["repair_attempts"] == 2


def test_studio_validate_route_and_public_api_404(tmp_path, monkeypatch):
    rid, _ = _make_saved_repo(tmp_path, with_image=False)
    artifacts = tmp_path / "artifacts" / "cli"
    artifacts.mkdir(parents=True)
    paths = resolve_paths(tmp_path, ROOT / "demo/evidence-m19", artifacts)
    gate = SessionGate(8000, allowed_hosts=frozenset({"testserver"}))
    supervisor = RunSupervisor(tmp_path, tmp_path / "studio")
    app = create_app(paths, gate=gate, supervisor=supervisor)

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            sess = await client.post(
                "/api/v1/studio/session",
                json={"token": gate.launch_token},
                headers={"Origin": "http://testserver"},
            )
            csrf = sess.json()["csrf"]
            resp = await client.post(
                f"/api/v1/studio/local/{rid}/workload/validate",
                json={},
                headers={"Origin": "http://testserver", "x-perfpilot-csrf": csrf},
            )
            assert resp.status_code == 200
            assert resp.json()["validation"]["valid"] is False
            assert any("Docker image" in p for p in resp.json()["validation"]["problems"])

        pub = create_public_app(ROOT / "demo/evidence-m19")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=pub), base_url="http://test"
        ) as pclient:
            assert (
                await pclient.post(f"/api/v1/studio/local/{rid}/workload/validate", json={})
            ).status_code == 404

    asyncio.run(go())
