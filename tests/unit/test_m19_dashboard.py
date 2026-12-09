"""M19 versioned dashboard bundle (demo/evidence-m19): the original bundle is unchanged, the
three-case evaluation is unchanged, and the Superlinked-powered run is a separate, sanitized
demonstration with its audit and limitations."""

import hashlib
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient
from test_m12_release import DEMONSTRATION, HISTORICAL_HASHES

from perfpilot.api.app import create_app

REPO = Path(__file__).resolve().parents[2]
ORIGINAL = REPO / "demo" / "evidence"
BUNDLE = REPO / "demo" / "evidence-m19"
M19 = "a37e969c8b0b45e09cc0274977a7bc9f"


def test_versioned_bundle_keeps_every_original_file_byte_identical() -> None:
    original = json.loads((ORIGINAL / "manifest.json").read_text())
    new = json.loads((BUNDLE / "manifest.json").read_text())
    assert new["runs"] == original["runs"] and len(new["runs"]) == 3
    for name, digest in original["files"].items():
        if name == "demonstrations.json":
            continue
        assert new["files"][name] == digest, name
        assert (BUNDLE / name).read_bytes() == (ORIGINAL / name).read_bytes(), name
    assert {k: new["files"][k] for k in HISTORICAL_HASHES} == HISTORICAL_HASHES
    assert set(new["files"]) - set(original["files"]) == {f"runs/{M19}.json"}
    for name, digest in new["files"].items():
        assert hashlib.sha256((BUNDLE / name).read_bytes()).hexdigest() == digest
    assert (BUNDLE / "SYMPY-LICENSE.txt").read_bytes() == (
        ORIGINAL / "SYMPY-LICENSE.txt"
    ).read_bytes()
    first, second = json.loads((BUNDLE / "demonstrations.json").read_text())["items"]
    assert first == json.loads((ORIGINAL / "demonstrations.json").read_text())["items"][0]
    assert first["run_id"] == DEMONSTRATION and second["run_id"] == M19


def test_m19_demonstration_values_and_separation() -> None:
    client = TestClient(create_app(BUNDLE))
    overview = client.get("/api/v1/overview").json()
    assert (
        overview["summary"]["attempted"] == 3 and overview["summary"]["independently_verified"] == 2
    )
    listing = client.get("/api/v1/investigations").json()
    assert len(listing["items"]) == 3 and [d["id"] for d in listing["demonstrations"]] == [
        DEMONSTRATION,
        M19,
    ]
    item = client.get("/api/v1/demonstrations").json()["items"][1]
    assert item["counts_toward_evaluation"] is False
    assert item["provider"] == "superlinked"
    assert item["model"] == "deepseek-ai/DeepSeek-V4.1-Flash-1017"
    assert item["investigation_policy"] == "m19" and item["reasoning"] == "high"
    assert item["verified"] is True and round(item["speedup"], 3) == 2.106
    assert round(item["baseline_median_seconds"], 3) == 6.159
    assert round(item["candidate_median_seconds"], 3) == 2.924
    assert [round(v, 3) for v in item["observed_speedup_band"]] == [2.007, 2.219]
    assert item["final_correctness_passes"] == 457
    assert item["tool_calls"] == 19 and item["model_requests"] == 12 and item["new_embeddings"] == 0
    assert round(item["accounting"]["total_increase_usd"], 5) == 0.06941
    assert item["accounting"]["charge_types"] == {
        "llm": "provider_reported",
        "sie": "provider_reported",
    }
    note = item["annotation"]
    assert note["featured"] is True
    assert any("elimination hypothesis was not implemented" in x for x in note["limitations"])
    related = {r["value"]: r["status"] for r in note["related_results"]}
    assert related == {
        "2.569x": "verified_not_semantically_equivalent",
        "1.881x": "verified",
        "~148x": "unverified",
    }
    assert [r["category"] for r in item["hypothesis_reviews"]["reviews"]] == [
        "eliminate",
        "reduce_repetition",
        "local",
    ]

    (first, second) = client.get(f"/api/v1/investigations/{M19}/candidates").json()["items"]
    assert first["verdict"] == "invalid_patch" and second["verdict"] == "accepted"
    full = client.get(f"/api/v1/investigations/{M19}/candidates/2").json()
    assert hashlib.sha256(full["patch"].encode()).hexdigest() == second["digest"]
    assert full["final"]["verdict"] == "accepted" and full["final"]["correctness"]["passed"] == 457
    traces = client.get(f"/api/v1/investigations/{M19}/retrieval").json()["traces"]
    assert [t["provenance"] for t in traces] == ["matched_workflow_search_event"] * 2
    assert traces[1]["query"].startswith(
        "Find code that calls sympy.core.symbol.uniquely_named_symbol"
    )
    events = client.get(f"/api/v1/investigations/{M19}/timeline?limit=100").json()["items"]
    kinds = [e["event"] for e in events]
    assert kinds.count("tool") == 19 and "opportunities" in kinds and "hypothesis_selected" in kinds
    assert all("artifact" not in e and "claim" not in e for e in events)


def test_m19_bundle_is_sanitized() -> None:
    forbidden = (
        re.compile(rb"/(?:home|root|tmp|var)/[^\s\"\\]+"),
        re.compile(rb"(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,})"),
        re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        re.compile(rb"(?:OPENAI_API_KEY|SUPERLINKED_API_KEY|SIE_API_KEY)\s*[:=]\s*[^\s,}\]]{8,}"),
        re.compile(rb"reasoning_content|encrypted_content"),
        re.compile(rb"x-sie-(?:key-id|worker|execution-identity)", re.I),
    )
    for path in BUNDLE.rglob("*.json"):
        data = path.read_bytes()
        assert all(pattern.search(data) is None for pattern in forbidden), path.name
