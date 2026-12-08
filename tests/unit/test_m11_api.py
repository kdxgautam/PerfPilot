"""M11 read-only bundle and HTTP boundary tests."""

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from perfpilot.api.app import Bundle, create_app
from perfpilot.api.evidence import approved_file, export_bundle


def bundle(tmp_path: Path) -> Path:
    root = tmp_path / "bundle"
    (root / "runs").mkdir(parents=True)
    run = "a" * 32
    files = {
        "overview.json": {"schema_version": 1, "summary": {"attempted": 3}},
        "runs/" + run + ".json": {
            "schema_version": 1,
            "run_id": run,
            "task": "sympy__sympy-24884",
            "historical": True,
            "termination_reason": "duplicate_candidate",
            "environment_label": "dependency_corrected_numpy_1.26.4",
            "outcome": {"verified": False, "measurement_stage": "initial"},
            "events": [{"event": "candidate_denied", "reason": "Duplicate candidate patch"}],
            "profile": {
                "status": "complete",
                "total_profile_seconds": 1,
                "truncated": False,
                "functions": [],
                "edges": [],
            },
            "retrieval": {"traces": []},
            "sources": {},
            "candidates": [
                {
                    "id": 1,
                    "patch": "diff --git a/x b/x\n",
                    "initial": None,
                    "final": None,
                    "verdict": "inconclusive",
                }
            ],
        },
    }
    hashes = {}
    for name, content in files.items():
        path = root / name
        path.write_text(json.dumps(content))
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "recorded_evaluation_evidence",
                "runs": [{"id": run, "task": "sympy__sympy-24884"}],
                "files": hashes,
            }
        )
    )
    return root


def test_api_projects_initial_result_and_bounds(tmp_path: Path) -> None:
    root = bundle(tmp_path)
    client = TestClient(create_app(root))
    run = "a" * 32
    assert client.get("/api/v1/health").json()["mode"] == "historical_evidence"
    detail = client.get(f"/api/v1/investigations/{run}").json()
    assert detail["historical"] and detail["termination_reason"] == "duplicate_candidate"
    assert detail["environment_label"] == "dependency_corrected_numpy_1.26.4"
    assert detail["outcome"] == {"verified": False, "measurement_stage": "initial"}
    assert "candidates" not in detail
    assert client.get(f"/api/v1/investigations/{run}/timeline?limit=1").json()["total"] == 1
    assert client.get(f"/api/v1/investigations/{run}/timeline?limit=101").status_code == 422
    assert client.get(f"/api/v1/investigations/{run}/candidates/1").json()["final"] is None
    assert client.get(f"/api/v1/investigations/{run}/candidates/2").status_code == 404
    assert client.get("/api/v1/investigations/unknown").status_code == 404


def test_bundle_rejects_tamper_and_symlink(tmp_path: Path) -> None:
    root = bundle(tmp_path)
    client = TestClient(create_app(root))
    (root / "overview.json").write_text('{"changed":true}')
    assert client.get("/api/v1/overview").status_code == 503
    target = tmp_path / "elsewhere.json"
    target.write_text("{}")
    (root / "overview.json").unlink()
    (root / "overview.json").symlink_to(target)
    assert client.get("/api/v1/overview").status_code == 503
    with pytest.raises(ValueError, match="Symlink"):
        approved_file(root / "overview.json", root)
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["files"]["../elsewhere.json"] = hashlib.sha256(b"{}").hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Unapproved"):
        Bundle(root)._safe("../elsewhere.json")


def test_missing_and_oversized_bundle_entries(tmp_path: Path) -> None:
    root = bundle(tmp_path)
    client = TestClient(create_app(root))
    (root / "overview.json").unlink()
    assert client.get("/api/v1/overview").status_code == 503
    oversized = b" " * (4 * 1024 * 1024 + 1)
    (root / "overview.json").write_bytes(oversized)
    assert client.get("/api/v1/overview").status_code == 503


@pytest.mark.skipif(
    not Path("artifacts/m8-m9/evaluation.json").exists(),
    reason="Local historical evidence unavailable",
)
def test_export_retains_real_verdicts_without_credentials(tmp_path: Path) -> None:
    manifest = export_bundle(Path("artifacts"), tmp_path / "demo")
    repeated = export_bundle(Path("artifacts"), tmp_path / "demo-again")
    assert manifest["files"] == repeated["files"]
    assert len(manifest["runs"]) == 3
    root = tmp_path / "demo"
    runs = {
        item["task"]: json.loads((root / "runs" / (item["id"] + ".json")).read_text())
        for item in manifest["runs"]
    }
    assert sum(run["outcome"]["verified"] for run in runs.values()) == 2
    last = runs["sympy__sympy-24884"]
    assert last["environment_label"] == "dependency_corrected_numpy_1.26.4"
    assert last["candidates"][0]["initial"]["verdict"] == "inconclusive"
    assert last["candidates"][0]["final"] is None
    assert last["candidates"][1]["verdict"] == "invalid_patch"
    assert len(last["retrieval"]["traces"]) == 1
    assert "user's request" in last["findings"]["termination_reason"]
    assert last["termination_reason"] == "duplicate_candidate"
    assert all(
        run["candidates"][-1]["final"] is not None
        for run in runs.values()
        if run["outcome"]["verified"]
    )
    safety = json.loads((root / "safety.json").read_text())
    assert len(safety["simulated"]) == 10
    assert all(row["evidence_ref"].startswith("safety.json#") for row in safety["simulated"])
    usage = json.loads((root / "usage.json").read_text())
    # This re-export reads the live, append-only local ledgers, so unresolved reservations can
    # only grow after the submission snapshot (25 SIE, 3 LLM; M16 added one of each). The exact
    # committed snapshot, including these counts and every file digest, is checked by
    # test_m12_release.py against demo/evidence.
    assert usage["sie"]["unresolved"] >= 25
    assert usage["llm"]["unresolved"] >= 3
    assert usage["sie"]["exposure_usd"] > usage["sie"]["settled_usd"]
    for path in root.rglob("*.json"):
        text = path.read_text()
        assert "/home/hexa" not in text
        assert "OPENAI_API_KEY" not in text
        assert "continuation_signature" not in text
