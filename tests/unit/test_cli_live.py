"""Deterministic M14 live-path tests. Every provider, SIE, Docker and ledger effect is faked;
no network request or paid call is possible."""

import asyncio
import hashlib
import io
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from perfpilot.cli import app, live
from perfpilot.cli.codes import ExitCode
from perfpilot.cli.output import Reporter
from perfpilot.cli.settings import resolve_paths
from perfpilot.cli.tasks import build_spec
from perfpilot.evaluation.authorization import (
    LiveAuthorization,
    check_authorization,
    consume_once,
    representation_aggregate,
    retrieval_reservation,
)
from perfpilot.retrieval.engine import CacheMiss, RetrievalIndex
from perfpilot.retrieval.sie import model_contract
from perfpilot.retrieval.snapshot import digest
from perfpilot.retrieval.storage import Store
from perfpilot.schemas.optimization import Attempt, WorkflowResult
from perfpilot.schemas.retrieval import IndexManifest, InferenceConfig, RetrievalConfig

TASK = "sympy__sympy-26063"
MODEL_KEY = "a" * 64
IMAGE = "sha256:" + "1" * 64
PREPARED = {"verify": "2" * 64, "profile": "3" * 64, "snapshot": "4" * 64}
METADATA = {
    "model_key": MODEL_KEY,
    "embedding_model": "Qwen/Qwen3-Embedding-4B",
    "embedding_revision": "5cf2132abc99cad020ac570b19d031efec650f2b",
    "reranking_model": "Qwen/Qwen3-Reranker-4B",
    "reranking_revision": "22e683669bc0f0bd69640a1354a6d0aebcfeede5",
    "dimension": 4,
}
SIE = {
    "settled_usd": 0.9,
    "settled_plus_reserved_usd": 1.1,
    "http_attempts": 1224,
    "conservative_input_tokens": 76_000_000,
    "unknown_charges": 25,
}


class Chunk:
    def __init__(self, n):
        self.id = f"c{n}"
        self.text = f"def f{n}(): return {n}\n"

    def representation(self):
        return self.text


class FakeIndex:
    def __init__(self, n=3, cached=None, state="ready"):
        self.id = "e" * 64
        self.chunks = [Chunk(i) for i in range(n)]
        self.cached = set(range(n)) if cached is None else cached
        self.manifest = SimpleNamespace(
            snapshot_id="f" * 64, state=state, embedded=n, chunks=n, model_key=MODEL_KEY
        )
        self.store = SimpleNamespace(close=lambda: None)
        self.snapshot = SimpleNamespace(files=[1, 2])
        self.linked = False

    def cache_coverage(self, key, dimension):
        hits = len(self.cached)
        return {
            "chunks": len(self.chunks),
            "cache_hits": hits,
            "cache_misses": len(self.chunks) - hits,
            "conservative_input_tokens": 0,
        }

    async def link_from_cache(self, key, dimension):
        if len(self.cached) != len(self.chunks):
            raise CacheMiss(len(self.chunks) - len(self.cached), len(self.chunks))
        self.linked = True
        return self.manifest


class FakeSearch:
    def __init__(self, key=MODEL_KEY):
        self.model_key = key
        self.approved = []
        self.closed = False

    async def preflight(self):
        return {}

    def approve(self, documents, queries):
        self.approved.append(len(documents))

    async def close(self):
        self.closed = True


class FakeModel:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


def result(status="accepted", final="accepted"):
    return WorkflowResult(
        run_id="9" * 32,
        status=status,
        provider="openai",
        model="gpt-6.2-sol",
        final_verdict=final,
        final_speedup=1.9 if final == "accepted" else None,
        attempts=[
            Attempt(patch_digest="d" * 64, hypothesis_id="h", verdict="accepted", reason="ok")
        ],
        report_artifact="result.json",
        llm_usage=[{"input": 10, "output": 5}],
    )


