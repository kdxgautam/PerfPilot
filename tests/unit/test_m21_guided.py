"""M21 guided Studio workflow: registry, preparation files, readiness, scoped authorizations."""

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from perfpilot.cli.settings import resolve_paths
from perfpilot.studio import repositories
from perfpilot.studio.app import create_app
from perfpilot.studio.security import SessionGate
from perfpilot.studio.supervisor import Redactor, RunSupervisor, public_result

ROOT = Path(__file__).resolve().parents[2]
SYMPY_MANIFEST = ROOT / "docs/milestones/M19-evidence/stage1-a37e969c/authorization.json"
TABULATE = ROOT / "examples/custom/tabulate"
PINNED = "sha256:002ab18f2a96705e798d6ff2c1c376ac57db8add4be31cb6945e1b3a753c9dc9"


def custom_manifest(root: Path) -> tuple[str, Path]:
    """A pending tabulate manifest matching the current config (as the CLI preflight writes)."""
    from perfpilot.evaluation.authorization import CustomLiveAuthorization

    target = repositories.load_target(ROOT, root, "tabulate")
    sympy = json.loads(SYMPY_MANIFEST.read_text())
    data = {
        **{
            k: sympy[k]
            for k in (
                "snapshot_id",
                "index_id",
                "chunks",
                "representation_hashes_sha256",
                "sie_model_key",
                "embedding_model",
                "embedding_revision",
                "reranking_model",
                "reranking_revision",
                "provider",
                "model",
                "reasoning",
                "model_contract",
                "superlinked_combined_usd",
                "max_model_requests",
                "max_searches",
                "llm_run_usd",
                "llm_cumulative_usd",
                "sie_cumulative_usd",
                "sie_token_limit",
                "sie_request_limit",
                "prepared_images",
            )
            if k in sympy
        },  # fmt: skip
        "kind": "perfpilot_custom_live_authorization",
        "authorization_id": "c" * 32,
        "authorization_status": "pending_operator_approval",
        "task": target.id,
        "repository": target.spec.repository,
        "revision": target.spec.revision,
        "workload_sha256": target.workload_sha256,
        "original_image_id": target.image_id,
        "config_sha256": target.config_sha256,
        "spec_sha256": target.spec_sha256,
        "image_reference": target.image_reference,
        "retrieval_roots": list(target.retrieval.source_roots),
        "fresh_baseline": True,
        "investigation_policy": "m19",
        "artifact_root": str(target.spec.environment.artifact_dir),
        "prepared_at": "2026-12-12T00:00:00+00:00",
    }
    CustomLiveAuthorization.model_validate(data)
    folder = Path(target.spec.environment.artifact_dir) / "authorizations"
    folder.mkdir(parents=True)
    path = folder / f"{'c' * 32}.json"
    path.write_text(json.dumps(data, indent=2))
    return "c" * 32, path


class Recorder:
    def __init__(self) -> None:
        self.argv: list[list[str]] = []

    async def __call__(self, argv, cwd):
        self.argv.append(list(argv))
        script = (
            "import json; print(json.dumps({'schema':'perfpilot.cli.v1','type':'result',"
            "'command':'x','exit_code':0,'result':{'status':'ok'}}), flush=True)"
        )
        return await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, cwd=cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(
        repositories,
        "inspect_image",
        lambda ref: {
            "id": PINNED,
            "tags": [ref],
            "volumes": [],
            "onbuild": [],
            "created": None,
        },  # fmt: skip
    )
    paths = resolve_paths(ROOT, ROOT / "demo/evidence-m19", tmp_path / "cli")
    gate = SessionGate(8000, allowed_hosts=frozenset({"testserver"}))
    spawn = Recorder()
    supervisor = RunSupervisor(ROOT, tmp_path / "studio", spawn=spawn)
    app = create_app(paths, gate=gate, supervisor=supervisor)
    return paths, gate, supervisor, spawn, app


class client_for:  # noqa: N801 - used as `async with client_for(...) as (client, headers)`
    def __init__(self, app, gate):
        self.gate = gate
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )

    async def __aenter__(self):
        await self.client.__aenter__()
        origin = {"Origin": "http://testserver"}
        opened = await self.client.post(
            "/api/v1/studio/session", json={"token": self.gate.launch_token}, headers=origin
        )
        return self.client, {**origin, "X-PerfPilot-CSRF": opened.json()["csrf"]}

    async def __aexit__(self, *exc):
        await self.client.__aexit__(*exc)


