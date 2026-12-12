"""M22 local repository onboarding, with temporary Git repositories and fake Docker."""

import asyncio
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import httpx
import pytest

from perfpilot.cli.settings import resolve_paths
from perfpilot.studio import build, local, repositories
from perfpilot.studio.app import create_app
from perfpilot.studio.catalog import PreflightRequest, preflight_argv
from perfpilot.studio.security import SessionGate
from perfpilot.studio.supervisor import RunSupervisor

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "sha256:" + "a" * 64


def git(repo: Path, *args: str) -> str:
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout


def make_repo(root: Path, name: str = "widget") -> Path:
    repo = root / "repositories" / name
    (repo / "widget").mkdir(parents=True)
    (repo / "widget/__init__.py").write_text("def total(xs):\n    return sum(xs)\n")
    (repo / "tests").mkdir()
    (repo / "tests/test_total.py").write_text("from widget import total\ndef test_total():\n"
                                              "    assert total([1, 2]) == 3\n")  # fmt: skip
    (repo / "benchmarks").mkdir()
    (repo / "benchmarks/bench_total.py").write_text("from widget import total\n")
    (repo / "requirements.txt").write_text("attrs\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "widget"\nrequires-python = ">=3.9"\n'
                                         '[project.optional-dependencies]\ntest = ["pytest"]\n'
                                         "[tool.pytest.ini_options]\n")  # fmt: skip
    (repo / "Dockerfile").write_text("FROM python:3.12-slim\n")
    git(repo, "init", "-q")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return repo