class Harness:
    def __init__(self, tmp_path, **overrides):
        settings = tmp_path / ".env.local"
        settings.write_text(
            "SUPERLINKED_API_KEY=k-sie-test-value\nOPENAI_API_KEY=k-openai-test\n"
            "GOOGLE_CLOUD_PROJECT=demo-project\n"
        )
        self.paths = resolve_paths(tmp_path)
        self.calls = []
        self.index = FakeIndex()
        self.search = FakeSearch()
        self.model = FakeModel()
        self.outcome = result()
        self.states = {
            p: {
                "original_present": True,
                "original_image_id": IMAGE,
                "prepared_key": k,
                "prepared_present": True,
            }
            for p, k in PREPARED.items()
        }
        self.sie = dict(SIE)
        self.llm = 1.2588
        self.metadata_value = dict(METADATA)
        rt = live.LiveRuntime(
            paths=self.paths,
            image_status=self.image_status,
            metadata=self.metadata,
            snapshot=self.snapshot,
            build_index=self.build,
            open_index=lambda config, index_id: self.index,
            make_search=self.make_search,
            make_model=self.make_model,
            run_optimization=self.run,
            sie_budget=lambda path: dict(self.sie),
            llm_exposure=lambda path: self.llm,
        )
        for name, value in overrides.items():
            setattr(rt, name, value)
        self.rt = rt

    async def image_status(self, spec, purpose, config):
        self.calls.append(("image", purpose))
        return self.states[purpose]

    async def metadata(self, paths):
        self.calls.append(("metadata",))
        return self.metadata_value

    async def snapshot(self, spec, config):
        self.calls.append(("snapshot",))
        return SimpleNamespace(id="f" * 64, files=[1, 2])

    async def build(self, spec, config, snapshot):
        self.calls.append(("build_index",))
        return self.index

    def make_search(self, index, paths, auth):
        self.calls.append(("make_search",))
        return self.search

    def make_model(self, auth, paths):
        self.calls.append(("make_model", auth.provider))
        return self.model

    async def run(self, spec, index, model, search, auth):
        self.calls.append(("run",))
        return self.outcome

    def main(self, argv):
        return app.main(argv, live=self.rt)

    def prepare(self, capsys, provider="openai"):
        code = self.main(["optimize", "--task", TASK, "--live", "--provider", provider, "--json"])
        line = json.loads(capsys.readouterr().out.splitlines()[-1])
        return code, line["result"]

    def approve(self, manifest, **changes):
        data = json.loads(Path(manifest).read_text())
        data.update(authorization_status="approved", **changes)
        Path(manifest).write_text(json.dumps(data))

    def execute(self, capsys, manifest):
        code = self.main(
            ["optimize", "--task", TASK, "--live", "--approval", str(manifest), "--json"]
        )
        lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]
        return code, lines

    def paid(self):
        return [c for c in self.calls if c[0] in {"make_model", "run"}]


def prepared(tmp_path, capsys, **overrides):
    harness = Harness(tmp_path, **overrides)
    code, payload = harness.prepare(capsys)
    assert code == ExitCode.REFUSED, payload
    return harness, Path(payload["approval_request"]["manifest"])


# Phase B: strict cache-only indexing on a real Store

SOURCE = "def one(x):\n    return x + 1\n\n\nclass Two:\n    def three(self):\n        return 3\n"


def snapshot_for():
    from perfpilot.retrieval.snapshot import policy_for, snapshot_identity
    from perfpilot.schemas.benchmarking import BenchmarkSpec
    from perfpilot.schemas.execution import EnvironmentConfig
    from perfpilot.schemas.retrieval import SourceFile, SourceSnapshot

    spec = BenchmarkSpec(
        benchmark_id="fixture",
        repository="fixture",
        revision="one",
        environment=EnvironmentConfig(image="fixture", repository_dir="/testbed"),
        workload_source="def workload(): pass\n",
        test_commands=[["tests/test.py"]],
    )
    snapshot = SourceSnapshot(
        id="0" * 64,
        benchmark_id="fixture",
        repository="fixture",
        revision="one",
        original_image_id="sha256:original",
        prepared_image_id="sha256:prepared",
        workload_sha256=hashlib.sha256(spec.workload_source.encode()).hexdigest(),
        policy=policy_for(spec),
        source_roots=["src"],
        source_excludes=RetrievalConfig().source_excludes,
        files=[
            SourceFile(
                path="src/code.py",
                content=SOURCE,
                sha256=hashlib.sha256(SOURCE.encode()).hexdigest(),
                byte_count=len(SOURCE.encode()),
                lines=len(SOURCE.splitlines()),
                editable=True,
            )
        ],
        skipped=[],
    )
    snapshot.id = snapshot_identity(snapshot)
    return snapshot


