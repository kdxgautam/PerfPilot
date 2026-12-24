"""M24.4 offline evaluation matrix and acceptance invariants (zero paid calls, zero builds).

Explicitly distinguishes real local clones (jmespath.py, textdistance; skipped when absent) from
synthetic offline fixtures (sqlparse-like, tabulate-like, and heldout_ini).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from perfpilot.agents.provider import open_ledger
from perfpilot.schemas.workload_discovery import ContainerSmokeResult, GeneratedWorkloadOutput
from perfpilot.studio import local, oneclick, parent, workload_discovery, workload_generate
from perfpilot.studio import workload_validate as wv

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "sha256:" + "a" * 64


def _git(repo: Path, *args: str) -> str:
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def _init_repo(repo: Path) -> str:
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return _git(repo, "rev-parse", "HEAD")


def _good_smoke(median: float = 0.25, cv: float = 0.015) -> ContainerSmokeResult:
    return ContainerSmokeResult(
        executed=True,
        setup_ok=True,
        workload_ok=True,
        repeatable=True,
        output_digest="c" * 64,
        sample_seconds=[median, median, median],
        median_seconds=median,
        cv=cv,
        stable=cv <= 0.05,
        profile_signal_ok=True,
        baseline_tests_ok=True,
        problems=[],
    )


def _fake_provider_returning(source: str, api: str):
    class FakeProvider:
        last_cost_usd = 0.0

        def __init__(self, _plan):
            self.calls = 0

        async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
            self.calls += 1
            assert max_requests == 1 and "untrusted data" in prompt
            return GeneratedWorkloadOutput(
                workload_source=source,
                selected_apis=[api],
                input_provenance="deterministic synthetic offline fixture",
                expected_behavior="returns serializable output",
                rationale="fake provider response for M24.4 offline evaluation",
                coverage_gaps=["synthetic offline input; requires human review"],
            )

    return FakeProvider


def _make_sqlparse_like(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repositories" / "sqlparse_syn"
    (repo / "sqlparse").mkdir(parents=True)
    (repo / "sqlparse/__init__.py").write_text(
        '__all__ = ["format"]\ndef format(sql, reindent=False):\n    return sql.strip()\n'
    )
    (repo / "benchmarks").mkdir()
    (repo / "benchmarks/bench_sql.py").write_text(
        "import argparse\nfrom sqlparse import format\ndef bench_format():\n"
        "    return format('SELECT 1')\n"
    )
    (repo / "tests").mkdir()
    (repo / "tests/test_sql.py").write_text("from sqlparse import format\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "sqlparse-syn"\n')
    _init_repo(repo)
    return repo, local.local_id("sqlparse_syn")


def _make_tabulate_like(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repositories" / "tabulate_syn"
    repo.mkdir(parents=True)
    (repo / "tabulate.py").write_text(
        '__all__ = ["tabulate"]\ndef tabulate(rows):\n    return "\\n".join(map(str, rows))\n'
    )
    (repo / "tests").mkdir()
    (repo / "tests/test_tabulate.py").write_text("from tabulate import tabulate\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "tabulate-syn"\n')
    _init_repo(repo)
    return repo, local.local_id("tabulate_syn")


def _make_heldout_ini(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repositories" / "heldout_ini"
    (repo / "minini").mkdir(parents=True)
    (repo / "minini/__init__.py").write_text(
        '__all__ = ["parse_ini"]\n'
        "def parse_ini(text):\n"
        "    return dict(line.split('=', 1) for line in text.splitlines() if '=' in line)\n"
    )
    (repo / "benchmarks").mkdir()
    (repo / "benchmarks/bench_ini.py").write_text(
        "from minini import parse_ini\n"
        "SAMPLE = '\\n'.join(f'k{i}=v{i}' for i in range(100))\n"
        "def bench_parse():\n    return parse_ini(SAMPLE)\n"
    )
    (repo / "tests").mkdir()
    (repo / "tests/test_ini.py").write_text("from minini import parse_ini\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "minini"\n')
    _init_repo(repo)
    return repo, local.local_id("heldout_ini")


def _save_and_pin(tmp_path: Path, rid: str, workload_source: str) -> dict[str, str]:
    proposal = local.analyze(tmp_path, rid)["proposal"]
    files = {
        "dockerfile": proposal["dockerfile"],
        "workload": workload_source,
        "config": proposal["config"],
    }
    local.save(tmp_path, rid, files)
    local.set_image_id(tmp_path, rid, IMAGE)
    return {k: v or "" for k, v in local.saved_files(tmp_path, rid).items()}


def _plan_req(files: dict[str, str]) -> SimpleNamespace:
    return SimpleNamespace(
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


@pytest.mark.skipif(
    not (ROOT / "repositories/jmespath.py").is_dir(),
    reason="local jmespath.py clone absent",
)
def test_real_jmespath_deterministic_adapter_matrix(tmp_path):
    repo = ROOT / "repositories/jmespath.py"
    rid = local.local_id("jmespath.py")
    rev = _git(repo, "rev-parse", "HEAD")
    disc = workload_discovery.discover_workload(repo, repo_id=rid, revision=rev)
    draft = workload_generate.try_deterministic_adapter(
        repo, disc, repo_id=rid, revision=rev, config_dir=tmp_path / "cfg"
    )
    assert draft is not None and draft.adapter_id == "json_case_suite"
    assert draft.cost_usd == 0.0 and draft.trusted is False
    static = wv.static_check(draft.output.workload_source)
    assert static.valid is True, static.problems


@pytest.mark.skipif(
    not (ROOT / "repositories/textdistance").is_dir(),
    reason="local textdistance clone absent",
)
def test_real_textdistance_falls_back_to_bounded_ai_plan():
    repo = ROOT / "repositories/textdistance"
    rid = local.local_id("textdistance")
    artifacts = ROOT / "artifacts" / "cli"
    disc = workload_discovery.discover_workload(repo, repo_id=rid)
    assert disc.status == "discoverable_adapter"
    assert any(s.path == "textdistance/benchmark.py" for s in disc.input_sources)
    # textdistance/benchmark.py has no explicit bench_* callable, so adapter refuses to guess
    draft = workload_generate.try_deterministic_adapter(
        repo, disc, repo_id=rid, revision=None or "", config_dir=None
    )
    assert draft is None
    # Verify bounded context builder without writing a plan into the operator checkout
    scope, context = workload_generate._build_ai_context(repo, disc)
    assert 0 < len(scope) <= workload_generate.MAX_CONTEXT_FILES
    assert len(context.encode("utf-8")) <= workload_generate.MAX_CONTEXT_BYTES
    assert artifacts.exists()


def test_offline_matrix_end_to_end_and_gate_invariants(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "perfpilot.studio.repositories.inspect_image", lambda ref: {"id": IMAGE}
    )
    artifacts = tmp_path / "artifacts" / "cli"
    artifacts.mkdir(parents=True)
    metrics: dict[str, object] = {
        "targets_evaluated": 0,
        "discovery_success": 0,
        "deterministic_adapter": 0,
        "static_valid": 0,
        "cost_usd": 0.0,
    }

    # 1. Synthetic sqlparse-like (CLI-constrained script -> AI plan -> fake provider -> freeze)
    sql_repo, sql_rid = _make_sqlparse_like(tmp_path)
    sql_disc = workload_discovery.discover_workload(sql_repo, repo_id=sql_rid)
    assert sql_disc.status == "discoverable_adapter"
    assert (
        workload_generate.try_deterministic_adapter(
            sql_repo, sql_disc, repo_id=sql_rid, revision=sql_disc.revision or "", config_dir=None
        )
        is None
    )
    sql_plan = workload_generate.plan_ai_generation(
        tmp_path, artifacts, sql_rid, provider="openai", max_usd=0.15
    )
    sql_src = (
        "from sqlparse import format\n"
        "REPETITIONS = 20\n"
        "def setup(): pass\n"
        "def workload(): return [format('SELECT 1') for _ in range(REPETITIONS)]\n"
    )
    sql_draft = workload_generate.execute_ai_generation(
        tmp_path,
        artifacts,
        sql_rid,
        plan_id=sql_plan.plan_id,
        plan_sha256=sql_plan.plan_sha256,
        confirm=sql_plan.confirmation_phrase,
        provider_factory=_fake_provider_returning(sql_src, "sqlparse.format"),
    )
    assert wv.static_check(sql_draft.output.workload_source).valid
    sql_files = _save_and_pin(tmp_path, sql_rid, sql_draft.output.workload_source)
    sql_val = wv.validate_workload(
        tmp_path, artifacts, sql_rid, smoke_runner=lambda t, s: _good_smoke(median=0.8)
    )
    assert sql_val.valid
    oneclick_sql = oneclick.create(tmp_path, artifacts, sql_rid, _plan_req(sql_files))
    assert "workload_validation_sha256" in oneclick_sql["files"]
    # Replay of consumed AI plan is refused (409)
    with pytest.raises(local.OnboardingError, match="already used") as replay_exc:
        workload_generate.execute_ai_generation(
            tmp_path,
            artifacts,
            sql_rid,
            plan_id=sql_plan.plan_id,
            plan_sha256=sql_plan.plan_sha256,
            confirm=sql_plan.confirmation_phrase,
            provider_factory=_fake_provider_returning(sql_src, "sqlparse.format"),
        )
    assert replay_exc.value.status == 409
    metrics["targets_evaluated"] = int(metrics["targets_evaluated"]) + 1  # type: ignore[arg-type]
    metrics["discovery_success"] = int(metrics["discovery_success"]) + 1  # type: ignore[arg-type]
    metrics["static_valid"] = int(metrics["static_valid"]) + 1  # type: ignore[arg-type]

    # 2. Synthetic tabulate-like (no benchmarks -> AI fallback -> calibration -> edit blocks run)
    tab_repo, tab_rid = _make_tabulate_like(tmp_path)
    tab_disc = workload_discovery.discover_workload(tab_repo, repo_id=tab_rid)
    assert tab_disc.status == "discoverable_needs_generation"
    tab_plan = workload_generate.plan_ai_generation(
        tmp_path, artifacts, tab_rid, provider="openai", max_usd=0.15
    )
    # Cancelled / unapproved plan makes zero provider calls and leaves zero ledger rows
    ledger_path = artifacts.parent / "llm-ledger.sqlite"
    assert not ledger_path.exists()
    tab_src = (
        "from tabulate import tabulate\n"
        "REPETITIONS = 10\n"
        "def setup(): pass\n"
        "def workload(): return [tabulate([[1, 2]]) for _ in range(REPETITIONS)]\n"
    )
    tab_draft = workload_generate.execute_ai_generation(
        tmp_path,
        artifacts,
        tab_rid,
        plan_id=tab_plan.plan_id,
        plan_sha256=tab_plan.plan_sha256,
        confirm=tab_plan.confirmation_phrase,
        provider_factory=_fake_provider_returning(tab_src, "tabulate.tabulate"),
    )
    assert wv.static_check(tab_draft.output.workload_source).valid
    tab_files = _save_and_pin(tmp_path, tab_rid, tab_draft.output.workload_source)
    tab_val = wv.validate_workload(
        tmp_path, artifacts, tab_rid, smoke_runner=lambda t, s: _good_smoke(median=0.1)
    )
    assert tab_val.valid and tab_val.calibration is not None
    assert tab_val.calibration.calibrated_repetitions == 100
    # Editing workload.py after validation blocks oneclick.create (422)
    tampered = _plan_req({**tab_files, "workload": tab_files["workload"] + "\n# modified\n"})
    with pytest.raises(parent.ParentError, match="failed or stale") as stale_exc:
        oneclick.create(tmp_path, artifacts, tab_rid, tampered)
    assert stale_exc.value.status == 422
    metrics["targets_evaluated"] = int(metrics["targets_evaluated"]) + 1  # type: ignore[arg-type]
    metrics["discovery_success"] = int(metrics["discovery_success"]) + 1  # type: ignore[arg-type]
    metrics["static_valid"] = int(metrics["static_valid"]) + 1  # type: ignore[arg-type]

    # 3. Pre-selected held-out pure-Python repo (heldout_ini: deterministic adapter -> frozen)
    ini_repo, ini_rid = _make_heldout_ini(tmp_path)
    ini_disc = workload_discovery.discover_workload(ini_repo, repo_id=ini_rid)
    ini_draft = workload_generate.try_deterministic_adapter(
        ini_repo,
        ini_disc,
        repo_id=ini_rid,
        revision=ini_disc.revision or "",
        config_dir=local.config_dir(tmp_path, ini_rid),
    )
    assert ini_draft is not None and ini_draft.adapter_id == "benchmark_script"
    assert ini_draft.cost_usd == 0.0
    assert wv.static_check(ini_draft.output.workload_source).valid
    ini_files = _save_and_pin(tmp_path, ini_rid, ini_draft.output.workload_source)
    ini_val = wv.validate_workload(
        tmp_path, artifacts, ini_rid, smoke_runner=lambda t, s: _good_smoke(median=0.2)
    )
    assert ini_val.valid and ini_val.calibration is not None
    assert ini_val.calibration.calibrated_repetitions == 50
    oneclick_ini = oneclick.create(tmp_path, artifacts, ini_rid, _plan_req(ini_files))
    assert "workload_validation_sha256" in oneclick_ini["files"]
    metrics["targets_evaluated"] = int(metrics["targets_evaluated"]) + 1  # type: ignore[arg-type]
    metrics["discovery_success"] = int(metrics["discovery_success"]) + 1  # type: ignore[arg-type]
    metrics["deterministic_adapter"] = int(metrics["deterministic_adapter"]) + 1  # type: ignore[arg-type]
    metrics["static_valid"] = int(metrics["static_valid"]) + 1  # type: ignore[arg-type]

    assert metrics["targets_evaluated"] == 3
    assert metrics["discovery_success"] == 3
    assert metrics["deterministic_adapter"] == 1
    assert metrics["static_valid"] == 3
    assert metrics["cost_usd"] == 0.0
    # Confirm zero real ledger rows written by unapproved/fake offline evaluation
    if ledger_path.exists():
        db = open_ledger(ledger_path)
        assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0
        db.close()
