"""M22.1 completed-investigation reports: genuine JMESPath run, tampering and access control.

The genuine run lives in git-ignored local artifacts; tests that need it skip when it is
absent. Tamper and access tests copy it into a temporary root first and never modify it.
"""

import asyncio
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from perfpilot.cli.settings import resolve_paths
from perfpilot.studio import local, reports
from perfpilot.studio.app import create_app
from perfpilot.studio.security import SessionGate
from perfpilot.studio.supervisor import RunSupervisor

ROOT = Path(__file__).resolve().parents[2]
REPO_ID = "local-jmespath-py-6dda38"
RUN = "92563f0d99044ce48fcf3c013cf3a5f4"
ACCEPTED = "bb2930a12a552327b3dda198a5544560b0b1fa1a3db85c21c265ee57a29c39c2"
REJECTED = "e7ad1c97d830954d581c607112426b6b4a7fbd525c7c5d95680c41447e30156a"
ARTIFACTS = ROOT / "artifacts/cli/custom" / REPO_ID
# M23 tabulate run: host-accepted and independently confirmed at 1.137x, but the later
# differential audit failed (docs/milestones/M23-evidence). Its host record stays unchanged.
AUDIT_FAILED_RUNS = {("tabulate", "6139b629150b4d6e9b1cc51c66708101"): 1.137}
# M23.2 TextDistance run: host-accepted, independently confirmed at 1.294x, and passed the
# 1,848-case in-memory differential check (docs/milestones/M23.md). Separate from the SymPy set.
CONFIRMED_LOCAL_RUNS = {("local-textdistance-6bd19c", "3fccc4c1290a47a3ba586acaefbd43ad"): 1.2941}
CONFIG = ROOT / "repository_configs" / REPO_ID
# Original config digest recorded with the Dec 12 JMESPath run (before M23.2 rebuilt the image).
GENUINE_CONFIG_SHA256 = "cca016e805691df9d5963f9004ce42b667ae26beccbda4b757155f7b9e2c7718"
genuine = pytest.mark.skipif(
    not (ARTIFACTS / RUN / RUN / "result.json").is_file()
    or not (CONFIG / "perfpilot.toml").is_file()
    or hashlib.sha256((CONFIG / "perfpilot.toml").read_bytes()).hexdigest()
    != GENUINE_CONFIG_SHA256,
    reason="the genuine JMESPath run is absent or superseded by a rebuilt local config",
)


def copy_run(tmp_path: Path) -> Path:
    """The run and its config under a temporary root, with recorded host paths rebased."""
    shutil.copytree(CONFIG, tmp_path / "repository_configs" / REPO_ID)
    target = tmp_path / "cli/custom" / REPO_ID
    target.mkdir(parents=True)
    keep = {RUN, "authorizations", "6ae2133128734d63814d1d9c44e2ca7c",
            "3ac74087889c4c848c3897544087e8ae", "d7e27ee629f843c0b17ab9dd433a1b15"}  # fmt: skip
    for name in keep:
        if (ARTIFACTS / name).exists():
            shutil.copytree(ARTIFACTS / name, target / name)
    old, new = str(ROOT / "artifacts/cli"), str(tmp_path / "cli")
    for path in target.rglob("*.json"):
        text = path.read_text()
        if old in text:
            path.write_text(text.replace(old, new))
    return tmp_path


@genuine
def test_genuine_run_report_matches_the_confirmed_candidate():
    art = ROOT / "artifacts/cli"
    data = reports.build(ROOT, art, REPO_ID, RUN)
    summary = data["summary"]
    assert summary["independently_verified"] and summary["host_verdict"] == "accepted"
    assert summary["confirmed_speedup"] == pytest.approx(1.1290021920445135)
    assert summary["tests"]["passed"] == 991 and summary["tests"]["failed"] == 0
    assert summary["total_seconds"] == pytest.approx(141.82475076599803)
    first, second = data["candidates"]
    assert first["host_verdict"] == "invalid_patch" and not first["independently_confirmed"]
    assert first["reason"] == "Malformed patch hunk" and first["initial_verification"] is None
    assert second["independently_confirmed"] and second["selected"]
    assert second["changes"] == [
        {"path": "jmespath/parser.py", "added": 17, "removed": 6, "symbols": ["_expression"]}
    ]
    shown = second["patch"].encode()
    assert hashlib.sha256(shown).hexdigest() == ACCEPTED
    workflow = json.loads((ARTIFACTS / RUN / RUN / "result.json").read_text())
    assert shown == workflow["selected_patch"].encode()
    confirmation = data["confirmation"]
    assert confirmation["baseline"]["cache_hit"] is False  # fresh baseline
    assert len(confirmation["candidate"]["performance"]["samples"]) == 5
    assert confirmation["observed_speedup_band"][0] > 1.05
    accounting = data["accounting"]
    assert accounting["llm_run_increase_usd"] == pytest.approx(0.05091)
    assert accounting["sie_run_increase_usd"] == pytest.approx(0.00061)
    assert accounting["sie_unresolved_added"] == 0
    assert data["investigation"]["hotspots"][0]["name"] == "_expression"
    assert len(data["investigation"]["retrieval"]["searches"]) == 2
    assert str(ROOT) not in json.dumps(data) and "/home/" not in json.dumps(data)
    patch, verified = reports.patch_bytes(ROOT, art, REPO_ID, RUN, ACCEPTED)
    assert verified and patch == shown
    _, rejected_verified = reports.patch_bytes(ROOT, art, REPO_ID, RUN, REJECTED)
    assert rejected_verified is False
    assert "Independently verified: yes" in reports.markdown(ROOT, art, REPO_ID, RUN)