def test_registry_is_an_explicit_allowlist():
    ids = [e.id for e in repositories.REGISTRY]
    assert ids == ["sympy-26063", "tabulate", "sqlparse", "sympy-26710", "sympy-24884",
                   "scripted-fixture"]  # fmt: skip
    configs = set(repositories.custom_configs(ROOT))
    # Built-in custom configs, plus any operator-registered local repositories (M22).
    assert {"tabulate", "sqlparse"} <= configs
    assert all(c.startswith("local-") for c in configs - {"tabulate", "sqlparse"})
    caps = {e.id: repositories.capabilities(e) for e in repositories.REGISTRY}
    assert caps["tabulate"]["live"] and caps["tabulate"]["index_check"]
    assert caps["sympy-26063"]["live"] and not caps["sympy-26063"]["repo_check"]
    assert not any(caps["sympy-26710"].values()) and not any(caps["sympy-24884"].values())
    assert caps["scripted-fixture"] == {"profile": False, "live": False, "repo_check": False,
                                        "index_check": False, "scripted": True}  # fmt: skip


def test_preparation_files_are_the_real_files_and_no_dockerfile_is_invented(tmp_path):
    files = {f["role"]: f for f in repositories.preparation_files(ROOT, tmp_path, "tabulate")}
    assert files["environment"]["content"] == (TABULATE / "Dockerfile").read_text()
    assert files["workload"]["content"] == (TABULATE / "workload.py").read_text()
    assert files["config"]["content"] == (TABULATE / "perfpilot.toml").read_text()
    assert "test/test_api.py" in files["tests"]["content"]
    sympy = {f["role"]: f for f in repositories.preparation_files(ROOT, tmp_path, "sympy-26063")}
    assert sympy["environment"]["title"] == "Environment specification"
    assert "No Dockerfile" in sympy["environment"]["note"]
    assert "swefficiency-images:sympy__sympy-26063" in sympy["environment"]["content"]
    # Registered views expose only an explicit projection: no dataset row, harness or solution.
    config = json.loads(sympy["config"]["content"])
    assert set(config) == {"benchmark_id", "repository", "revision", "workload_callable",
                           "workload_setup_callable", "performance", "minimum_speedup",
                           "provenance"}  # fmt: skip
    assert set(config["provenance"]) == {"dataset", "version", "workload_sha256"}
    assert "timeit.repeat" not in sympy["workload"]["content"]
    assert "PASS_TO_PASS" not in json.dumps(sympy)


def test_read_file_refuses_symlinks_and_oversize(tmp_path):
    target = tmp_path / "real"
    target.write_text("x")
    (tmp_path / "link").symlink_to(target)
    with pytest.raises(FileNotFoundError):
        repositories._read_file(tmp_path / "link")
    (tmp_path / "big").write_text("x" * (repositories.MAX_FILE_BYTES + 1))
    with pytest.raises(ValueError):
        repositories._read_file(tmp_path / "big")


def test_readiness_reports_missing_and_mismatched_images_with_commands(tmp_path):
    missing = repositories.readiness(ROOT, tmp_path, "tabulate", inspect=lambda ref: None)
    assert not missing["image_ready"]
    assert missing["commands"][0] == (
        "docker build -t perfpilot-custom/tabulate:0.10.0 examples/custom/tabulate"
    )
    other = {"id": "sha256:" + "9" * 64, "volumes": [], "onbuild": []}
    mismatch = repositories.readiness(ROOT, tmp_path, "tabulate", inspect=lambda ref: other)
    assert not mismatch["image_ready"] and "not the pinned" in mismatch["problems"][0]
    down = repositories.readiness(
        ROOT, tmp_path, "sqlparse", inspect=lambda ref: {"error": "docker_unavailable"}
    )
    assert not down["image_ready"] and "Docker is not reachable" in down["problems"][0]
    good = {"id": PINNED, "volumes": [], "onbuild": []}
    ready = repositories.readiness(ROOT, tmp_path, "tabulate", inspect=lambda ref: good)
    assert ready["image_ready"] and ready["local_image_id"] == PINNED


