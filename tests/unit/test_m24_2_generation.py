"""M24.2 workload generation tests (100% offline with fake providers, zero paid calls)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import httpx
import pytest

from perfpilot.agents.provider import open_ledger, reserve_request
from perfpilot.api.app import create_app as create_public_app
from perfpilot.cli.settings import resolve_paths
from perfpilot.schemas.workload_discovery import GeneratedWorkloadOutput
from perfpilot.studio import local, workload_discovery, workload_generate
from perfpilot.studio.app import create_app
from perfpilot.studio.security import SessionGate
from perfpilot.studio.supervisor import RunSupervisor

ROOT = Path(__file__).resolve().parents[2]


def _git(repo: Path, *args: str) -> None:
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def _make_json_repo(tmp_path: Path, name: str = "expr") -> tuple[Path, str, str]:
    repo = tmp_path / "repositories" / name
    (repo / name).mkdir(parents=True)
    (repo / f"{name}/__init__.py").write_text(
        '__all__ = ["evaluate"]\ndef evaluate(query):\n    return str(query)\n'
    )
    (repo / "tests/compliance").mkdir(parents=True)
    (repo / "tests/compliance/benchmarks.json").write_text(
        json.dumps([{"given": {"a": 1}, "cases": [{"expression": "a", "bench": "full"}]}])
    )
    (repo / "tests/test_expr.py").write_text(f"from {name} import evaluate\n")
    (repo / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n')
    rev = _init_repo(repo)
    return repo, local.local_id(name), rev


def _make_script_repo(tmp_path: Path, *, constrained: bool = False) -> tuple[Path, str, str]:
    name = "codec_c" if constrained else "codec"
    repo = tmp_path / "repositories" / name
    (repo / name).mkdir(parents=True)
    (repo / f"{name}/__init__.py").write_text(
        '__all__ = ["encode"]\ndef encode(x):\n    return x\n'
    )
    (repo / "benchmarks").mkdir()
    extra = "import argparse\n" if constrained else ""
    (repo / "benchmarks/bench_encode.py").write_text(
        f"{extra}from {name} import encode\n"
        "def bench_encode():\n    return encode('abc')\n"
    )
    (repo / "tests").mkdir()
    (repo / "tests/test_codec.py").write_text(f"from {name} import encode\n")
    rev = _init_repo(repo)
    return repo, local.local_id(name), rev


def test_deterministic_json_case_suite_adapter(tmp_path):
    repo, rid, rev = _make_json_repo(tmp_path)
    cfg = local.config_dir(tmp_path, rid)
    discovery = workload_discovery.discover_workload(
        repo, repo_id=rid, revision=rev, config_dir=cfg
    )
    draft = workload_generate.try_deterministic_adapter(
        repo, discovery, repo_id=rid, revision=rev, config_dir=cfg
    )
    assert draft is not None
    assert draft.mode == "deterministic_adapter" and draft.adapter_id == "json_case_suite"
    assert draft.cost_usd == 0.0 and draft.trusted is False
    assert "def setup():" in draft.output.workload_source
    assert "def workload():" in draft.output.workload_source
    assert "tests/compliance/benchmarks.json" in draft.output.workload_source
    assert (cfg / "workload.draft.json").is_file()
    assert not (cfg / "workload.py").exists()  # never auto-overwrites workload.py


def test_deterministic_benchmark_script_adapter_and_constrained_fallback(tmp_path):
    repo, rid, rev = _make_script_repo(tmp_path, constrained=False)
    cfg = local.config_dir(tmp_path, rid)
    discovery = workload_discovery.discover_workload(
        repo, repo_id=rid, revision=rev, config_dir=cfg
    )
    draft = workload_generate.try_deterministic_adapter(
        repo, discovery, repo_id=rid, revision=rev, config_dir=cfg
    )
    assert draft is not None and draft.adapter_id == "benchmark_script"
    assert "from benchmarks.bench_encode import bench_encode" in draft.output.workload_source

    c_repo, c_rid, c_rev = _make_script_repo(tmp_path, constrained=True)
    c_cfg = local.config_dir(tmp_path, c_rid)
    c_disc = workload_discovery.discover_workload(
        c_repo, repo_id=c_rid, revision=c_rev, config_dir=c_cfg
    )
    assert (
        workload_generate.try_deterministic_adapter(
            c_repo, c_disc, repo_id=c_rid, revision=c_rev, config_dir=c_cfg
        )
        is None
    )


def test_ai_plan_single_use_ledger_and_context_edit_refusal(tmp_path):
    repo, rid, _rev = _make_script_repo(tmp_path, constrained=True)
    artifacts = tmp_path / "artifacts" / "cli"
    artifacts.mkdir(parents=True)
    ledger_path = artifacts.parent / "llm-ledger.sqlite"

    plan = workload_generate.plan_ai_generation(
        tmp_path, artifacts, rid, provider="openai", max_usd=0.15
    )
    assert plan.max_requests == 1 and plan.max_usd == 0.15
    assert plan.confirmation_phrase == f"generate {plan.plan_id[:8]}"

    # Wrong confirmation rejected without consuming the plan
    with pytest.raises(local.OnboardingError, match="confirmation"):
        workload_generate.execute_ai_generation(
            tmp_path,
            artifacts,
            rid,
            plan_id=plan.plan_id,
            plan_sha256=plan.plan_sha256,
            confirm="wrong",
        )

    class FakeProvider:
        def __init__(self, p):
            self.plan = p
            self.last_cost_usd = 0.0042

        async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
            assert max_requests == 1 and tool_names == []
            assert "untrusted data" in prompt
            db = open_ledger(ledger_path)
            rid_attempt = reserve_request(
                db,
                run_id="gen-run",
                reservation=0.01,
                run_limit=self.plan.max_usd,
                cumulative_limit=20.0,
                provider=self.plan.provider,
                model=self.plan.model,
            )
            db.execute("UPDATE attempts SET settled=? WHERE id=?", (0.0042, rid_attempt))
            db.commit()
            db.close()
            return GeneratedWorkloadOutput(
                workload_source=(
                    "from codec_c import encode\n\n"
                    "def setup():\n    pass\n\n"
                    "def workload():\n    return [encode(i) for i in range(100)]\n"
                ),
                selected_apis=["codec_c.encode"],
                input_provenance="deterministic integer range",
                expected_behavior="returns list of 100 integers",
                rationale="generated offline fake draft",
                coverage_gaps=["synthetic input only"],
            )

    draft = workload_generate.execute_ai_generation(
        tmp_path,
        artifacts,
        rid,
        plan_id=plan.plan_id,
        plan_sha256=plan.plan_sha256,
        confirm=plan.confirmation_phrase,
        provider_factory=FakeProvider,
    )
    assert draft.mode == "ai_assisted" and draft.cost_usd == pytest.approx(0.0042)
    assert draft.trusted is False
    # Verify ledger row was recorded
    db = open_ledger(ledger_path)
    assert db.execute("SELECT COUNT(*), SUM(settled) FROM attempts").fetchone() == (1, 0.0042)
    db.close()

    # Replay refused (409)
    with pytest.raises(local.OnboardingError, match="already used") as exc:
        workload_generate.execute_ai_generation(
            tmp_path,
            artifacts,
            rid,
            plan_id=plan.plan_id,
            plan_sha256=plan.plan_sha256,
            confirm=plan.confirmation_phrase,
            provider_factory=FakeProvider,
        )
    assert exc.value.status == 409

    # Post-plan repository edit refused (409)
    plan2 = workload_generate.plan_ai_generation(
        tmp_path, artifacts, rid, provider="openai", max_usd=0.15
    )
    (repo / "codec_c/__init__.py").write_text(
        '__all__ = ["encode"]\ndef encode(x):\n    return x + 1\n'
    )
    with pytest.raises(local.OnboardingError, match="changed after plan") as exc2:
        workload_generate.execute_ai_generation(
            tmp_path,
            artifacts,
            rid,
            plan_id=plan2.plan_id,
            plan_sha256=plan2.plan_sha256,
            confirm=plan2.confirmation_phrase,
            provider_factory=FakeProvider,
        )
    assert exc2.value.status == 409


def test_apply_draft_never_overwrites_without_confirmation(tmp_path):
    repo, rid, rev = _make_json_repo(tmp_path)
    cfg = local.config_dir(tmp_path, rid)
    cfg.mkdir(parents=True, exist_ok=True)
    existing = "def setup():\n    pass\n\ndef workload():\n    return 42\n"
    (cfg / "workload.py").write_text(existing)
    discovery = workload_discovery.discover_workload(
        repo, repo_id=rid, revision=rev, config_dir=cfg
    )
    draft = workload_generate.try_deterministic_adapter(
        repo, discovery, repo_id=rid, revision=rev, config_dir=cfg
    )
    assert draft is not None and draft.overwrites_existing_workload is True

    with pytest.raises(local.OnboardingError, match="confirm overwrite") as exc:
        workload_generate.apply_draft(
            tmp_path, rid, draft_sha256=draft.draft_sha256, confirm_overwrite=False
        )
    assert exc.value.status == 409
    assert (cfg / "workload.py").read_text() == existing

    res = workload_generate.apply_draft(
        tmp_path, rid, draft_sha256=draft.draft_sha256, confirm_overwrite=True
    )
    assert res["applied"] is True
    assert (cfg / "workload.py").read_text() == draft.output.workload_source


def test_studio_workload_generate_routes_and_public_api_404(tmp_path):
    _repo, rid, _rev = _make_json_repo(tmp_path)
    _c_repo, c_rid, _c_rev = _make_script_repo(tmp_path, constrained=True)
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
            headers = {"Origin": "http://testserver", "x-perfpilot-csrf": csrf}

            # Deterministic adapter returns draft directly (no approval needed)
            r1 = await client.post(
                f"/api/v1/studio/local/{rid}/workload/generate",
                json={"provider": "openai"},
                headers=headers,
            )
            assert r1.status_code == 200
            assert r1.json()["needs_approval"] is False
            assert r1.json()["draft"]["adapter_id"] == "json_case_suite"

            # Constrained repo returns pending AI generation plan requiring approval
            r2 = await client.post(
                f"/api/v1/studio/local/{c_rid}/workload/generate",
                json={"provider": "openai", "max_usd": 0.15},
                headers=headers,
            )
            assert r2.status_code == 200
            assert r2.json()["needs_approval"] is True
            assert r2.json()["plan"]["max_requests"] == 1

        # Public API must never expose Studio workload generation routes
        pub = create_public_app(ROOT / "demo/evidence-m19")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=pub), base_url="http://test"
        ) as pclient:
            assert (
                await pclient.post(f"/api/v1/studio/local/{rid}/workload/generate", json={})
            ).status_code == 404
            assert (
                await pclient.post(
                    f"/api/v1/studio/local/{rid}/workload/generate/approve", json={}
                )
            ).status_code == 404

    asyncio.run(go())


def test_ai_context_injects_ast_signatures_and_prioritizes_focus_hint(tmp_path):
    repo = tmp_path / "repositories" / "pkg"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg/__init__.py").write_text(
        '__all__ = ["alpha_fn", "beta_fn"]\n'
        "from pkg.alpha import alpha_fn\n"
        "from pkg.beta import beta_fn\n"
    )
    (repo / "pkg/alpha.py").write_text(
        "def alpha_fn(x: int, scale: int = 2):\n    return x * scale\n"
    )
    (repo / "pkg/beta.py").write_text(
        "def beta_fn(text: str, *, strict: bool = False):\n"
        "    return text.upper() if strict else text.lower()\n"
    )
    (repo / "tests").mkdir()
    (repo / "tests/test_pkg.py").write_text("from pkg import alpha_fn, beta_fn\n")
    _init_repo(repo)
    rid = local.local_id("pkg")

    artifacts = tmp_path / "artifacts" / "cli"
    artifacts.mkdir(parents=True)
    plan = workload_generate.plan_ai_generation(
        tmp_path,
        artifacts,
        rid,
        provider="openai",
        max_usd=0.15,
        focus_hint="benchmark   beta_fn on long text",
    )
    assert plan.focus_hint == "benchmark beta_fn on long text"
    assert "pkg/beta.py" in plan.source_scope

    captured: dict[str, str] = {}

    class FakeProvider:
        def __init__(self, p):
            self.last_cost_usd = 0.001

        async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
            captured["prompt"] = prompt
            return GeneratedWorkloadOutput(
                workload_source=(
                    "REPETITIONS = 10\n"
                    "DATA = ''\n"
                    "def setup():\n"
                    "    global DATA\n"
                    "    DATA = 'hello'\n"
                    "def workload():\n"
                    "    from pkg.beta import beta_fn\n"
                    "    return [beta_fn(DATA, strict=False) for _ in range(REPETITIONS)]\n"
                ),
                selected_apis=["pkg.beta.beta_fn"],
                input_provenance="synthetic",
                expected_behavior="returns lowercased text",
                rationale="targets beta_fn per focus hint",
                coverage_gaps=[],
            )

    draft = workload_generate.execute_ai_generation(
        tmp_path,
        artifacts,
        rid,
        plan_id=plan.plan_id,
        plan_sha256=plan.plan_sha256,
        confirm=plan.confirmation_phrase,
        provider_factory=FakeProvider,
    )
    assert draft.mode == "ai_assisted"
    prompt = captured["prompt"]
    assert "VERIFIED PUBLIC SIGNATURES (AST)" in prompt
    assert "def beta_fn(text: str, *, strict: bool = False)" in prompt
    assert "never invent keyword arguments" in prompt
    assert "Operator focus hint" in prompt


def test_ai_context_skips_lockfiles_and_includes_package_init(tmp_path):
    repo = tmp_path / "repositories" / "mylib"
    (repo / "src" / "mylib").mkdir(parents=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "mylib"\n')
    (repo / "uv.lock").write_text("# lockfile\n" * 200)
    (repo / "tox.ini").write_text("[tox]\nenvlist = py312\n")
    (repo / "src" / "mylib" / "__init__.py").write_text(
        '__all__ = ["public_entry"]\n'
        "def public_entry(data: str) -> str:\n    return data.strip()\n"
    )
    (repo / "src" / "mylib" / "sub.py").write_text(
        "def helper(x: int) -> int:\n    return x + 1\n"
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_mylib.py").write_text("from mylib import public_entry\n")
    _init_repo(repo)
    rid = local.local_id("mylib")

    artifacts = tmp_path / "artifacts" / "cli"
    artifacts.mkdir(parents=True)
    plan = workload_generate.plan_ai_generation(
        tmp_path, artifacts, rid, provider="openai", max_usd=0.15
    )
    assert "uv.lock" not in plan.source_scope
    assert "tox.ini" not in plan.source_scope
    assert "src/mylib/__init__.py" in plan.source_scope


def test_ai_workload_repair_binds_problems_closes_provider_and_enforces_cap(tmp_path):
    from perfpilot.schemas.workload_discovery import StaticCheckResult, WorkloadValidationRecord

    repo, rid, rev = _make_script_repo(tmp_path, constrained=True)
    cfg = local.config_dir(tmp_path, rid)
    prop = local.analyze(tmp_path, rid)["proposal"]
    local.save(
        tmp_path,
        rid,
        {
            "dockerfile": prop["dockerfile"],
            "workload": "def setup():\n    bad_call(when=1)\n\ndef workload():\n    return 1\n",
            "config": prop["config"],
        },
    )
    artifacts = tmp_path / "artifacts" / "cli"
    artifacts.mkdir(parents=True)

    plan = workload_generate.plan_ai_generation(
        tmp_path,
        artifacts,
        rid,
        provider="openai",
        max_usd=0.15,
        repair_problems=["container error: TypeError: bad kwarg"],
    )
    assert plan.repair_problems == ["container error: TypeError: bad kwarg"]

    captured: dict[str, object] = {"closed": False}

    class FakeProvider:
        def __init__(self, p):
            self.last_cost_usd = 0.002

        async def respond(self, prompt, schema, tool, tool_names, max_tools, max_requests):
            captured["prompt"] = prompt
            return GeneratedWorkloadOutput(
                workload_source=(
                    "REPETITIONS = 10\ndef setup():\n    pass\n\n"
                    "def workload():\n    return [1 for _ in range(REPETITIONS)]\n"
                ),
                selected_apis=["codec_c.encode"],
                input_provenance="synthetic",
                expected_behavior="returns list",
                rationale="fixed kwarg error",
                coverage_gaps=[],
            )

        async def close(self):
            captured["closed"] = True

    workload_generate.execute_ai_generation(
        tmp_path,
        artifacts,
        rid,
        plan_id=plan.plan_id,
        plan_sha256=plan.plan_sha256,
        confirm=plan.confirmation_phrase,
        provider_factory=FakeProvider,
    )
    assert captured["closed"] is True
    prompt = str(captured["prompt"])
    assert "VALIDATION ERRORS TO FIX" in prompt
    assert "bad_call(when=1)" in prompt
    assert "Repair mode:" in prompt

    # Exhausted repair budget is refused with HTTP 409
    exhausted = WorkloadValidationRecord(
        repository_id=rid,
        revision=rev,
        image_id="sha256:" + "a" * 64,
        workload_sha256="1" * 64,
        config_sha256="2" * 64,
        validated_at="2026-12-25T00:00:00+00:00",
        valid=False,
        static=StaticCheckResult(
            valid=True,
            workload_sha256="1" * 64,
            size_bytes=10,
            setup_callable="setup",
            workload_callable="workload",
            imports=[],
            problems=[],
            warnings=[],
        ),
        repair_attempts=2,
        max_repair_attempts=2,
        problems=["still broken"],
    )
    (cfg / "workload.validation.json").write_text(exhausted.model_dump_json())
    with pytest.raises(local.OnboardingError, match="Repair budget exhausted"):
        workload_generate.plan_ai_generation(
            tmp_path,
            artifacts,
            rid,
            provider="openai",
            max_usd=0.15,
            repair_problems=["still broken"],
        )