def tree_digest(path: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if p.is_file() and ".git/index" not in str(p):
            h.update(str(p.relative_to(path)).encode() + p.read_bytes())
    return h.hexdigest()


def edited(proposal: dict) -> dict:
    workload = (
        "import widget\n\n\ndef setup():\n    pass\n\n\n"
        "def workload():\n    widget.total(range(1000))\n"
    )
    return {
        "dockerfile": proposal["dockerfile"],
        "workload": workload,
        "config": proposal["config"],
    }


def test_discovery_reports_structure_and_rejects_unsafe_entries(tmp_path):
    repo = make_repo(tmp_path)
    dirty = make_repo(tmp_path, "dirty")
    (dirty / "widget/__init__.py").write_text("changed\n")
    (tmp_path / "outside").mkdir()
    (tmp_path / "repositories/link").symlink_to(tmp_path / "outside")
    (tmp_path / "repositories/.hidden").mkdir()
    (tmp_path / "repositories/bad name").mkdir()
    (tmp_path / "repositories/README.md").write_text("x")
    found = local.discover(tmp_path)
    names = {item["name"]: item for item in found["items"]}
    assert set(names) == {"widget", "dirty"}
    widget = names["widget"]
    assert widget["git"]["clean"] and len(widget["git"]["revision"]) == 40
    assert not names["dirty"]["git"]["clean"] and names["dirty"]["git"]["changes"] == 1
    info = widget["inspection"]
    assert info["packages"] == ["widget"] and info["test_dirs"] == ["tests"]
    assert "requirements.txt" in info["manifests"] and "pyproject.toml" in info["manifests"]
    assert info["benchmarks"] == ["benchmarks/bench_total.py"]
    assert info["dockerfiles"] == ["Dockerfile"]
    assert info["requires_python"] == ">=3.9" and info["test_extras"] == ["test"]
    assert info["pytest_config"] == ["pyproject.toml [tool.pytest.ini_options]"]
    assert widget["status"]["configured"] is False
    with pytest.raises(local.OnboardingError):
        local.source_for(tmp_path, "local-link-" + hashlib.sha256(b"link").hexdigest()[:6])
    with pytest.raises(local.OnboardingError):
        local.source_for(tmp_path, "../../etc")
    assert repo.is_dir()


def test_git_is_not_run_when_repository_config_could_execute_commands(tmp_path):
    repo = make_repo(tmp_path)
    marker = tmp_path / "ran"
    hook = tmp_path / "monitor.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    with (repo / ".git/config").open("a") as stream:
        stream.write(f'[core]\n\tfsmonitor = {hook}\n[filter "x"]\n\tclean = {hook}\n')
    state = local.git_state(repo)
    assert not state["available"]
    assert any("fsmonitor" in p for p in state["problems"])
    assert any("[filter]" in p for p in state["problems"])
    assert not marker.exists()


def test_analyze_save_never_touches_the_repository_and_registers_only_when_complete(tmp_path):
    repo = make_repo(tmp_path)
    before = tree_digest(repo)
    rid = local.local_id("widget")
    analysis = local.analyze(tmp_path, rid)
    proposal = analysis["proposal"]
    assert proposal == local.analyze(tmp_path, rid)["proposal"]  # deterministic
    assert "FROM python:3.12-slim" in proposal["dockerfile"]
    assert "pip install --no-cache-dir -r requirements.txt" in proposal["dockerfile"]
    assert 'pip install --no-cache-dir -e ".[test]"' in proposal["dockerfile"]
    assert local.TEMPLATE_MARKER in proposal["workload"]
    assert "benchmarks/bench_total.py" in analysis["previews"]
    # The unedited proposal saves, but it is not registered (template workload, no image).
    saved = local.save(
        tmp_path, rid, {k: proposal[k] for k in ("dockerfile", "workload", "config")}
    )
    assert saved["valid"] and saved["identity"]["image_id"] is None
    state = local.status(tmp_path, rid)
    assert state["configured"] and state["config_valid"] and not state["registered"]
    local.save(tmp_path, rid, edited(proposal))
    assert not local.status(tmp_path, rid)["registered"]  # still no image
    assert tree_digest(repo) == before
    folder = tmp_path / "repository_configs" / rid
    assert sorted(p.name for p in folder.iterdir()) == [
        "Dockerfile",
        "identity.json",
        "perfpilot.toml",
        "workload.py",
    ]
    assert rid not in repositories.custom_configs(tmp_path)


def test_validation_refuses_identity_changes_and_unsafe_dockerfiles(tmp_path):
    make_repo(tmp_path)
    rid = local.local_id("widget")
    files = edited(local.analyze(tmp_path, rid)["proposal"])
    revision = local.git_state(local.source_for(tmp_path, rid))["revision"]
    assert local.validate_files(tmp_path, rid, files, revision)["valid"]
    bad = {**files, "config": files["config"].replace(f'id = "{rid}"', 'id = "other-repo"')}
    assert "task.id must stay" in " ".join(
        local.validate_files(tmp_path, rid, bad, revision)["problems"]
    )
    for line in ("RUN --mount=type=bind,source=/,target=/h true", "RUN --network=host true",
                 "VOLUME /data"):  # fmt: skip
        unsafe = {**files, "dockerfile": files["dockerfile"] + line + "\n"}
        assert not local.validate_files(tmp_path, rid, unsafe, revision)["valid"], line
    nocopy = {**files, "dockerfile": "FROM python:3.12-slim\n"}
    assert not local.validate_files(tmp_path, rid, nocopy, revision)["valid"]
    dirty_repo = local.source_for(tmp_path, rid)
    (dirty_repo / "new.txt").write_text("untracked")
    with pytest.raises(local.OnboardingError, match="clean"):
        local.save(tmp_path, rid, files)


def test_build_context_is_the_pinned_snapshot_only(tmp_path):
    repo = make_repo(tmp_path)
    rid = local.local_id("widget")
    local.save(tmp_path, rid, edited(local.analyze(tmp_path, rid)["proposal"]))
    (repo / "ignored.log").write_text("x")
    with pytest.raises(local.OnboardingError, match="changed"):
        local.build_context(tmp_path, rid)  # untracked file makes the tree dirty
    (repo / "ignored.log").unlink()
    context, facts = local.build_context(tmp_path, rid)
    names = tarfile.open(fileobj=io.BytesIO(context)).getnames()
    assert "Dockerfile" in names and "source/widget/__init__.py" in names
    assert not [n for n in names if n.startswith("source/.git/") or n == "source/.git"]
    assert [
        n for n in names if n not in {"Dockerfile", "source"} and not n.startswith("source/")
    ] == []
    plan = local.build_plan(tmp_path, rid, lambda ref: None)
    assert plan == local.build_plan(tmp_path, rid, lambda ref: None)
    assert plan["base_images"] == [{"reference": "python:3.12-slim", "present_locally": False}]


class FakeClient:
    def __init__(self, messages, interrupt=False):
        self.messages, self.interrupt, self.built = messages, interrupt, {}
        self.api = self
        self.images = self

    def build(self, **kwargs):
        self.kwargs = kwargs
        yield from self.messages
        if self.interrupt:
            raise KeyboardInterrupt
        self.built[kwargs["tag"]] = IMAGE

    def get(self, tag):
        return type("Image", (), {"id": self.built[tag]})()

    def close(self):
        pass


def build_ready(tmp_path):
    make_repo(tmp_path)
    rid = local.local_id("widget")
    local.save(tmp_path, rid, edited(local.analyze(tmp_path, rid)["proposal"]))
    return rid, local.build_plan(tmp_path, rid, lambda ref: None)


def test_build_pins_the_image_and_registers_the_repository(tmp_path, capsys, monkeypatch):
    rid, plan = build_ready(tmp_path)
    monkeypatch.setattr(build, "_inspect", lambda ref: None)
    client = FakeClient([{"stream": "Step 1/9 : FROM python:3.12-slim\n"}])
    assert build.run(tmp_path, rid, "0" * 64, lambda: client) == 5
    assert build.run(tmp_path, rid, plan["plan_sha256"], lambda: client) == 0
    kwargs = client.kwargs
    assert kwargs["custom_context"] and kwargs["forcerm"] and not kwargs.get("buildargs")
    assert "network_mode" not in kwargs and kwargs["container_limits"]["memory"] > 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[-1]["exit_code"] == 0 and lines[-1]["result"]["image_id"] == IMAGE
    assert all(line["schema"] == "perfpilot.cli.v1" for line in lines)
    state = local.status(tmp_path, rid)
    assert state["image_built"] and state["image_pinned"] and state["registered"]
    assert f'id = "{IMAGE}"' in local.saved_files(tmp_path, rid)["config"]
    # Registered without any code change; the guided workflow and CLI mapping accept it.
    assert rid in repositories.custom_configs(tmp_path)
    assert repositories.entry(rid, tmp_path).kind == "custom"
    argv = preflight_argv(
        tmp_path, tmp_path / "cli",
        PreflightRequest(config_id=rid, provider="gemini", policy="m19"),
    )  # fmt: skip
    assert argv[3:6] == [
        "optimize",
        "--config",
        str(tmp_path / "repository_configs" / rid / "perfpilot.toml"),
    ]
    # Re-saving with an unchanged Dockerfile keeps the pin; a changed one drops it.
    files = local.saved_files(tmp_path, rid)
    local.save(
        tmp_path, rid, {**files, "config": files["config"].replace(IMAGE, local.PLACEHOLDER_ID)}
    )
    assert local.status(tmp_path, rid)["registered"]
    local.save(tmp_path, rid, {**files, "dockerfile": files["dockerfile"] + "RUN true\n"})
    assert not local.status(tmp_path, rid)["registered"]


def test_build_failure_timeout_and_cancel_exit_codes(tmp_path, capsys, monkeypatch):
    rid, plan = build_ready(tmp_path)
    monkeypatch.setattr(build, "_inspect", lambda ref: None)
    failing = FakeClient([{"stream": "Step 1/2\n"}, {"error": "pip failed"}])
    assert build.run(tmp_path, rid, plan["plan_sha256"], lambda: failing) == 6
    cancelled = FakeClient([{"stream": "Step 1/2\n"}], interrupt=True)
    assert build.run(tmp_path, rid, plan["plan_sha256"], lambda: cancelled) == 130
    monkeypatch.setattr(local, "BUILD_TIMEOUT", -1)  # part of the reviewed plan
    assert build.run(tmp_path, rid, plan["plan_sha256"], lambda: failing) == 5
    replanned = local.build_plan(tmp_path, rid, lambda ref: None)
    slow = FakeClient([{"stream": "Step 1/2\n"}])
    assert build.run(tmp_path, rid, replanned["plan_sha256"], lambda: slow) == 6
    assert not local.status(tmp_path, rid)["image_built"]
    capsys.readouterr()


class Recorder:
    def __init__(self):
        self.argv = []

    async def __call__(self, argv, cwd):
        self.argv.append(list(argv))
        script = ("import json; print(json.dumps({'schema':'perfpilot.cli.v1','type':'result',"
                  "'command':'x','exit_code':0,'result':{}}), flush=True)")  # fmt: skip
        return await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, cwd=cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip


@pytest.mark.asyncio
async def test_local_routes_validate_ids_and_gate_the_build(tmp_path, monkeypatch):
    rid, plan = build_ready(tmp_path)
    monkeypatch.setattr(repositories, "inspect_image", lambda ref: None)
    paths = resolve_paths(tmp_path, ROOT / "demo/evidence-m19", tmp_path / "cli")
    gate = SessionGate(8000, allowed_hosts=frozenset({"testserver"}))
    spawn = Recorder()
    supervisor = RunSupervisor(tmp_path, tmp_path / "studio", spawn=spawn)
    app = create_app(paths, gate=gate, supervisor=supervisor)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        origin = {"Origin": "http://testserver"}
        csrf = (await client.post("/api/v1/studio/session", json={"token": gate.launch_token},
                                  headers=origin)).json()["csrf"]  # fmt: skip
        headers = {**origin, "X-PerfPilot-CSRF": csrf}
        listed = (await client.get("/api/v1/studio/local")).json()
        assert [i["id"] for i in listed["items"]] == [rid]
        assert str(tmp_path) not in json.dumps(listed)
        for bad in ("..%2F..%2Fetc", "local-x", "widget", "local-widget-000000"):
            assert (await client.get(f"/api/v1/studio/local/{bad}/analysis")).status_code == 404
        assert (await client.get(f"/api/v1/studio/local/{rid}/analysis")).status_code == 200
        got = (await client.get(f"/api/v1/studio/local/{rid}/build-plan")).json()
        assert got["plan_sha256"] == plan["plan_sha256"] and got["confirmation_phrase"].startswith(
            "build "
        )
        url = f"/api/v1/studio/local/{rid}/build"
        phrase = got["confirmation_phrase"]
        wrong = await client.post(
            url, headers=headers, json={"plan_sha256": plan["plan_sha256"], "confirm": "yes"}
        )
        assert wrong.status_code == 422
        stale = await client.post(
            url, headers=headers, json={"plan_sha256": "0" * 64, "confirm": phrase}
        )
        assert stale.status_code == 409 and spawn.argv == []
        unsafe = await client.post(
            f"/api/v1/studio/local/{rid}/config", headers=headers,
            json={**edited(local.analyze(tmp_path, rid)["proposal"]),
                  "dockerfile": "FROM x\nRUN --mount=type=bind,target=/h true\nCOPY source/ /w\n"},
        )  # fmt: skip
        assert unsafe.status_code == 422
        ok = await client.post(f"/api/v1/studio/local/{rid}/build", headers=headers,
                               json={"plan_sha256": plan["plan_sha256"],
                                     "confirm": got["confirmation_phrase"]})  # fmt: skip
        assert ok.status_code == 202 and ok.json()["kind"] == "image_build"
        await supervisor.get(ok.json()["id"]).task
        assert spawn.argv[-1][1:3] == ["-m", "perfpilot.studio.build"]
        assert spawn.argv[-1][-2:] == ["--plan-sha256", plan["plan_sha256"]]
        # Not registered yet (no image), so the guided workflow and derived images refuse it.
        assert (await client.get(f"/api/v1/studio/repositories/{rid}/files")).status_code == 404
        assert (await client.get(f"/api/v1/studio/local/{rid}/derived")).status_code == 404


def test_repo_prepare_requires_one_approval_per_absent_image(tmp_path):
    from perfpilot.cli import custom
    from perfpilot.cli.codes import Refused
    from perfpilot.cli.execute import Runtime
    from perfpilot.cli.output import Reporter

    class Env:
        def __init__(self, purpose):
            self.purpose, self.prepared = purpose, False

        async def preparation_status(self):
            key = self.purpose[0] * 64
            return {"original_present": True, "original_image_id": IMAGE,
                    "prepared_key": key, "prepared_present": self.prepared}  # fmt: skip

        async def _call(self, fn):
            return fn(None)

        def _prepare(self, client):
            self.prepared = True
            return "sha256:" + "b" * 64

    envs = {p: Env(p) for p in custom.PURPOSES}
    config = ROOT / "examples/custom/tabulate/perfpilot.toml"
    target = repositories.load_target(ROOT, tmp_path, "tabulate")
    runtime = Runtime(root=tmp_path)
    runtime.extra.update(
        inspect_image=lambda ref: {"id": target.image_id, "volumes": [], "onbuild": []},
        preparation_environment=lambda target, purpose: envs[purpose],
    )
    paths = resolve_paths(ROOT, None, tmp_path)
    with pytest.raises(Refused) as refused:
        asyncio.run(custom.prepare(config, [], paths, Reporter("json"), runtime))
    requests = refused.value.request["requests"]
    assert [r["purpose"] for r in requests] == ["verify", "profile", "snapshot"]
    assert not any(e.prepared for e in envs.values())
    approvals = []
    for request in requests:
        path = tmp_path / f"{request['purpose']}.json"
        path.write_text(json.dumps({**request, "status": "approved"}))
        approvals.append(path)
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({**requests[0], "status": "approved", "prepared_key": "f" * 64}))
    with pytest.raises(Refused, match="does not match"):
        asyncio.run(custom.prepare(config, [bad, *approvals[1:]], paths, Reporter("json"), runtime))
    assert asyncio.run(custom.prepare(config, approvals, paths, Reporter("json"), runtime)) == 0
    assert all(e.prepared for e in envs.values())