@pytest.mark.asyncio
async def test_routes_only_accept_registered_ids(studio):
    paths, gate, supervisor, spawn, app = studio
    async with client_for(app, gate) as (client, headers):
        listed = (await client.get("/api/v1/studio/repositories")).json()["items"]
        assert [r["id"] for r in listed][:3] == ["sympy-26063", "tabulate", "sqlparse"]
        assert all(str(ROOT) not in json.dumps(r) for r in listed)
        for bad in ("../../etc", "..%2F..%2Fetc", "nope", "fixture", "%2e%2e"):
            response = await client.get(f"/api/v1/studio/repositories/{bad}/files")
            assert response.status_code == 404, bad
        files = (await client.get("/api/v1/studio/repositories/sqlparse/files")).json()["files"]
        assert [f["role"] for f in files] == ["environment", "workload", "config", "tests"]
        refused = await client.post(
            "/api/v1/studio/repositories/sympy-26063/check", headers=headers
        )
        assert refused.status_code == 422
        assert (
            await client.post("/api/v1/studio/repositories/sympy-26710/profile", headers=headers)
        ).status_code == 422
        assert spawn.argv == []
        assert (
            await client.post(
                "/api/v1/studio/repositories/tabulate/check",
                headers={"Origin": "http://testserver"},
            )
        ).status_code == 403  # no CSRF header
        assert (
            await client.post("/api/v1/studio/repositories/tabulate/check", headers={
                **headers, "Origin": "http://evil.test"})
        ).status_code == 403  # fmt: skip
        assert spawn.argv == []


@pytest.mark.asyncio
async def test_checks_map_to_the_exact_cli_commands(studio):
    paths, gate, supervisor, spawn, app = studio
    config = str(TABULATE / "perfpilot.toml")
    async with client_for(app, gate) as (client, headers):
        for route, expected in (
            ("check", ["repo", "check", "--config", config]),
            ("index-check", ["repo", "index", "--config", config]),
            ("profile", ["profile", "--config", config]),
        ):
            job = await client.post(
                f"/api/v1/studio/repositories/tabulate/{route}", headers=headers
            )
            assert job.status_code == 202, job.text
            assert job.json()["repository"] == "tabulate"
            await supervisor.get(job.json()["id"]).task
            argv = spawn.argv[-1]
            assert argv[3 : 3 + len(expected)] == expected
            assert "--approval" not in argv and "--live" not in argv
        sympy = await client.post(
            "/api/v1/studio/repositories/sympy-26063/profile", headers=headers
        )
        await supervisor.get(sympy.json()["id"]).task
        assert spawn.argv[-1][3:6] == ["profile", "--task", "sympy__sympy-26063"]
        pre = await client.post(
            "/api/v1/studio/preflight",
            headers=headers,
            json={
                "config_id": "sqlparse",
                "provider": "superlinked",
                "policy": "m19",
                "contract_id": "deepseek-v4.1-flash-high",
                "llm_run_usd": 2,
            },  # fmt: skip
        )
        assert pre.status_code == 202 and pre.json()["repository"] == "sqlparse"
        await supervisor.get(pre.json()["id"]).task
        argv = spawn.argv[-1]
        sqlparse = str(ROOT / "examples/custom/sqlparse/perfpilot.toml")
        assert argv[3:8] == ["optimize", "--config", sqlparse, "--live", "--provider"]
        assert argv[argv.index("--model-contract") + 1].endswith(
            "examples/models/deepseek-v4.1-flash-high.json"
        )
        assert argv[argv.index("--investigation-policy") + 1] == "m19"


