"""Release bundle must work without the ignored operator artifacts."""

import hashlib
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from perfpilot.api.app import create_app

ROOT = Path(__file__).resolve().parents[2] / "demo/evidence"


def test_portable_release_bundle_and_verdicts() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert len(manifest["runs"]) == 3
    assert len(manifest["files"]) == 7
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
