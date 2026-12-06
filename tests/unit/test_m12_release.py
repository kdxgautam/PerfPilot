"""Release bundle must work without the ignored operator artifacts."""

import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from perfpilot.api.app import create_app

ROOT = Path(__file__).resolve().parents[2] / "demo/evidence"
DEMONSTRATION = "b32997d55a204b659164b1d736b61f41"
HISTORICAL_HASHES = {
    "overview.json": "03b6de5923a507ee102751ee742ca8be4277bc885d0956d9d09433071b512122",
    "retrieval-evaluation.json": "23542849513ff7b5016117b3d11edc74c73496bdbb5bf4c0d9664816cf8edb61",
    "safety.json": "8a5c24f8143e1ff27e2fc52d8069ca33d2c4eeab93c9c5408c77bb8070d093f3",
    "usage.json": "a6fa1b5d535ad47db4f9eba67f6673cb4ea1a0b3826cd891c36e572a5683fe4d",
    "runs/54de8f1810c8407a857af5d24ebda584.json": (
        "3abb898d0d2a7d4d1832ac8fcc7fce702f98dbce183207aa581f3483427423b2"
    ),
    "runs/390e00e607794e4daa0d4c572b6486c1.json": (
        "d560479eecc0d8d6ab8d5d930f3dd55e897902b0bf2d1d65b55de7e5ddc67792"
    ),
    "runs/3811b7d923584dc2954fab09e17a390f.json": (
        "83a56b0dbb45236f86d2d9b62efe2d425ffb762d4f6860958bf489769c84b83f"
    ),
}


def test_portable_release_bundle_and_verdicts() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert len(manifest["runs"]) == 3
    # The three-case evaluation entries keep their original hashes after M14.1 added the
    # separate live demonstration.
    assert {k: manifest["files"][k] for k in HISTORICAL_HASHES} == HISTORICAL_HASHES
    assert set(manifest["files"]) - set(HISTORICAL_HASHES) == {
        "demonstrations.json",
        f"runs/{DEMONSTRATION}.json",
    }
    for name, expected in manifest["files"].items():
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == expected

    client = TestClient(create_app(ROOT))
    assert client.get("/api/v1/health").json()["mode"] == "historical_evidence"
    overview = client.get("/api/v1/overview").json()
    assert overview["summary"]["attempted"] == 3
    assert overview["summary"]["independently_verified"] == 2
    assert client.get("/api/v1/retrieval/evaluation").json()["query_count"] == 12
    safety = client.get("/api/v1/safety").json()
    assert len(safety["simulated"]) == 10
    assert sum(len(group["events"]) for group in safety["real_denials"]) == 1
    usage = client.get("/api/v1/usage").json()
    assert usage["sie"]["unresolved"] == 25
    assert usage["llm"]["unresolved"] == 3

    for run in manifest["runs"]:
        identifier = run["id"]
        detail = client.get(f"/api/v1/investigations/{identifier}").json()
        raw = json.loads((ROOT / "runs" / f"{identifier}.json").read_text())
        assert all(
            source["path"].startswith("sympy/") and ".." not in Path(source["path"]).parts
            for source in raw["sources"].values()
        )
        candidates = client.get(f"/api/v1/investigations/{identifier}/candidates").json()
        assert detail["historical"] is True
        assert candidates["items"]
        assert client.get(f"/api/v1/investigations/{identifier}/timeline").status_code == 200
        assert client.get(f"/api/v1/investigations/{identifier}/profile").status_code == 200
        assert client.get(f"/api/v1/investigations/{identifier}/retrieval").status_code == 200
        for candidate in candidates["items"]:
            response = client.get(
                f"/api/v1/investigations/{identifier}/candidates/{candidate['id']}"
            )
            assert response.status_code == 200
            patch = response.json()["patch"]
            assert patch.startswith("diff --git ")
            assert hashlib.sha256(patch.encode()).hexdigest() == candidate["digest"]
            assert all(
                line.startswith("+++ b/sympy/")
                for line in patch.splitlines()
                if line.startswith("+++ b/")
            )
        if run["task"].endswith("24884"):
            assert detail["environment_label"] == "dependency_corrected_numpy_1.26.4"
            assert detail["outcome"]["verified"] is False
            first = client.get(f"/api/v1/investigations/{identifier}/candidates/1").json()
            assert first["initial"]["verdict"] == "inconclusive"
            assert first["final"] is None
        else:
            assert detail["outcome"]["verified"] is True
            last = client.get(
                f"/api/v1/investigations/{identifier}/candidates/{len(candidates['items'])}"
            ).json()
            assert last["final"]["verdict"] == "accepted"