@pytest.mark.asyncio
async def test_custom_manifest_review_approval_and_dispatch_are_repository_scoped(studio):
    paths, gate, supervisor, spawn, app = studio
    auth_id, path = custom_manifest(paths.artifacts)
    async with client_for(app, gate) as (client, headers):
        # The SymPy scope never finds or parses a custom manifest.
        assert (await client.get(f"/api/v1/studio/authorizations/{auth_id}")).status_code == 404
        wrong = await client.get(f"/api/v1/studio/authorizations/{auth_id}?repository=sqlparse")
        assert wrong.status_code == 404
        view = (
            await client.get(f"/api/v1/studio/authorizations/{auth_id}?repository=tabulate")
        ).json()
        assert view["repository_id"] == "tabulate" and view["stale"] == []
        assert view["identity"]["config_sha256"] and view["identity"]["original_image_id"] == PINNED
        assert (await client.get(
            f"/api/v1/studio/authorizations/{auth_id}?repository=sympy-26710"
        )).status_code == 422  # fmt: skip
        early = await client.post(
            "/api/v1/studio/runs", headers=headers,
            json={"authorization_id": auth_id, "repository": "tabulate"},
        )  # fmt: skip
        assert early.status_code == 409  # not approved yet
        approved = await client.post(
            f"/api/v1/studio/authorizations/{auth_id}/approve",
            headers=headers,
            json={
                "sha256": view["sha256"],
                "confirm": view["confirmation_phrase"],
                "repository": "tabulate",
            },  # fmt: skip
        )
        assert approved.status_code == 200, approved.text
        assert json.loads(path.read_text())["authorization_status"] == "approved"
        started = await client.post(
            "/api/v1/studio/runs", headers=headers,
            json={"authorization_id": auth_id, "repository": "tabulate"},
        )  # fmt: skip
        assert started.status_code == 202, started.text
        await supervisor.get(started.json()["id"]).task
        argv = spawn.argv[-1]
        assert argv[3:8] == [
            "optimize", "--config", str(TABULATE / "perfpilot.toml"), "--live", "--approval",
        ]  # fmt: skip
        assert argv[8] == str(path.resolve())
        # Single use: once consumed (as the CLI does before any paid request), no restart.
        path.with_name(f"{auth_id}.consumed.json").write_text("{}")
        again = await client.post(
            "/api/v1/studio/runs", headers=headers,
            json={"authorization_id": auth_id, "repository": "tabulate"},
        )  # fmt: skip
        assert again.status_code == 409 and "already used" in again.text


@pytest.mark.asyncio
async def test_stale_custom_manifest_is_refused(studio):
    paths, gate, supervisor, spawn, app = studio
    auth_id, path = custom_manifest(paths.artifacts)
    data = json.loads(path.read_text())
    data["config_sha256"] = "0" * 64
    data["original_image_id"] = "sha256:" + "1" * 64
    path.write_text(json.dumps(data))
    async with client_for(app, gate) as (client, headers):
        view = (
            await client.get(f"/api/v1/studio/authorizations/{auth_id}?repository=tabulate")
        ).json()
        assert "config sha256 changed since preflight" in view["stale"]
        assert "image id changed since preflight" in view["stale"]
        refused = await client.post(
            f"/api/v1/studio/authorizations/{auth_id}/approve",
            headers=headers,
            json={
                "sha256": view["sha256"],
                "confirm": view["confirmation_phrase"],
                "repository": "tabulate",
            },  # fmt: skip
        )
        assert refused.status_code == 409 and "Stale authorization" in refused.text
        assert json.loads(path.read_text())["authorization_status"] == "pending_operator_approval"
    assert spawn.argv == []


@pytest.mark.asyncio
async def test_sympy_manifest_still_uses_the_default_scope(studio):
    paths, gate, supervisor, spawn, app = studio
    raw = json.loads(SYMPY_MANIFEST.read_text())
    raw["authorization_status"] = "pending_operator_approval"
    folder = paths.artifacts / "authorizations"
    folder.mkdir(parents=True)
    (folder / f"{raw['authorization_id']}.json").write_text(json.dumps(raw))
    async with client_for(app, gate) as (client, _):
        view = await client.get(f"/api/v1/studio/authorizations/{raw['authorization_id']}")
        assert view.status_code == 200 and view.json()["repository_id"] == "sympy-26063"
        scoped = await client.get(
            f"/api/v1/studio/authorizations/{raw['authorization_id']}?repository=tabulate"
        )
        assert scoped.status_code == 404