def real_index(tmp_path, cached_count):
    store = Store(tmp_path / "store")
    config = RetrievalConfig(storage_dir=tmp_path / "store")
    from perfpilot.retrieval.chunking import chunk_snapshot

    snapshot = snapshot_for()
    chunks, _ = chunk_snapshot(snapshot, config)
    manifest = IndexManifest(id="i" * 64, snapshot_id=snapshot.id, chunks=len(chunks), skipped=[])
    store.save_index(snapshot, manifest, chunks)
    vectors = [
        (c.id, digest([MODEL_KEY, c.representation()]), np.array([1, 2, 3, 4], dtype=np.float32))
        for c in chunks[:cached_count]
    ]
    if vectors:
        store.save_vectors("other-index", vectors, MODEL_KEY, 4)
    return RetrievalIndex(store, "i" * 64, config), store, chunks


async def test_cache_only_links_exact_matches_and_reports_coverage(tmp_path):
    index, store, chunks = real_index(tmp_path, cached_count=999)
    coverage = index.cache_coverage(MODEL_KEY, 4)
    assert coverage == {
        "chunks": len(chunks),
        "cache_hits": len(chunks),
        "cache_misses": 0,
        "conservative_input_tokens": 0,
    }
    before = store.budget()
    manifest = await index.link_from_cache(MODEL_KEY, 4)
    assert manifest.state == "ready" and manifest.embedded == len(chunks)
    assert manifest.model_key == MODEL_KEY
    assert store.budget() == before  # no reservation, request or token was recorded


async def test_cache_only_fails_closed_on_any_miss_without_changing_the_index(tmp_path):
    index, store, chunks = real_index(tmp_path, cached_count=1)
    with pytest.raises(CacheMiss) as raised:
        await index.link_from_cache(MODEL_KEY, 4)
    assert raised.value.missing == len(chunks) - 1
    manifest = store.manifest(index.id)
    assert manifest.state != "ready" and manifest.model_key is None
    assert store.linked(index.id) == set()


async def test_cache_identity_requires_the_exact_model_key(tmp_path):
    index, _, chunks = real_index(tmp_path, cached_count=999)
    assert index.cache_coverage("b" * 64, 4)["cache_misses"] == len(chunks)


def test_model_contract_matches_preflight_derivation():
    models = [
        {
            "name": "Qwen/Qwen3-Embedding-4B",
            "dims": {"dense": 2560},
            "outputs": ["dense"],
            "revision": "r1",
            "max_sequence_length": 32768,
        },
        {
            "name": "Qwen/Qwen3-Reranker-4B",
            "outputs": ["score"],
            "revision": "r2",
            "max_sequence_length": 32768,
        },
    ]
    _, key = model_contract(models, InferenceConfig(), "https://api.superlinked.com")
    models[0]["revision"] = "r3"
    _, changed = model_contract(models, InferenceConfig(), "https://api.superlinked.com")
    assert key != changed and len(key) == 64


# Phase A/C: preflight writes a pending manifest and never pays


def test_preflight_writes_pending_manifest_without_paid_clients(tmp_path, capsys):
    harness, manifest = prepared(tmp_path, capsys)
    auth = LiveAuthorization.model_validate_json(manifest.read_text())
    assert auth.authorization_status == "pending_operator_approval"
    assert auth.provider == "openai" and auth.model == "gpt-6.2-sol"
    assert auth.index_id == "e" * 64 and auth.sie_model_key == MODEL_KEY
    assert auth.prepared_images == {"verify": PREPARED["verify"], "profile": PREPARED["profile"]}
    assert auth.expected_new_embeddings == 0 and harness.index.linked
    assert harness.paid() == [] and ("make_search",) not in harness.calls
    assert "k-openai-test" not in manifest.read_text() and "k-sie-test" not in manifest.read_text()


def test_preflight_refuses_unexpected_cache_misses(tmp_path, capsys):
    harness = Harness(tmp_path)
    harness.index = FakeIndex(n=3, cached={0, 1})
    code, payload = harness.prepare(capsys)
    assert code == ExitCode.REFUSED
    assert "no cached embedding" in payload["error"]
    assert not (tmp_path / "artifacts/cli/authorizations").exists() or not list(
        (tmp_path / "artifacts/cli/authorizations").glob("*.json")
    )
    assert harness.paid() == []


