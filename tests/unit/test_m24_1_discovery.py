"""M24.1 deterministic repository workload discovery tests (100% offline, no execution)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from perfpilot.schemas.workload_discovery import WorkloadDiscoveryReport
from perfpilot.studio import local
from perfpilot.studio.workload_discovery import discover_workload

ROOT = Path(__file__).resolve().parents[2]


def _git(repo: Path, *args: str) -> None:
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")


def test_json_benchmark_case_suite_is_preferred(tmp_path):
    repo = tmp_path / "repositories" / "expr"
    (repo / "expr").mkdir(parents=True)
    (repo / "expr/__init__.py").write_text(
        '__all__ = ["evaluate"]\ndef evaluate(q, data):\n    return data.get(q)\n'
    )
    (repo / "tests/compliance").mkdir(parents=True)
    (repo / "tests/compliance/benchmarks.json").write_text(
        json.dumps([{"given": {"a": 1}, "cases": [{"expression": "a", "bench": "full"}]}])
    )
    (repo / "tests/test_expr.py").write_text("from expr import evaluate\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "expr"\n')
    _init_repo(repo)

    report = discover_workload(repo, repo_id="local-expr-000001")
    assert report.status == "discoverable_adapter"
    assert report.preferred_source == "upstream_benchmark_fixture"
    assert report.confidence == "high"
    assert any(a.adapter_id == "json_case_suite" for a in report.adapter_candidates)
    src = next(s for s in report.input_sources if s.path == "tests/compliance/benchmarks.json")
    assert src.format == "json_benchmark_cases" and src.item_count == 1
    assert any(e.symbol == "evaluate" and e.relevance == "high" for e in report.entrypoints)


def test_benchmark_script_links_entrypoints_and_detects_constraints(tmp_path):
    repo = tmp_path / "repositories" / "codec"
    (repo / "codec").mkdir(parents=True)
    (repo / "codec/__init__.py").write_text(
        "class Encoder:\n    def encode(self, data):\n        return data\n"
    )
    (repo / "benchmarks").mkdir()
    (repo / "benchmarks/bench_encode.py").write_text(
        "import argparse\n"
        "import requests\n"
        "from codec import Encoder\n"
        "DATA = 'sample.json'\n"
        "def bench_encode():\n"
        "    return Encoder().encode('abc')\n"
    )
    _init_repo(repo)

    report = discover_workload(repo)
    assert report.status == "discoverable_adapter"
    assert report.preferred_source == "upstream_benchmark_script"
    assert report.confidence == "medium"
    script = next(a for a in report.adapter_candidates if a.adapter_id == "benchmark_script")
    assert script.entrypoint == "bench_encode"
    assert any("argparse" in c for c in script.constraints)
    assert any("requests" in c for c in script.constraints)
    assert any("constraints" in u for u in report.unknowns)
    assert any(e.symbol == "Encoder" and e.relevance == "high" for e in report.entrypoints)


def test_pytest_benchmark_detection(tmp_path):
    repo = tmp_path / "repositories" / "fastmath"
    (repo / "fastmath").mkdir(parents=True)
    (repo / "fastmath/__init__.py").write_text("def compute(n):\n    return n * n\n")
    (repo / "tests").mkdir()
    (repo / "tests/test_perf.py").write_text(
        "from fastmath import compute\n"
        "def test_compute_speed(benchmark):\n"
        "    benchmark(compute, 10)\n"
    )
    _init_repo(repo)

    report = discover_workload(repo)
    assert report.status == "discoverable_adapter"
    assert report.preferred_source == "upstream_benchmark_script"
    assert any(a.adapter_id == "pytest_benchmark" for a in report.adapter_candidates)
    assert any(s.format == "pytest_benchmark" and s.item_count == 1 for s in report.input_sources)


def test_public_api_fallback_marks_generation_needed(tmp_path):
    repo = tmp_path / "repositories" / "strkit"
    (repo / "strkit").mkdir(parents=True)
    (repo / "strkit/__init__.py").write_text(
        '__all__ = ["slugify"]\ndef slugify(text):\n    return text.lower().replace(" ", "-")\n'
    )
    (repo / "tests").mkdir()
    (repo / "tests/test_strkit.py").write_text("from strkit import slugify\n")
    _init_repo(repo)

    report = discover_workload(repo)
    assert report.status == "discoverable_needs_generation"
    assert report.preferred_source == "public_api_and_tests"
    assert report.confidence == "medium"
    assert report.adapter_candidates == []
    assert any("No upstream benchmark suite" in u for u in report.unknowns)
    assert any(e.symbol == "slugify" and e.relevance == "high" for e in report.entrypoints)


def test_undiscoverable_repository_is_explicit(tmp_path):
    repo = tmp_path / "repositories" / "docs_only"
    repo.mkdir(parents=True)
    (repo / "README.md").write_text("# Docs only\n")
    _init_repo(repo)

    report = discover_workload(repo)
    assert report.status == "undiscoverable"
    assert report.preferred_source == "none"
    assert report.confidence == "low"
    assert report.entrypoints == []
    assert any("undiscoverable" in u or "discoverable" in u for u in report.unknowns)


def test_safety_excludes_symlinks_secrets_and_never_executes_code(tmp_path):
    repo = tmp_path / "repositories" / "unsafe"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "bench_secret.json").write_text('[{"input": "x", "expected": "y"}]')
    marker = tmp_path / "executed_marker"

    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg/__init__.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('boom')\n"
        "def run(x):\n    return x\n"
    )
    (repo / "benchmarks").mkdir()
    (repo / "benchmarks/link.json").symlink_to(outside / "bench_secret.json")
    (repo / ".env").write_text("API_KEY=do_not_read\n")
    (repo / "credentials.json").write_text('[{"input": "a", "expected": "b"}]')
    _init_repo(repo)
    # Also add an untracked secret file after commit
    (repo / "untracked_secret.json").write_text('{"secret": true}')

    report = discover_workload(repo)
    assert not marker.exists()
    assert all("credential" not in s.path.lower() for s in report.input_sources)
    assert all(".env" not in s.path for s in report.input_sources)
    assert all("link.json" not in s.path for s in report.input_sources)
    assert any("symlink" in c for c in report.constraints)
    assert any("secret-named" in c for c in report.constraints)

    # Unsafe git config is refused before running git
    with (repo / ".git/config").open("a") as stream:
        stream.write("[core]\n\tfsmonitor = /bin/true\n")
    with pytest.raises(local.OnboardingError):
        discover_workload(repo)


def test_local_analyze_includes_validated_workload_discovery(tmp_path):
    repo = tmp_path / "repositories" / "sample"
    (repo / "sample").mkdir(parents=True)
    (repo / "sample/__init__.py").write_text("def work(xs):\n    return sorted(xs)\n")
    (repo / "tests").mkdir()
    (repo / "tests/test_sample.py").write_text("from sample import work\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "sample"\n')
    _init_repo(repo)

    rid = local.local_id("sample")
    analysis = local.analyze(tmp_path, rid)
    for key in (
        "schema_version",
        "id",
        "git",
        "inspection",
        "proposal",
        "previews",
        "ai_assistance",
    ):
        assert key in analysis
    report = WorkloadDiscoveryReport.model_validate(analysis["workload_discovery"])
    assert report.repository_id == rid
    assert report.status == "discoverable_needs_generation"


@pytest.mark.skipif(
    not (ROOT / "repositories/jmespath.py").is_dir(),
    reason="local jmespath.py clone absent",
)
def test_real_jmespath_discovery():
    report = discover_workload(
        ROOT / "repositories/jmespath.py",
        repo_id=local.local_id("jmespath.py"),
    )
    assert report.status == "discoverable_adapter"
    assert report.preferred_source == "upstream_benchmark_fixture"
    assert report.confidence == "high"
    adapter_ids = {a.adapter_id for a in report.adapter_candidates}
    assert "json_case_suite" in adapter_ids
    assert "benchmark_script" in adapter_ids
    paths = {s.path for s in report.input_sources}
    assert "tests/compliance/benchmarks.json" in paths
    assert "perf/perftest.py" in paths


@pytest.mark.skipif(
    not (ROOT / "repositories/textdistance").is_dir(),
    reason="local textdistance clone absent",
)
def test_real_textdistance_discovery():
    report = discover_workload(
        ROOT / "repositories/textdistance",
        repo_id=local.local_id("textdistance"),
    )
    assert report.status == "discoverable_adapter"
    assert report.preferred_source == "upstream_benchmark_script"
    assert any(a.adapter_id == "benchmark_script" for a in report.adapter_candidates)
    assert any(s.path == "textdistance/benchmark.py" for s in report.input_sources)
    assert not any("secret-named" in c for c in report.constraints)
    assert len(report.entrypoints) > 0