@genuine
def test_other_local_outcomes_never_claim_a_speedup():
    art = ROOT / "artifacts/cli"
    for run in reports.runs(ROOT, art):
        if run["run_id"] == RUN:
            continue
        try:
            data = reports.build(ROOT, art, run["repository_id"], run["run_id"])
        except reports.ReportError:
            continue
        key = (run["repository_id"], run["run_id"])
        recorded = AUDIT_FAILED_RUNS.get(key)
        if recorded is None:
            recorded = CONFIRMED_LOCAL_RUNS.get(key)
        if recorded is not None:
            assert data["summary"]["independently_verified"]
            assert data["summary"]["confirmed_speedup"] == pytest.approx(recorded, abs=5e-4)
            continue
        assert not data["summary"]["independently_verified"]
        assert data["summary"]["confirmed_speedup"] is None
        assert not data["accepted_patch_available"]
        assert not any(c["independently_confirmed"] for c in data["candidates"])


@genuine
def test_tampered_patches_and_symlinks_are_refused(tmp_path):
    root = copy_run(tmp_path)
    art = root / "cli"
    assert reports.build(root, art, REPO_ID, RUN)["summary"]["independently_verified"]
    patch = art / "custom" / REPO_ID / RUN / "a905a9ff12f94c729a68ff50ea22360a/patch.diff"
    original = patch.read_bytes()
    patch.write_bytes(original.replace(b"led_handlers", b"led_handlerz", 1))
    with pytest.raises(reports.ReportError) as error:
        reports.build(root, art, REPO_ID, RUN)
    assert error.value.status == 409
    with pytest.raises(reports.ReportError):
        reports.patch_bytes(root, art, REPO_ID, RUN, ACCEPTED)
    patch.write_bytes(original)
    real = art / "custom" / REPO_ID / RUN / RUN / "result.json"
    moved = tmp_path / "elsewhere.json"
    shutil.move(real, moved)
    real.symlink_to(moved)
    with pytest.raises(reports.ReportError):
        reports.build(root, art, REPO_ID, RUN)
    assert not [r for r in reports.runs(root, art) if r["run_id"] == RUN]


@genuine
def test_report_routes_validate_identifiers_and_label_downloads(tmp_path):
    root = copy_run(tmp_path)
    paths = resolve_paths(root, ROOT / "demo/evidence-m19", root / "cli")
    gate = SessionGate(8000, allowed_hosts=frozenset({"testserver"}))
    app = create_app(paths, gate=gate, supervisor=RunSupervisor(root, tmp_path / "studio"))

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            base = f"/api/v1/studio/repositories/{REPO_ID}/runs/{RUN}"
            assert (await client.get(base + "/report")).status_code == 404  # no session
            await client.post("/api/v1/studio/session", json={"token": gate.launch_token},
                              headers={"Origin": "http://testserver"})  # fmt: skip
            listed = (await client.get("/api/v1/studio/investigations")).json()["items"]
            assert [(r["repository_id"], r["run_id"]) for r in listed] == [(REPO_ID, RUN)]
            report = (await client.get(base + "/report")).json()
            assert report["summary"]["independently_verified"]
            good = await client.get(f"{base}/patches/{ACCEPTED}.patch")
            assert good.status_code == 200
            assert hashlib.sha256(good.content).hexdigest() == ACCEPTED
            assert good.headers["x-perfpilot-independently-confirmed"] == "true"
            assert "confirmed.patch" in good.headers["content-disposition"]
            bad = await client.get(f"{base}/patches/{REJECTED}.patch")
            assert bad.headers["x-perfpilot-independently-confirmed"] == "false"
            assert "not-confirmed" in bad.headers["content-disposition"]
            assert (await client.get(f"{base}/report.md")).text.startswith("# PerfPilot run report")
            for path in (
                f"{base}/patches/{'0' * 64}.patch",
                f"{base}/patches/..%2F..%2Fresult.json.patch",
                f"/api/v1/studio/repositories/{REPO_ID}/runs/{'0' * 32}/report",
                f"/api/v1/studio/repositories/{REPO_ID}/runs/..%2F{RUN}/report",
                f"/api/v1/studio/repositories/sympy-26063/runs/{RUN}/report",
                f"/api/v1/studio/repositories/nope/runs/{RUN}/report",
                f"/api/v1/studio/repositories/tabulate/runs/{RUN}/report",
            ):
                assert (await client.get(path)).status_code == 404, path

    asyncio.run(go())


def test_proposal_never_makes_tests_or_benchmarks_writable(tmp_path):
    repo = tmp_path / "repositories/lib"
    for package in ("lib", "tests", "benchmarks", "docs"):
        (repo / package).mkdir(parents=True)
        (repo / package / "__init__.py").write_text("")
    (repo / "tests/test_x.py").write_text("def test_x():\n    pass\n")
    (repo / "benchmarks/bench_x.py").write_text("")
    (repo / "pyproject.toml").write_text('[project]\nname = "lib"\n')
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):  # fmt: skip
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env)
    config = local.analyze(tmp_path, local.local_id("lib"))["proposal"]["config"]
    assert 'writable = ["lib"]' in config
    assert 'protected = ["benchmarks", "docs", "tests"]' in config