@pytest.mark.parametrize("purpose", ["verify", "profile", "snapshot"])
def test_preflight_refuses_missing_prepared_images(tmp_path, capsys, purpose):
    harness = Harness(tmp_path)
    harness.states[purpose] = {**harness.states[purpose], "prepared_present": False}
    code, payload = harness.prepare(capsys)
    assert code == ExitCode.REFUSED and purpose in payload["error"]
    assert ("snapshot",) not in harness.calls and harness.paid() == []


def test_preflight_requires_credentials_and_the_approved_task(tmp_path, capsys):
    harness = Harness(tmp_path)
    (tmp_path / ".env.local").write_text("")
    code, payload = harness.prepare(capsys)
    assert code == ExitCode.REFUSED and "SUPERLINKED_API_KEY" in payload["error"]
    code = harness.main(["optimize", "--task", "sympy__sympy-26710", "--live", "--json"])
    assert code == ExitCode.REFUSED
    assert harness.calls == []


# Phase C/E: authorized dispatch and every refusal before payment


def test_approved_manifest_dispatches_once_and_reports_accounting(tmp_path, capsys):
    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest)
    harness.calls.clear()
    code, lines = harness.execute(capsys, manifest)
    payload = lines[-1]["result"]
    assert code == ExitCode.OK
    assert harness.paid() == [("make_model", "openai"), ("run",)]
    assert harness.search.approved == [3] and harness.search.closed and harness.model.closed
    assert payload["model_responses"] == "live" and payload["authorization_id"]
    assert payload["findings_authority"] == "model_generated_host_validated_references"
    assert "accounting" in payload and payload["accounting"]["llm_usage"]
    notices = [x["message"] for x in lines if x["type"] == "notice"]
    assert any("LIVE AUTONOMOUS RUN" in n for n in notices)
    consumed = tmp_path / "artifacts/cli/authorizations"
    assert len(list(consumed.glob("*.consumed.json"))) == 1
    assert len(list(consumed.glob("*.outcome.json"))) == 1


def test_consumed_authorization_cannot_be_reused(tmp_path, capsys):
    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest)
    assert harness.execute(capsys, manifest)[0] == ExitCode.OK
    harness.calls.clear()
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED and "already consumed" in lines[-1]["result"]["error"]
    assert harness.paid() == []


def test_concurrent_consumption_has_exactly_one_winner(tmp_path):
    path = tmp_path / "auth.consumed.json"

    async def attempt():
        await asyncio.sleep(0)
        try:
            consume_once(path, {"n": 1})
            return True
        except FileExistsError:
            return False

    async def race():
        return await asyncio.gather(*[asyncio.to_thread(asyncio.run, attempt()) for _ in range(8)])

    outcomes = asyncio.run(race())
    assert sorted(outcomes) == [False] * 7 + [True]


def test_pending_manifest_is_refused(tmp_path, capsys):
    harness, manifest = prepared(tmp_path, capsys)
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED and "not approved" in lines[-1]["result"]["error"]
    assert harness.paid() == []


def test_missing_and_malformed_manifests_are_refused(tmp_path, capsys):
    harness = Harness(tmp_path)
    code, lines = harness.execute(capsys, tmp_path / "absent.json")
    assert (
        code == ExitCode.REFUSED
        and "Invalid authorization manifest" in lines[-1]["result"]["error"]
    )
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"kind": "perfpilot_live_authorization", "task": TASK}))
    assert harness.execute(capsys, bad)[0] == ExitCode.REFUSED
    assert harness.paid() == []


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda h: h.states["verify"].update(prepared_present=False), "prepared image is absent"),
        (lambda h: h.states["profile"].update(prepared_key="9" * 64), "prepared image identity"),
        (
            lambda h: h.states["verify"].update(original_image_id="sha256:" + "8" * 64),
            "original image",
        ),
        (lambda h: setattr(h.index, "id", "0" * 64), "index or snapshot identity"),
        (lambda h: setattr(h.index.manifest, "state", "resumable"), "not completely embedded"),
        (lambda h: h.index.chunks[0].__setattr__("text", "changed"), "representations changed"),
        (lambda h: h.metadata_value.update(model_key="c" * 64), "SIE model contract changed"),
        (lambda h: h.metadata_value.update(reranking_revision="x"), "reranker revision"),
        (lambda h: h.sie.update(settled_plus_reserved_usd=19.9), "SIE spend"),
        (lambda h: h.sie.update(conservative_input_tokens=499_000_000), "SIE token"),
        (lambda h: setattr(h, "llm", 18.5), "LLM run reservation"),
    ],
)
def test_changed_prerequisites_refuse_before_payment(tmp_path, capsys, mutate, reason):
    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest)
    mutate(harness)
    harness.calls.clear()
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED, lines[-1]
    assert reason in lines[-1]["result"]["error"]
    assert harness.paid() == []
    assert not list((tmp_path / "artifacts/cli/authorizations").glob("*.consumed.json"))