@pytest.mark.asyncio
async def test_draft_validation_writes_nothing_and_runs_nothing(studio):
    paths, gate, supervisor, spawn, app = studio
    before = sorted(p.name for p in (ROOT / "examples/custom").iterdir())
    config = (TABULATE / "perfpilot.toml").read_text().replace('"tabulate-format"', '"draft-tab"')
    workload = (TABULATE / "workload.py").read_text()
    async with client_for(app, gate) as (client, headers):
        good = await client.post(
            "/api/v1/studio/repositories/draft", headers=headers,
            json={"config": config, "workload": workload},
        )  # fmt: skip
        body = good.json()
        assert body["valid"] and body["task"] == "draft-tab" and body["local_image"] == "matches"
        clash = await client.post(
            "/api/v1/studio/repositories/draft", headers=headers,
            json={"config": config.replace('"draft-tab"', '"sympy__sympy-26063"'),
                  "workload": workload},
        )  # fmt: skip
        assert not clash.json()["valid"] and "collides" in clash.json()["problems"][0]
        escape = await client.post(
            "/api/v1/studio/repositories/draft", headers=headers,
            json={"config": config.replace('file = "workload.py"', 'file = "../x.py"'),
                  "workload": workload},
        )  # fmt: skip
        assert not escape.json()["valid"]
        broken = await client.post(
            "/api/v1/studio/repositories/draft", headers=headers,
            json={"config": "schema_version = 1\n[task]\n", "workload": workload},
        )  # fmt: skip
        assert not broken.json()["valid"]
        extra = await client.post(
            "/api/v1/studio/repositories/draft", headers=headers,
            json={"config": config, "workload": workload, "path": "/etc/passwd"},
        )  # fmt: skip
        assert extra.status_code == 422
    assert sorted(p.name for p in (ROOT / "examples/custom").iterdir()) == before
    assert spawn.argv == []
    assert [r["id"] for r in repositories.summaries(ROOT, paths.artifacts)].count("draft-tab") == 0


def test_public_result_keeps_readiness_fields_and_drops_the_rest():
    redact = Redactor(ROOT)
    check = public_result(
        {"command": "repo check", "exit_code": 5, "result": {"error": "failed",
         "approval_request": {"problems": ["Image x is not present"], "config_sha256": "c" * 64,
                              "preparation": {"verify": {"prepared_present": True,
                                                         "prepared_key": "k"}},
                              "image": {"id": "secret-ish"}}}},
        redact,
    )  # fmt: skip
    assert check["problems"] == ["Image x is not present"]
    assert check["preparation"] == {"verify": True} and "image" not in check
    profile = public_result(
        {"command": "profile", "exit_code": 0, "result": {"status": "succeeded", "hotspots": [
            {"name": "f", "path": f"{ROOT}/x.py", "line": 3, "self_seconds": 0.5, "junk": 1}]}},
        redact,
    )  # fmt: skip
    assert profile["hotspots"] == [{"name": "f", "path": "<repo>/x.py", "line": 3,
                                    "self_seconds": 0.5}]  # fmt: skip


def test_manifest_paths_become_identifiers_and_genuine_refusals_are_kept():
    redact = Redactor(ROOT)
    auth = "89fee5910cea4208bd71e37dbbd9e6b9"
    path = f"{ROOT}/artifacts/cli/custom/tabulate-format/authorizations/{auth}.json"
    pending = public_result(
        {"command": "optimize", "exit_code": 5, "result": {
            "error": "Live execution needs operator approval. Review the manifest, set "
                     'authorization_status to "approved", then run: perfpilot optimize --config '
                     f"{ROOT}/examples/custom/tabulate/perfpilot.toml --live --approval {path}",
            "approval_request": {"manifest": path, "authorization_id": auth}}},
        redact,
    )  # fmt: skip
    assert pending["exit_code"] == 5
    assert pending["approval_request"] == {"authorization_id": auth}
    assert pending["error"].endswith(f"--approval manifest {auth}")
    assert "[REDACTED]" not in pending["error"] and "authorizations/" not in pending["error"]
    assert str(ROOT) not in pending["error"]
    refused = public_result(
        {"command": "optimize", "exit_code": 5,
         "result": {"error": "Missing credentials for live execution: SUPERLINKED_API_KEY"}},
        redact,
    )  # fmt: skip
    assert refused == {
        "command": "optimize",
        "exit_code": 5,
        "error": "Missing credentials for live execution: SUPERLINKED_API_KEY",
    }