def test_live_demonstration_is_separate_from_the_three_case_evaluation() -> None:
    client = TestClient(create_app(ROOT))
    listing = client.get("/api/v1/investigations").json()
    assert [row["id"] for row in listing["items"]] == [
        "54de8f1810c8407a857af5d24ebda584",
        "390e00e607794e4daa0d4c572b6486c1",
        "3811b7d923584dc2954fab09e17a390f",
    ]
    assert listing["demonstrations"] == [
        {"id": DEMONSTRATION, "task": "sympy__sympy-26063", "kind": "live_cli_demonstration"}
    ]
    overview = client.get("/api/v1/overview").json()
    assert overview["summary"]["attempted"] == 3
    assert len(overview["tasks"]) == 3

    (item,) = client.get("/api/v1/demonstrations").json()["items"]
    assert item["counts_toward_evaluation"] is False
    assert item["verified"] is True
    assert round(item["speedup"], 3) == 1.924
    assert item["final_correctness_passes"] == 457
    assert item["tool_calls"] == 24
    assert item["model_requests"] == 8
    assert item["new_embeddings"] == 0
    assert all(row["mode"] == "cache_only" for row in item["indexing"])
    assert round(item["accounting"]["total_increase_usd"], 3) == 0.147

    detail = client.get(f"/api/v1/investigations/{DEMONSTRATION}").json()
    assert detail["demonstration"]["kind"] == "live_cli_demonstration"
    assert detail["outcome"]["verified"] is True
    timeline = client.get(f"/api/v1/investigations/{DEMONSTRATION}/timeline?limit=100").json()
    events = timeline["items"]
    assert timeline["total"] == 44
    assert sum(e["event"] == "tool" for e in events) == 24
    # Host paths and non-authoritative model prose never enter the bundle.
    assert all("artifact" not in e and "claim" not in e for e in events)
    (candidate,) = client.get(f"/api/v1/investigations/{DEMONSTRATION}/candidates").json()["items"]
    full = client.get(f"/api/v1/investigations/{DEMONSTRATION}/candidates/1").json()
    assert hashlib.sha256(full["patch"].encode()).hexdigest() == candidate["digest"]
    assert full["final"]["verdict"] == "accepted"
    assert full["final"]["correctness"]["passed"] == 457
    traces = client.get(f"/api/v1/investigations/{DEMONSTRATION}/retrieval").json()["traces"]
    assert [t["provenance"] for t in traces] == ["matched_workflow_search_event"] * 2


def test_demonstration_export_refuses_a_tampered_bundle(tmp_path: Path) -> None:
    from perfpilot.api.evidence import export_demonstration

    bundle = tmp_path / "bundle"
    shutil.copytree(ROOT, bundle)
    (bundle / "usage.json").write_text("{}")
    with pytest.raises(ValueError, match="does not match its hash"):
        export_demonstration(tmp_path, bundle, tmp_path / "x", tmp_path / "y", "t")


def test_static_frontend_fallback_excludes_api_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>app</html>")
    (static / "assets" / "app.js").write_text("console.log(1)")
    monkeypatch.setenv("PERFPILOT_STATIC_ROOT", str(static))
    client = TestClient(create_app(ROOT))

    assert client.get("/api/v1/health").headers["content-type"] == "application/json"
    for path in ("/api", "/api/v1/typo", "/api/v1/investigations/x/unknown"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.json() == {"detail": "Not found"}
    assert client.get("/assets/app.js").text == "console.log(1)"
    assert client.get("/investigations/abc").text == "<html>app</html>"
    assert client.get("/").text == "<html>app</html>"


def test_static_serving_rejects_missing_assets_and_sets_cache_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>app</html>")
    (static / "assets" / "app-1a2b.js").write_text("console.log(1)")
    monkeypatch.setenv("PERFPILOT_STATIC_ROOT", str(static))
    client = TestClient(create_app(ROOT), raise_server_exceptions=False)

    # A missing hashed asset must not be answered with the HTML shell.
    for path in ("/assets/missing.js", "/assets", "/assets/", "/favicon.ico", "/robots.txt"):
        assert client.get(path).status_code == 404, path
    # Malformed paths are client errors, not server errors.
    for path in ("/a%00b", "/" + "x" * 5000):
        assert client.get(path).status_code == 404, path

    asset = client.get("/assets/app-1a2b.js")
    assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
    for path in ("/", "/index.html", "/investigations/" + "a" * 32):
        response = client.get(path)
        assert response.text == "<html>app</html>", path
        assert response.headers["cache-control"] == "no-cache", path

    head = client.head("/")
    assert head.status_code == 200 and head.content == b""
    assert client.head("/api/v1/health").status_code == 200
    assert client.head("/assets/missing.js").status_code == 404


def test_security_headers_on_api_static_and_error_responses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html>app</html>")
    monkeypatch.setenv("PERFPILOT_STATIC_ROOT", str(static))
    client = TestClient(create_app(ROOT))
    for path in ("/api/v1/health", "/", "/api/v1/typo", "/api/v1/investigations/bad"):
        headers = client.get(path).headers
        csp = headers["content-security-policy"]
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp, path
        assert "unsafe-eval" not in csp
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert headers["referrer-policy"] == "no-referrer"


def test_release_context_excludes_bytecode_caches() -> None:
    rules = [
        line.strip()
        for line in (ROOT.parents[1] / "Dockerfile.release.dockerignore").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    # Later rules win, so bytecode exclusions must follow every re-include.
    last_include = max(i for i, rule in enumerate(rules) if rule.startswith("!"))
    assert rules.index("**/__pycache__") > last_include
    assert rules.index("**/*.pyc") > last_include


def test_release_excludes_credentials_and_preserves_sympy_notice() -> None:
    forbidden = (
        re.compile(rb"/(?:home|root|tmp|var)/[^\s\"\\]+"),
        re.compile(rb"(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,})"),
        re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        re.compile(rb"(?:OPENAI_API_KEY|SUPERLINKED_API_KEY)\s*[:=]\s*[^\s,}\]]{8,}"),
    )
    for path in ROOT.rglob("*.json"):
        data = path.read_bytes()
        assert all(pattern.search(data) is None for pattern in forbidden), path.name
    license_bytes = (ROOT / "SYMPY-LICENSE.txt").read_bytes()
    assert hashlib.sha256(license_bytes).hexdigest() == (
        "07a5e9819f727b4986ad2829c7a29a6320d42575f720eb24d71b7fef573a0286"
    )