def test_unexpected_cache_miss_at_dispatch_is_refused(tmp_path, capsys):
    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest)
    harness.index.cached = {0}
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED and "not cached" in lines[-1]["result"]["error"]
    assert harness.paid() == []


def test_operator_edits_to_identity_fields_are_refused(tmp_path, capsys):
    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest, revision="0" * 40, task=TASK)
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED and "revision changed" in lines[-1]["result"]["error"]


def test_manifest_limits_cannot_exceed_hard_ceilings(tmp_path, capsys):
    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest, llm_run_usd=50)
    code, lines = harness.execute(capsys, manifest)
    assert (
        code == ExitCode.REFUSED
        and "Invalid authorization manifest" in lines[-1]["result"]["error"]
    )


def test_sie_contract_change_after_checks_refuses_without_consuming(tmp_path, capsys):
    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest)
    harness.search = FakeSearch(key="d" * 64)
    code, lines = harness.execute(capsys, manifest)
    assert code == ExitCode.REFUSED and "SIE model contract changed" in lines[-1]["result"]["error"]
    assert harness.paid() == [] and harness.search.closed
    assert not list((tmp_path / "artifacts/cli/authorizations").glob("*.consumed.json"))


def test_provider_construction_failure_does_not_consume(tmp_path, capsys):
    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest)

    def broken(auth, paths):
        raise RuntimeError("provider client unavailable")

    harness.rt.make_model = broken
    code, _ = harness.execute(capsys, manifest)
    assert code == ExitCode.INTERNAL_ERROR
    assert not list((tmp_path / "artifacts/cli/authorizations").glob("*.consumed.json"))
    assert harness.search.closed


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (result("final_verification_failed", "inconclusive"), ExitCode.INCONCLUSIVE),
        (result("candidate_budget", None), ExitCode.NOT_ACCEPTED),
        (
            result("RuntimeError", None).model_copy(update={"error_type": "RuntimeError"}),
            ExitCode.INFRASTRUCTURE,
        ),
    ],
)
def test_live_outcomes_and_provider_failures_are_reported_honestly(
    tmp_path, capsys, outcome, expected
):
    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest)
    harness.outcome = outcome
    code, lines = harness.execute(capsys, manifest)
    assert code == expected
    assert lines[-1]["result"]["status"] == outcome.status
    assert harness.model.closed and harness.search.closed


def test_cancellation_and_repeated_interrupts_close_clients(tmp_path, capsys):
    import os
    import signal

    harness, manifest = prepared(tmp_path, capsys)
    harness.approve(manifest)

    cleaned = []

    async def interrupted(spec, index, model, search, auth):
        loop = asyncio.get_running_loop()
        loop.call_later(0.05, os.kill, os.getpid(), signal.SIGINT)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            for delay in (0.05, 0.1):
                loop.call_later(delay, os.kill, os.getpid(), signal.SIGINT)
            cleanup = asyncio.ensure_future(asyncio.sleep(0.3))
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    continue
            cleaned.append(True)
            raise

    harness.rt.run_optimization = interrupted
    previous = signal.getsignal(signal.SIGINT)
    try:
        code, lines = harness.execute(capsys, manifest)
    finally:
        signal.signal(signal.SIGINT, previous)
    assert code == ExitCode.INTERRUPTED
    assert "3 interrupt(s)" in lines[-1]["result"]["error"] and cleaned == [True]
    assert harness.model.closed and harness.search.closed
    assert len(list((tmp_path / "artifacts/cli/authorizations").glob("*.consumed.json"))) == 1


