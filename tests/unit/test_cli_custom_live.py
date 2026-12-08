"""M15 custom indexing and cache-only live paths. Every SIE, provider and Docker effect is faked."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_cli_live import IMAGE, MODEL_KEY, FakeIndex, Harness

from perfpilot.cli import app, custom_live
from perfpilot.cli.codes import ExitCode
from perfpilot.evaluation.authorization import load_authorization, load_custom_authorization
from perfpilot.retrieval.snapshot import digest

CONFIG = f"""schema_version = 1

[task]
id = "demo-repo"
repository = "example/demo"
revision = "{"b" * 40}"

[image]
reference = "perfpilot-custom/demo:1"
id = "{IMAGE}"
repository_dir = "/workspace/repo"

[workload]
file = "workload.py"

[correctness]
selections = [["test"]]

[paths]
writable = ["pkg"]
protected = ["test"]
"""
WORKLOAD = "from pkg.core import run\n\n\ndef workload():\n    run()\n"


class CustomIndex(FakeIndex):
    """FakeIndex with a cache store keyed exactly like the real one, and a fake embed."""

    def __init__(self, n=3, cached=None):
        super().__init__(n, cached)
        self.manifest.model_key = None
        self.manifest.error = None
        index = self

        def has_cached(key, model_key, dimension):
            return key in {
                digest([MODEL_KEY, index.chunks[i].representation()]) for i in index.cached
            }

        self.store = SimpleNamespace(close=lambda: None, has_cached=has_cached)
        self.embedded_with = None

    def cache_coverage(self, key, dimension):
        coverage = super().cache_coverage(key, dimension)
        coverage["conservative_input_tokens"] = 300 * coverage["cache_misses"]
        return coverage

    async def link_from_cache(self, key, dimension):
        manifest = await super().link_from_cache(key, dimension)
        manifest.model_key = key
        return manifest

    async def embed(self, provider, selected=None):
        self.embedded_with = provider
        self.cached = set(range(len(self.chunks)))
        self.manifest.state = "ready"
        self.manifest.model_key = MODEL_KEY
        return self.manifest


class Custom(Harness):
    def __init__(self, tmp_path, cached=None, **overrides):
        super().__init__(tmp_path, **overrides)
        self.index = CustomIndex(cached=cached)
        self.rt.extra["index_search"] = self.index_search
        directory = tmp_path / "repo-config"
        directory.mkdir()
        (directory / "workload.py").write_text(WORKLOAD)
        self.config = directory / "perfpilot.toml"
        self.config.write_text(CONFIG)
        self.task_dir = self.paths.artifacts / "custom" / "demo-repo"

    async def snapshot(self, spec, config):
        self.calls.append(("snapshot",))
        return SimpleNamespace(id="f" * 64, files=[SimpleNamespace(byte_count=100)] * 2)

    def index_search(self, rt, store, auth, sie):
        self.calls.append(("index_search",))
        return self.search

    def main(self, argv, capsys):
        code = app.main([*argv, "--json", "--root", str(self.paths.root)], live=self.rt)
        lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]
        return code, lines[-1]["result"]

    def run_index(self, capsys, *extra):
        return self.main(["repo", "index", "--config", str(self.config), *extra], capsys)

    def live(self, capsys, *extra):
        return self.main(["optimize", "--config", str(self.config), "--live", *extra], capsys)


def approve(path):
    data = json.loads(Path(path).read_text())
    data["authorization_status"] = "approved"
    Path(path).write_text(json.dumps(data))
    return Path(path)


def paid(calls):
    return [c for c in calls if c[0] in {"index_search", "make_search", "make_model", "run"}]


def test_index_preflight_binds_the_missing_set_and_budget_without_paid_clients(tmp_path, capsys):
    h = Custom(tmp_path, cached={0})
    code, out = h.run_index(capsys)
    assert code == ExitCode.REFUSED and paid(h.calls) == []
    manifest = json.loads(Path(out["approval_request"]["manifest"]).read_text())
    assert manifest["kind"] == "perfpilot_index_authorization"
    assert manifest["authorization_status"] == "pending_operator_approval"
    assert manifest["missing_embeddings"] == 2 and manifest["chunks"] == 3
    assert manifest["conservative_input_tokens"] == 600 and manifest["minimum_requests"] == 1
    assert manifest["max_new_tokens"] == 1200 and manifest["max_new_requests"] == 2
    assert manifest["artifact_root"] == str(h.task_dir)
    assert Path(out["approval_request"]["manifest"]).is_relative_to(h.task_dir)


def test_index_preflight_with_full_cache_links_and_needs_no_approval(tmp_path, capsys):
    h = Custom(tmp_path)
    code, out = h.run_index(capsys)
    assert code == ExitCode.OK and h.index.linked and out["cache_misses"] == 0


def test_snapshot_image_preparation_needs_its_own_approval(tmp_path, capsys):
    h = Custom(tmp_path, cached=set())
    h.states["snapshot"] = {**h.states["snapshot"], "prepared_present": False}
    code, out = h.run_index(capsys)
    assert code == ExitCode.REFUSED
    request = out["approval_request"]
    assert request["purpose"] == "snapshot" and request["task"] == "demo-repo"
    assert "--image-approval" in out["error"]
    assert ("snapshot",) not in h.calls


def test_approved_index_transmits_only_the_missing_set_once(tmp_path, capsys):
    h = Custom(tmp_path, cached={0})
    _, out = h.run_index(capsys)
    path = approve(out["approval_request"]["manifest"])
    code, outcome = h.run_index(capsys, "--approval", str(path))
    assert code == ExitCode.OK, outcome
    assert h.search.approved == [2] and h.index.embedded_with is h.search
    assert outcome["state"] == "ready" and outcome["cache_misses_after"] == 0
    auth_id = json.loads(path.read_text())["authorization_id"]
    assert (h.task_dir / "authorizations" / f"{auth_id}.consumed.json").is_file()
    assert (h.task_dir / "authorizations" / f"{auth_id}.outcome.json").is_file()

    h.index.cached = {0}  # even if vectors vanished, the manifest is single use
    code, out = h.run_index(capsys, "--approval", str(path))
    assert code == ExitCode.REFUSED and "consumed" in out["error"]


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda h: setattr(h.index, "cached", {0, 1}), "missing embedding set changed"),
        (lambda h: h.sie.update(settled_plus_reserved_usd=19.9999999), "cumulative ceiling"),
        (lambda h: h.metadata_value.update(model_key="c" * 64), "SIE model contract"),
        (
            lambda h: h.config.write_text(CONFIG + "\n[verification]\nminimum_speedup = 1.1\n"),
            "spec_sha256 changed",
        ),
    ],
)
def test_changed_index_prerequisites_refuse_before_consumption(tmp_path, capsys, mutate, reason):
    h = Custom(tmp_path, cached={0})
    _, out = h.run_index(capsys)
    path = approve(out["approval_request"]["manifest"])
    mutate(h)
    code, out = h.run_index(capsys, "--approval", str(path))
    assert code == ExitCode.REFUSED and reason in out["error"]
    assert paid(h.calls) == [] and not list(h.task_dir.glob("authorizations/*.consumed.json"))


def test_pending_index_manifest_is_refused(tmp_path, capsys):
    h = Custom(tmp_path, cached={0})
    _, out = h.run_index(capsys)
    code, out = h.run_index(capsys, "--approval", out["approval_request"]["manifest"])
    assert code == ExitCode.REFUSED and "not approved" in out["error"]


def test_custom_live_preflight_is_cache_only(tmp_path, capsys):
    h = Custom(tmp_path, cached={0})
    code, out = h.live(capsys)
    assert code == ExitCode.REFUSED and "repo index" in out["error"]
    assert paid(h.calls) == [] and not h.index.linked


def test_custom_live_manifest_dispatches_once_under_the_task_directory(tmp_path, capsys):
    h = Custom(tmp_path)
    code, out = h.live(capsys, "--provider", "openai")
    assert code == ExitCode.REFUSED
    path = Path(out["approval_request"]["manifest"])
    manifest = json.loads(path.read_text())
    assert manifest["kind"] == "perfpilot_custom_live_authorization"
    assert manifest["task"] == "demo-repo" and manifest["expected_new_embeddings"] == 0
    assert manifest["retrieval_roots"] == ["pkg"] and len(manifest["spec_sha256"]) == 64
    with pytest.raises(ValueError):
        load_authorization(path)  # the M14 loader never accepts a custom manifest

    approve(path)
    code, result = h.live(capsys, "--approval", str(path))
    assert code == ExitCode.OK, result
    assert [c for c in h.calls if c[0] == "run"] == [("run",)]
    assert (
        h.task_dir / "authorizations" / f"{manifest['authorization_id']}.consumed.json"
    ).exists()
    code, out = h.live(capsys, "--approval", str(path))
    assert code == ExitCode.REFUSED and "consumed" in out["error"]
    assert len([c for c in h.calls if c[0] == "run"]) == 1


def test_m14_manifest_is_not_a_custom_authorization(tmp_path):
    m14 = tmp_path / "m14.json"
    m14.write_text(json.dumps({"kind": "perfpilot_live_authorization"}))
    with pytest.raises(ValueError):
        load_custom_authorization(m14)


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (
            lambda h: h.config.write_text(CONFIG.replace('protected = ["test"]', "protected = []")),
            "spec_sha256 changed",
        ),
        (lambda h: (h.config.parent / "workload.py").write_text(WORKLOAD + "\n"), "changed"),
        (
            lambda h: h.states["verify"].update(prepared_key="9" * 64),
            "prepared image identity changed",
        ),
        (lambda h: setattr(h, "llm", 19.5), "LLM run reservation"),
    ],
)
def test_changed_custom_prerequisites_refuse_before_payment(tmp_path, capsys, mutate, reason):
    h = Custom(tmp_path)
    _, out = h.live(capsys)
    path = approve(out["approval_request"]["manifest"])
    mutate(h)
    code, out = h.live(capsys, "--approval", str(path))
    assert code == ExitCode.REFUSED and reason in out["error"]
    assert paid(h.calls) == []


def test_offline_custom_optimize_is_a_usage_error(tmp_path, capsys):
    h = Custom(tmp_path)
    code = app.main(["optimize", "--config", str(h.config), "--plain"], live=h.rt)
    assert code == ExitCode.USAGE and paid(h.calls) == []


def test_guard_blocks_custom_dispatch_against_the_repository(capsys):
    from conftest import RealAccessBlocked

    from perfpilot.cli.live import LiveRuntime
    from perfpilot.cli.output import Reporter
    from perfpilot.cli.settings import resolve_paths

    rt = LiveRuntime(paths=resolve_paths())
    with pytest.raises(RealAccessBlocked):
        import asyncio

        asyncio.run(custom_live.run("index", Path("x.toml"), None, Reporter("plain"), rt))


def test_manifests_use_the_raised_cumulative_ceilings_and_reject_higher(tmp_path, capsys):
    from perfpilot.evaluation.authorization import IndexAuthorization

    h = Custom(tmp_path, cached={0})
    _, out = h.run_index(capsys)
    path = Path(out["approval_request"]["manifest"])
    manifest = json.loads(path.read_text())
    assert (manifest["sie_cumulative_usd"], manifest["sie_token_limit"]) == (20.0, 500_000_000)
    assert manifest["sie_request_limit"] == 10_000
    for field, value in [
        ("sie_cumulative_usd", 20.01),
        ("sie_token_limit", 500_000_001),
        ("sie_request_limit", 10_001),
    ]:
        with pytest.raises(ValueError):
            IndexAuthorization.model_validate({**manifest, field: value})


def test_custom_live_manifest_caps_sie_at_this_runs_reservation(tmp_path, capsys):
    from perfpilot.evaluation.authorization import retrieval_reservation

    h = Custom(tmp_path)
    _, out = h.live(capsys)
    manifest = json.loads(Path(out["approval_request"]["manifest"]).read_text())
    tokens, usd = retrieval_reservation(12)
    assert 0 <= manifest["sie_cumulative_usd"] - (1.1 + usd) < 1e-6
    assert manifest["sie_token_limit"] == 76_000_000 + tokens
    assert manifest["sie_request_limit"] == 1224 + 72
    approve(Path(out["approval_request"]["manifest"]))
    h.sie["settled_plus_reserved_usd"] = 1.11  # any new exposure no longer fits the cap
    code, out = h.live(capsys, "--approval", out["approval_request"]["manifest"])
    assert code == ExitCode.REFUSED and "SIE spend" in out["error"] and paid(h.calls) == []


async def test_custom_live_runs_request_a_fresh_baseline_and_m14_does_not(monkeypatch):
    import perfpilot.agents.workflow as workflow
    from perfpilot.cli import live

    configs = []

    async def capture(spec, index, model, *, config, retrieval, live_approved):
        configs.append(config.fresh_baseline)

    monkeypatch.setattr(workflow, "run_optimization", capture)
    common = {
        "model": "gpt-6.2-sol",
        "max_model_requests": 20,
        "max_searches": 12,
        "sie_token_limit": 82_000_000,
        "llm_run_usd": 2.0,
        "llm_cumulative_usd": 20.0,
    }
    await live._run(None, None, None, None, SimpleNamespace(**common, fresh_baseline=True))
    await live._run(None, None, None, None, SimpleNamespace(**common))
    assert configs == [True, False]


def test_index_refuses_a_different_retrieval_store_or_tampered_request_count(tmp_path, capsys):
    h = Custom(tmp_path, cached={0})
    _, out = h.run_index(capsys)
    path = approve(out["approval_request"]["manifest"])
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, "minimum_requests": 2, "max_new_requests": 4}))
    code, out = h.run_index(capsys, "--approval", str(path))
    assert code == ExitCode.REFUSED and "missing batches" in out["error"]
    path.write_text(json.dumps({**data, "retrieval_store": str(tmp_path / "other")}))
    code, out = h.run_index(capsys, "--approval", str(path))
    assert code == ExitCode.REFUSED and "retrieval store" in out["error"]
    assert paid(h.calls) == []


def test_failed_index_embedding_records_an_outcome(tmp_path, capsys):
    h = Custom(tmp_path, cached={0})

    async def broken(provider, selected=None):
        raise RuntimeError("SIE operation failed: ClientError")

    h.index.embed = broken
    _, out = h.run_index(capsys)
    path = approve(out["approval_request"]["manifest"])
    code, _ = h.run_index(capsys, "--approval", str(path))
    assert code == ExitCode.INTERNAL_ERROR
    auth_id = json.loads(path.read_text())["authorization_id"]
    outcome = json.loads((h.task_dir / "authorizations" / f"{auth_id}.outcome.json").read_text())
    assert outcome["state"] == "failed" and outcome["error_type"] == "RuntimeError"


def test_custom_manifest_binds_the_retrieval_store_and_fresh_baseline(tmp_path, capsys):
    h = Custom(tmp_path)
    _, out = h.live(capsys)
    path = Path(out["approval_request"]["manifest"])
    manifest = json.loads(path.read_text())
    assert manifest["fresh_baseline"] is True
    assert manifest["retrieval_store"] == str(h.paths.retrieval.resolve())
    approve(path)
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, "retrieval_store": str(tmp_path / "other")}))
    code, out = h.live(capsys, "--approval", str(path))
    assert code == ExitCode.REFUSED and "retrieval store" in out["error"] and paid(h.calls) == []