def test_check_authorization_reports_every_failure_at_once(tmp_path):
    spec = build_spec(TASK, tmp_path)
    auth = LiveAuthorization(
        authorization_id="1" * 32,
        authorization_status="pending_operator_approval",
        task=TASK,
        repository=spec.repository,
        revision="0" * 40,
        workload_sha256="0" * 64,
        original_image_id=IMAGE,
        prepared_images={"verify": "2" * 64, "profile": "3" * 64},
        snapshot_id="f" * 64,
        index_id="e" * 64,
        chunks=3,
        representation_hashes_sha256="0" * 64,
        sie_model_key=MODEL_KEY,
        embedding_model="e",
        embedding_revision="r",
        reranking_model="m",
        reranking_revision="r",
        provider="openai",
        model="gpt-6.2-sol",
        llm_run_usd=2,
        llm_cumulative_usd=20,
        sie_cumulative_usd=5,
        sie_token_limit=100_000_000,
        sie_request_limit=3000,
        artifact_root=str(tmp_path),
        prepared_at="now",
    )
    failures = check_authorization(
        auth,
        task=TASK,
        spec=spec,
        image_status={},
        index=None,
        representation_hash="",
        sie_model={},
        sie_budget=SIE,
        llm_exposure_usd=0,
        artifact_root=tmp_path,
    )
    assert len(failures) >= 8
    assert retrieval_reservation(12) == (6_082_560, pytest.approx(0.25862880))


def test_representation_aggregate_matches_the_historical_script_formula():
    texts = ["b", "a", "c"]
    legacy = hashlib.sha256(
        "".join(sorted(hashlib.sha256(t.encode()).hexdigest() for t in texts)).encode()
    ).hexdigest()
    assert representation_aggregate(texts) == legacy


def test_llm_exposure_reads_the_ledger_without_writing(tmp_path):
    from perfpilot.evaluation.authorization import llm_exposure

    ledger = tmp_path / "ledger.sqlite"
    db = sqlite3.connect(ledger)
    db.execute("CREATE TABLE attempts(id TEXT, run TEXT, reserved REAL, settled REAL)")
    db.executemany(
        "INSERT INTO attempts VALUES(?,?,?,?)", [("a", "r", 0.5, 0.1), ("b", "r", 0.3, None)]
    )
    db.commit()
    db.close()
    before = ledger.read_bytes()
    assert llm_exposure(ledger) == pytest.approx(0.4)
    assert ledger.read_bytes() == before
    assert llm_exposure(tmp_path / "absent.sqlite") == 0


# Existing behaviour is preserved


def test_offline_and_replay_paths_are_unchanged(tmp_path, capsys):
    harness = Harness(tmp_path)
    code = app.main(["optimize", "--task", TASK, "--json"])
    assert (
        code == ExitCode.REFUSED
        and "scripted responses"
        in json.loads(capsys.readouterr().out.splitlines()[-1])["result"]["error"]
    )
    assert app.main(["replay", "--task", TASK, "--instant", "--json"]) == 0
    capsys.readouterr()
    assert harness.calls == []
    with pytest.raises(SystemExit):
        app.main(["optimize", "--task", TASK, "--approval", "x.json", "--provider", "nope"])


def test_approval_without_live_is_a_usage_error(tmp_path, capsys):
    assert (
        app.main(["optimize", "--task", TASK, "--approval", "x.json", "--json"]) == ExitCode.USAGE
    )
    capsys.readouterr()


def test_live_render_tags_model_events_as_live():
    out = io.StringIO()
    reporter = Reporter("plain", out=out, model_tag="LIVE")
    with reporter:
        reporter.observe("j", {"event": "candidate", "hypothesis": "h1"})
        reporter.observe("j", {"event": "verification", "verdict": "accepted"})
    text = out.getvalue()
    assert "LIVE     candidate patch proposed" in text and "HOST     ■ verification" in text


# The permanent unit-test guard (tests/unit/conftest.py)


def test_guard_blocks_provider_network_access():
    import socket

    from conftest import RealAccessBlocked

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        with pytest.raises(RealAccessBlocked):
            sock.connect(("api.openai.com", 443))
        with pytest.raises(RealAccessBlocked):
            sock.connect(("203.0.113.10", 443))


def test_guard_blocks_the_docker_daemon_socket():
    import socket

    from conftest import RealAccessBlocked

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        with pytest.raises(RealAccessBlocked):
            sock.connect("/var/run/docker.sock")


def test_guard_blocks_live_dispatch_against_the_repository(capsys):
    code = app.main(["optimize", "--task", TASK, "--live", "--json"])
    payload = json.loads(capsys.readouterr().out.splitlines()[-1])["result"]
    assert code == ExitCode.INTERNAL_ERROR
    assert "may not dispatch live runs" in payload["error"]
