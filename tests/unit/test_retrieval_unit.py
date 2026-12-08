import ast
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from sie_sdk import SIEAsyncClient

from perfpilot.execution import container_helper
from perfpilot.retrieval.chunking import chunk_snapshot, line_starts, lookup, source_lines
from perfpilot.retrieval.engine import RetrievalIndex, build_index, profile_plan
from perfpilot.retrieval.search import BM25, fuse, tokens
from perfpilot.retrieval.sie import BudgetedClient, RequestScope, _scope, validate_scores
from perfpilot.retrieval.snapshot import digest, policy_for, snapshot_identity, validate_files
from perfpilot.retrieval.snapshot_runner import collect
from perfpilot.retrieval.storage import Store, normalize
from perfpilot.schemas.benchmarking import BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig
from perfpilot.schemas.retrieval import RetrievalConfig, SourceFile, SourceSnapshot

SOURCE = '''import math
class Thing:
    """Container with readable parent context."""
    @staticmethod
    def same(value):
        """Compute a square root."""
        return math.sqrt(value)

def outer(items):
    def nested(x):
        return x + 1
    return [nested(x) for x in items]

async def same(value):
    return value
'''


def spec_for(tmp_path):
    return BenchmarkSpec(
        benchmark_id="fixture",
        repository="fixture",
        revision="one",
        environment=EnvironmentConfig(image="fixture", repository_dir="/testbed"),
        workload_source="def workload(): pass\n",
        test_commands=[["tests/test.py"]],
    )


def snapshot_for(tmp_path, source=SOURCE):
    spec = spec_for(tmp_path)
    f = SourceFile(
        path="src/code.py",
        content=source,
        sha256=hashlib.sha256(source.encode()).hexdigest(),
        byte_count=len(source.encode()),
        lines=len(source.splitlines()),
        editable=True,
    )
    snapshot = SourceSnapshot(
        id=digest(source),
        benchmark_id="fixture",
        repository="fixture",
        revision="one",
        original_image_id="sha256:original",
        prepared_image_id="sha256:prepared",
        workload_sha256=hashlib.sha256(spec.workload_source.encode()).hexdigest(),
        policy=policy_for(spec),
        source_roots=["src"],
        source_excludes=RetrievalConfig().source_excludes,
        files=[f],
        skipped=[],
    )
    snapshot.id = snapshot_identity(snapshot)
    return snapshot


class FakeProvider:
    dimension = 4
    model_key = "fake-v1"
    embedding_model = "fake-embedding"
    reranking_model = "fake-reranker"
    calls = 0
    fail = False
    score_fail = False

    def cache_key(self, text):
        return digest([self.model_key, text])

    async def encode(self, items, query=False):
        self.calls += 1
        if self.fail:
            raise TimeoutError("fake timeout")
        return {key: normalize([1, 2, 3, len(text) % 11 + 1], 4) for key, text in items}

    async def query(self, text):
        return (await self.encode([("query", text)]))["query"]

    async def score(self, query, items):
        if self.score_fail:
            raise TimeoutError("fake score timeout")
        return {key: float(n) for n, (key, _) in enumerate(items)}


def test_runtime_metrics_survive_shared_definition(tmp_path, monkeypatch):
    import perfpilot.retrieval.engine as engine

    chunks, _ = chunk_snapshot(snapshot_for(tmp_path), RetrievalConfig())
    enclosing = next(c for c in chunks if c.qualified_name == "outer")
    monkeypatch.setattr(engine, "validate_profile", lambda *_: None)

    def function(identifier, name, line, seconds):
        identity = SimpleNamespace(
            id=identifier, name=name, line=line, repository_path="src/code.py"
        )
        return SimpleNamespace(
            identity=identity,
            total_calls=10,
            self_seconds=seconds,
            cumulative_seconds=seconds * 2,
        )

    report = SimpleNamespace(
        functions=[function("outer", "outer", 10, 1.5), function("nested", "nested", 11, 0.4)],
        rankings={"self": ["outer", "nested"]},
        edges=[],
    )
    profile = SimpleNamespace(report=report)
    index = SimpleNamespace(
        config=RetrievalConfig(),
        snapshot=snapshot_for(tmp_path),
        lookup=lambda **kwargs: [enclosing],
    )
    plan = profile_plan(index, spec_for(tmp_path), profile)
    assert len(plan["anchors"]) == 1
    assert {x["function_id"]: x["self_seconds"] for x in plan["anchors"][0]["runtime"]} == {
        "outer": 1.5,
        "nested": 0.4,
    }


def test_chunk_id_spans_names_and_lookup(tmp_path):
    snap = snapshot_for(tmp_path)
    cfg = RetrievalConfig()
    chunks, skips = chunk_snapshot(snap, cfg)
    assert not skips
    assert [c.id for c in chunks] == [c.id for c in chunk_snapshot(snap, cfg)[0]]
    same = lookup(chunks, symbol="same")
    assert {c.qualified_name for c in same} == {"Thing.same", "same"}
    method = lookup(chunks, symbol="src.code.Thing.same")[0]
    assert method.start_line == 4 and "@staticmethod" in method.source
    assert "Container with readable parent context" in method.context
    assert method.editable and method.parent == "Thing"
    assert lookup(chunks, path="src/code.py", line=12)[0].qualified_name == "outer"
    assert lookup(chunks, path="src/code.py", line=11)[0].qualified_name == "outer.nested"
    assert lookup(chunks, chunk_id=method.id) == [method]
    assert not lookup(chunks, symbol="absent")
    assert "def same" not in lookup(chunks, symbol="Thing")[0].source


def test_large_unicode_windows_and_syntax_errors(tmp_path):
    snap = snapshot_for(tmp_path, 'def huge():\n    """' + ("é" * 5000) + '"""\n    return 1\n')
    chunks, _ = chunk_snapshot(snap, RetrievalConfig(chunk_bytes=256))
    assert len(chunks) > 20 and len({c.definition_id for c in chunks}) == 1
    assert all(len(c.source.encode()) <= 256 for c in chunks)
    assert all(c.source == snap.files[0].content[c.start_offset : c.end_offset] for c in chunks)
    bad = snapshot_for(tmp_path, "def broken(:\n")
    assert chunk_snapshot(bad, RetrievalConfig())[1][0]["reason"] == "SyntaxError"


@pytest.mark.parametrize(
    "source",
    [
        "import os\n\x0c\ndef alpha():\n    return 1\n\x0c\ndef beta():\n    return 2\n",
        's = "a\u2028b\x1cc\x85"\ndef alpha():\n    return 1\ndef beta():\n    return 2\n',
        "import os\r\n\r\ndef alpha():\r\n    return 1\r\n\r\ndef beta():\r\n    return 2\r\n",
        "import os\r\rdef alpha():\r    return 1\r\rdef beta():\r    return 2",
    ],
)
def test_chunk_lines_follow_ast_line_breaks(tmp_path, source):
    snap = snapshot_for(tmp_path, source)
    chunks, _ = chunk_snapshot(snap, RetrievalConfig())
    tree = {n.name: n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
    for name in ("alpha", "beta"):
        (chunk,) = [c for c in chunks if c.qualified_name == name]
        assert chunk.source.startswith(f"def {name}():") and chunk.source.rstrip().endswith(
            "return 1" if name == "alpha" else "return 2"
        )
        assert chunk.start_line == chunk.definition_start == tree[name].lineno
        assert chunk.end_line == tree[name].end_lineno
        assert chunk.source == source[chunk.start_offset : chunk.end_offset]


@pytest.mark.parametrize("source", [SOURCE, SOURCE.replace("\n", "\r\n"), "x = 1", ""])
def test_source_lines_match_splitlines_for_standard_line_ends(source):
    assert source_lines(source) == source.splitlines(keepends=True)
    assert line_starts(source)[-1] == len(source)


@pytest.mark.parametrize(
    "source",
    [
        "import os\n\x0c\ndef alpha():\n    return 1\n\x0c\ndef beta():\n    return 2\n",
        "import os\r\rdef alpha():\r    return 1\r\rdef beta():\r    return 2",
    ],
)
async def test_context_span_lines_follow_ast_line_breaks(tmp_path, monkeypatch, source):
    import perfpilot.retrieval.engine as engine

    cfg = RetrievalConfig(storage_dir=tmp_path / "store")
    index = await build_index(spec_for(tmp_path), cfg, snapshot=snapshot_for(tmp_path, source))
    (beta,) = index.lookup(symbol="beta")
    plan = {
        "queries": [],
        "exclude": set(),
        "anchors": [{"chunk": beta, "reason": "test", "runtime": []}],
        "relationships": [],
        "mappings": [],
    }
    monkeypatch.setattr(engine, "profile_plan", lambda *_: plan)
    profile = SimpleNamespace(profile_id="profile")
    context = await engine.build_context(index, spec_for(tmp_path), profile)
    (span,) = context.anchors[0]["spans"]
    assert (span["start_line"], span["end_line"]) == (6, 7)
    assert span["source"].startswith("def beta():")
    index.store.close()


@pytest.mark.parametrize(
    "source",
    [
        "class Meta: ordering = ['x']\n\ndef f():\n    return 1\n",
        "class Meta: x = 1; y: int = 2\n",
        "class Meta:\n    x = 1; y = 2\n    z = 3\n",
    ],
)
async def test_same_line_class_attributes_have_unique_stored_chunks(tmp_path, source):
    snap = snapshot_for(tmp_path, source)
    chunks, _ = chunk_snapshot(snap, RetrievalConfig())
    assert len({c.id for c in chunks}) == len(chunks)
    assert len({(c.definition_id, c.start_offset, c.end_offset) for c in chunks}) == len(chunks)
    meta = [c for c in chunks if c.qualified_name == "Meta"]
    assert any(c.kind == "class" for c in meta)
    if source.startswith("class Meta:\n"):
        assert [c.start_line for c in meta if c.kind == "class_attributes"] == [2, 3]
    else:
        assert [c.kind for c in meta] == ["class"]
    cfg = RetrievalConfig(storage_dir=tmp_path / "store")
    index = await build_index(spec_for(tmp_path), cfg, snapshot=snap)
    reopened = RetrievalIndex(index.store, index.id, cfg)
    assert len(reopened.chunks) == index.store.manifest(index.id).chunks == len(chunks)
    index.store.close()


def test_duplicate_chunk_ids_fail_closed(tmp_path, monkeypatch):
    import perfpilot.retrieval.chunking as chunking

    monkeypatch.setattr(chunking, "digest", lambda _: "same")
    with pytest.raises(ValueError, match="Duplicate chunk identity"):
        chunk_snapshot(snapshot_for(tmp_path), RetrievalConfig())


def test_definitions_inside_match_cases_are_chunked(tmp_path):
    source = (
        "def outer(x):\n    match x:\n        case 1:\n            def inner():\n"
        "                return 1\n            return inner\n        case _:\n"
        "            class Other:\n                pass\n"
    )
    chunks, _ = chunk_snapshot(snapshot_for(tmp_path, source), RetrievalConfig())
    names = {c.qualified_name for c in chunks}
    assert {"outer", "outer.inner", "outer.Other"} <= names
    inner = lookup(chunks, symbol="outer.inner")[0]
    assert inner.source.lstrip().startswith("def inner():") and inner.start_line == 4


@pytest.mark.parametrize("path", ["../x", "/src", "a/../../b", "a\\b", "x\x00"])
def test_source_roots_validation(path):
    with pytest.raises(ValueError):
        RetrievalConfig(source_roots=[path])


def test_export_policy_and_no_execution(tmp_path):
    root = tmp_path / "repo"
    (root / "src/tests").mkdir(parents=True)
    (root / "src/code.py").write_text('raise RuntimeError("must not execute")\n')
    (root / "src/tests/test_secret.py").write_text("SECRET = 3\n")
    (root / "src/linked.py").symlink_to("/etc/passwd")
    (root / "src/.env.py").write_text("SECRET = 4\n")
    (root / "src/cache.py").write_text("x=1\n")
    (root / "src/hard.py").hardlink_to(root / "src/cache.py")
    cfg = RetrievalConfig()
    settings = cfg.model_dump()
    settings["policy"] = policy_for(spec_for(tmp_path))
    result = collect(str(root), settings, container_helper)
    assert [f["path"] for f in result["files"]] == ["src/code.py"]
    raw = json.dumps(result)
    validate_files(raw, spec_for(tmp_path), cfg)
    result["files"][0]["editable"] = False
    with pytest.raises(ValueError):
        validate_files(json.dumps(result), spec_for(tmp_path), cfg)
    settings["max_source_bytes"] = 1
    with pytest.raises(ValueError):
        collect(str(root), settings, container_helper)


def test_bm25_identifiers_exclusion_and_ties(tmp_path):
    assert {"get_value", "get", "value", "matrixbase", "matrix", "base"} <= set(
        tokens("get_value MatrixBase")
    )
    chunks, _ = chunk_snapshot(snapshot_for(tmp_path), RetrievalConfig())
    bm = BM25(chunks, RetrievalConfig())
    first = bm.search("square root", set(), 10)
    assert first[0].chunk.name == "same"
    assert not bm.search("square root", {h.chunk.definition_id for h in first}, 10)
    assert [h.chunk.id for h in first] == [h.chunk.id for h in bm.search("square root", set(), 10)]
    dense = [first[0].model_copy(update={"lexical_rank": None, "dense_rank": 1})]
    fused = fuse(first, dense, 60)
    assert fused[0].fusion_score == pytest.approx(2 / 61)
    assert len({h.chunk.definition_id for h in fused}) == len(fused)


@pytest.mark.parametrize("value", [[0, 0], [float("nan"), 1], [float("inf"), 1], [1], [[1, 2]]])
def test_invalid_vectors(value):
    with pytest.raises(ValueError):
        normalize(value, 2)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "rank", "nan", "order", "model"])
def test_score_validation(mutation):
    r = {
        "model": "model",
        "scores": [
            {"item_id": "a", "rank": 0, "score": 2.0},
            {"item_id": "b", "rank": 1, "score": 1.0},
        ],
    }
    assert validate_scores(r, ["a", "b"], "model") == {"a": 2.0, "b": 1.0}
    if mutation == "missing":
        r["scores"].pop()
    elif mutation == "duplicate":
        r["scores"][1]["item_id"] = "a"
    elif mutation == "rank":
        r["scores"][1]["rank"] = 0
    elif mutation == "nan":
        r["scores"][1]["score"] = float("nan")
    elif mutation == "order":
        r["scores"][1]["score"] = 3
    else:
        r["model"] = "other"
    with pytest.raises(ValueError):
        validate_scores(r, ["a", "b"], "model")


def test_storage_budget_reservations_and_unsafe_files(tmp_path):
    store = Store(tmp_path / "db")
    i = store.reserve("encode", "m", 2, 100, 5, 3, 1000)
    assert store.budget()["settled_usd"] == 0 and store.budget()["settled_plus_reserved_usd"] == 2
    store.settle(i, None, "ambiguous", {})
    with pytest.raises(ValueError):
        store.reserve("encode", "m", 4, 100, 5, 3, 1000)
    store.close()
    store = Store(tmp_path / "db")
    assert store.budget()["unknown_charges"] == 1
    store.settle(i, 0.1, "settled", {})
    assert store.budget()["settled_usd"] == 0.1
    (store.root / "index.sqlite-wal").write_bytes(b"x" * 100)
    assert store.size() > 100
    with pytest.raises(ValueError):
        store.check_space(store.limit)
    store.close()
    (tmp_path / "unsafe").mkdir()
    (tmp_path / "unsafe/index.sqlite").symlink_to(tmp_path / "target")
    with pytest.raises(ValueError):
        Store(tmp_path / "unsafe")


async def test_resume_cache_and_search_degraded_modes(tmp_path):
    cfg = RetrievalConfig(storage_dir=tmp_path / "store", batch_size=2)
    index = await build_index(spec_for(tmp_path), cfg, snapshot=snapshot_for(tmp_path))
    p = FakeProvider()
    m = await index.embed(p, index.chunks[:2])
    assert m.state == "resumable" and m.embedded == 2
    r = await index.search("square root", p)
    assert r.status == "lexical_fallback"
    p.fail = True
    m = await index.embed(p)
    assert m.state == "resumable" and m.embedded == 2
    p.fail = False
    m = await index.embed(p)
    assert m.state == "ready"
    before = p.calls
    await index.embed(p)
    assert p.calls == before
    r = await index.search("square root", p, limit=10)
    assert r.status == "complete"
    p.score_fail = True
    r = await index.search("square root", p)
    assert r.status == "hybrid_degraded"
    p.fail = True
    r = await index.search("square root", p)
    assert r.status == "lexical_fallback"
    p.model_key = "other"
    with pytest.raises(ValueError):
        await index.embed(p)
    index.store.close()


async def test_source_index_refreshes_compatible_workload_provenance(tmp_path):
    cfg = RetrievalConfig(storage_dir=tmp_path / "store")
    first = spec_for(tmp_path)
    snapshot = snapshot_for(tmp_path)
    index = await build_index(first, cfg, snapshot=snapshot)
    index.store.close()
    changed = spec_for(tmp_path)
    changed.workload_source = "def workload(): return 2\n"
    updated = snapshot.model_copy(deep=True)
    updated.workload_sha256 = hashlib.sha256(changed.workload_source.encode()).hexdigest()
    again = await build_index(changed, cfg, snapshot=updated)
    assert again.id == index.id
    assert again.snapshot.workload_sha256 == updated.workload_sha256
    again.store.close()


async def test_sdk_transport_budget_contract(tmp_path, monkeypatch):
    store = Store(tmp_path / "db")
    calls = []

    async def post(self, url, **kwargs):
        calls.append(url)
        return SimpleNamespace(
            status_code=200,
            headers={
                "x-sie-request-id": "req",
                "x-sie-credits-debited": "1",
                "x-sie-input-tokens": "9",
            },
        )

    monkeypatch.setattr(SIEAsyncClient, "_post", post)
    client = BudgetedClient(store, "https://api.superlinked.com", "not-a-real-key")
    token = _scope.set(RequestScope("encode", "m", 1000, 0.06))
    try:
        for _ in range(3):
            await client._post("/v1/encode/model")
        with pytest.raises(ValueError, match="retry"):
            await client._post("/v1/encode/model")
    finally:
        _scope.reset(token)
        await client.close()
    assert len(calls) == 3 and store.budget()["settled_usd"] == pytest.approx(0.00003)
    assert "not-a-real-key" not in str(list(store.db.execute("SELECT data FROM requests")))
    store.close()


def test_evaluation_metrics_deduplicate_before_rank():
    from perfpilot.retrieval.evaluation import metrics

    ranked = ["anchor", "a", "a", "b", "b", "c", "c", "d", "d", "e", "e", "wanted"]
    m = metrics(ranked, {"wanted"}, {"anchor"})
    assert m == {"recall_at_5": 0, "recall_at_10": 1, "mrr_at_10": pytest.approx(1 / 6)}
    with pytest.raises(ValueError):
        metrics(["anchor"], {"anchor"}, {"anchor"})


def test_frozen_judgments_and_labels(tmp_path):
    from perfpilot.retrieval.evaluation import load_evaluation

    path = Path("tests/fixtures/retrieval/evaluation.json")
    data = load_evaluation(path)
    assert len(data["queries"]) == 24
    assert sum(q["kind"] == "discovery" for q in data["queries"]) == 18
    modified = tmp_path / "eval.json"
    modified.write_bytes(path.read_bytes() + b" ")
    modified.with_suffix(".sha256").write_text(path.with_suffix(".sha256").read_text())
    with pytest.raises(ValueError):
        load_evaluation(modified)


async def test_index_deadline_and_cancellation_are_resumable(tmp_path):
    cfg = RetrievalConfig(storage_dir=tmp_path / "db", indexing_timeout=0.03, batch_size=1)
    index = await build_index(spec_for(tmp_path), cfg, snapshot=snapshot_for(tmp_path))
    entered = asyncio.Event()
    stopped = asyncio.Event()

    class Slow(FakeProvider):
        async def encode(self, items, query=False):
            entered.set()
            try:
                await asyncio.sleep(30)
            finally:
                stopped.set()

    provider = Slow()
    result = await index.embed(provider)
    assert (
        result.state == "resumable" and result.error.startswith("TimeoutError") and stopped.is_set()
    )
    cfg.indexing_timeout = 30
    entered.clear()
    stopped.clear()
    task = asyncio.create_task(index.embed(provider))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set() and index.store.manifest(index.id).state == "resumable"
    index.store.close()


async def test_external_wait_does_not_hold_measurement_lease(tmp_path):
    from perfpilot.benchmarking.storage import MeasurementLease

    cfg = RetrievalConfig(storage_dir=tmp_path / "db")
    index = await build_index(spec_for(tmp_path), cfg, snapshot=snapshot_for(tmp_path))
    entered = asyncio.Event()
    release = asyncio.Event()

    class Waiting(FakeProvider):
        async def encode(self, items, query=False):
            entered.set()
            await release.wait()
            return await super().encode(items, query)

    task = asyncio.create_task(index.embed(Waiting()))
    await entered.wait()
    async with asyncio.timeout(1):
        async with MeasurementLease():
            pass
    release.set()
    await task
    index.store.close()


async def test_transmission_gate_prevents_unapproved_text(tmp_path):
    from perfpilot.retrieval.sie import SIEProvider

    store = Store(tmp_path / "db")
    p = SIEProvider(store, "https://api.superlinked.com", "fake")
    with pytest.raises(ValueError, match="Unapproved"):
        await p.encode([("secret", "private source")])
    with pytest.raises(ValueError, match="Unapproved"):
        await p.score("private query", [("x", "public")])
    assert store.budget()["http_attempts"] == 0
    await p.close()
    store.close()


async def test_ambiguous_transport_charge_survives_cancel(tmp_path, monkeypatch):
    async def cancelled(self, url, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(SIEAsyncClient, "_post", cancelled)
    store = Store(tmp_path / "db")
    client = BudgetedClient(store, "https://api.superlinked.com", "fake")
    token = _scope.set(RequestScope("encode", "m", 1000, 0.06))
    try:
        with pytest.raises(asyncio.CancelledError):
            await client._post("/v1/encode/m")
    finally:
        _scope.reset(token)
        await client.close()
    assert (
        store.budget()["unknown_charges"] == 1 and store.budget()["settled_plus_reserved_usd"] > 0
    )
    store.close()


async def test_budget_cap_prevents_dispatch(tmp_path, monkeypatch):
    async def should_not_call(self, url, **kwargs):
        raise AssertionError("network must not run")

    monkeypatch.setattr(SIEAsyncClient, "_post", should_not_call)
    store = Store(tmp_path / "db")
    client = BudgetedClient(store, "https://api.superlinked.com", "fake")
    token = _scope.set(RequestScope("encode", "m", 100_000_000, 0.06))
    try:
        with pytest.raises(ValueError, match="budget"):
            await client._post("/v1/encode/m")
    finally:
        _scope.reset(token)
        await client.close()
    assert store.budget()["http_attempts"] == 0
    store.close()


def test_model_dimension_and_source_cache_invalidation(tmp_path):
    store = Store(tmp_path / "db")
    vector = normalize([1, 2], 2)
    store.save_vectors("index", [("chunk", "key", vector)], "model-v1", 2)
    assert store.cached("missing", "model-v1", 2) is None
    with pytest.raises(ValueError):
        store.cached("key", "model-v2", 2)
    with pytest.raises(ValueError):
        store.cached("key", "model-v1", 3)
    assert np.dot(store.cached("key", "model-v1", 2), vector) == pytest.approx(1)
    store.close()


def test_storage_counts_temporary_files_and_journal(tmp_path):
    store = Store(tmp_path / "db")
    initial = store.size()
    (store.root / "stage.tmp").write_bytes(b"x" * 65536)
    assert store.size() == initial + 65536
    store.limit = initial + 65535
    with pytest.raises(ValueError):
        store.check_space()
    store.close()


async def test_failed_generation_does_not_replace_complete_index(tmp_path):
    cfg = RetrievalConfig(storage_dir=tmp_path / "db")
    p = FakeProvider()
    first = await build_index(spec_for(tmp_path), cfg, snapshot=snapshot_for(tmp_path))
    await first.embed(p)
    first_id = first.id
    first.store.close()
    second = await build_index(
        spec_for(tmp_path), cfg, snapshot=snapshot_for(tmp_path, SOURCE + "\ndef new(): pass\n")
    )
    assert first_id != second.id
    p.fail = True
    await second.embed(p)
    assert second.store.manifest(first_id).state == "ready"
    assert second.store.manifest(second.id).state == "resumable"
    second.store.close()


@pytest.mark.parametrize("mutation", ["revision", "policy", "content", "id", "scope"])
async def test_cached_snapshot_provenance_is_revalidated(tmp_path, mutation):
    snapshot = snapshot_for(tmp_path)
    if mutation == "revision":
        snapshot.revision = "different"
    elif mutation == "policy":
        snapshot.policy["writable_paths"] = ["other"]
    elif mutation == "content":
        snapshot.files[0].content += "# changed\n"
    elif mutation == "id":
        snapshot.id = "incorrect"
    else:
        snapshot.source_roots = ["other"]
    with pytest.raises(ValueError):
        await build_index(
            spec_for(tmp_path), RetrievalConfig(storage_dir=tmp_path / "db"), snapshot=snapshot
        )


async def test_invalid_complete_vector_cache_is_not_published(tmp_path):
    cfg = RetrievalConfig(storage_dir=tmp_path / "db")
    index = await build_index(spec_for(tmp_path), cfg, snapshot=snapshot_for(tmp_path))
    provider = FakeProvider()
    await index.embed(provider)
    with index.store.db:
        index.store.db.execute(
            "UPDATE embeddings SET vector=?", (np.zeros(4, dtype="<f4").tobytes(),)
        )
    result = await index.embed(provider)
    assert result.state == "resumable" and result.error
    assert (await index.search("root", provider)).status == "lexical_fallback"
    index.store.close()


@pytest.mark.parametrize("status,expected", [(502, 3), (504, 3), (402, 1)])
async def test_physical_gateway_retries_are_bounded_and_budgeted(
    tmp_path, monkeypatch, status, expected
):
    store = Store(tmp_path / "db")
    calls = []

    async def post(self, url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=status, headers={})

    monkeypatch.setattr(SIEAsyncClient, "_post", post)
    client = BudgetedClient(store, "https://api.superlinked.com", "fake")
    token = _scope.set(RequestScope("encode", "model", 1000, 0.06))
    try:
        result = await client._post("/v1/encode/model")
        assert result.status_code == status
    finally:
        _scope.reset(token)
        await client.close()
    assert len(calls) == store.budget()["http_attempts"] == expected
    assert store.budget()["unknown_charges"] == (expected if status != 402 else 0)
    store.close()


async def test_public_sdk_encode_and_score_wire_contract(tmp_path, monkeypatch):
    import httpx
    import msgpack
    import msgpack_numpy

    from perfpilot.retrieval.sie import SIEProvider
    from perfpilot.schemas.retrieval import InferenceConfig

    store = Store(tmp_path / "db")
    provider = SIEProvider(
        store, "https://api.superlinked.com", "fake", config=InferenceConfig(dimension=4)
    )
    provider.model_key = "contract"
    provider.approve(["public source"], ["public query"])
    calls = []

    async def post(self, url, **kwargs):
        calls.append((url, kwargs))
        if "encode" in url:
            payload = {"items": [{"id": "item", "dense": {"values": np.ones(4, dtype=np.float32)}}]}
        else:
            payload = {
                "model": provider.reranking_model,
                "scores": [{"item_id": "item", "score": 0.8, "rank": 0}],
            }
        payload["usage"] = {
            "input_tokens": 12,
            "credits_charged": 1,
            "credits_charged_decimal": "1.000000",
            "rate_book_version": "test",
        }
        return httpx.Response(
            200,
            content=msgpack.packb(payload, default=msgpack_numpy.encode),
            headers={"content-type": "application/x-msgpack"},
        )

    monkeypatch.setattr(SIEAsyncClient, "_post", post)
    try:
        result = await provider.encode([("item", "public source")])
        assert np.linalg.norm(result["item"]) == pytest.approx(1)
        assert await provider.score("public query", [("item", "public source")]) == {"item": 0.8}
        assert len(calls) == 2
        assert store.budget()["settled_usd"] == pytest.approx(0.00002)
        assert store.budget()["unknown_charges"] == 0
    finally:
        await provider.close()
        store.close()


async def test_batch_failure_preserves_other_inflight_results(tmp_path):
    cfg = RetrievalConfig(storage_dir=tmp_path / "db", batch_size=1, concurrency=2)
    index = await build_index(spec_for(tmp_path), cfg, snapshot=snapshot_for(tmp_path))
    both = asyncio.Event()
    count = 0

    class Mixed(FakeProvider):
        async def encode(self, items, query=False):
            nonlocal count
            count += 1
            current = count
            if count == 2:
                both.set()
            await both.wait()
            if current == 1:
                raise ConnectionError("test")
            await asyncio.sleep(0.01)
            return await super().encode(items, query)

    result = await index.embed(Mixed())
    assert result.state == "resumable" and result.embedded == 1
    assert count == 2  # No new requests after the first failure.
    index.store.close()


async def test_cancel_preserves_paid_batch_waiting_for_measurement_lease(tmp_path):
    from perfpilot.benchmarking.storage import MeasurementLease

    cfg = RetrievalConfig(storage_dir=tmp_path / "db", batch_size=1, concurrency=1)
    index = await build_index(spec_for(tmp_path), cfg, snapshot=snapshot_for(tmp_path))
    started, complete, response = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Paid(FakeProvider):
        async def encode(self, items, query=False):
            started.set()
            await response.wait()
            result = await super().encode(items, query)
            complete.set()
            return result

    task = asyncio.create_task(index.embed(Paid()))
    await started.wait()
    async with MeasurementLease():
        response.set()
        await complete.wait()
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.sleep(0.01)
        assert not task.done()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(index.store.linked(index.id)) == 1
    assert index.store.manifest(index.id).state == "resumable"
    index.store.close()


def test_bm25_returns_ten_definition_ranks_including_zero_score_ties(tmp_path):
    source = "\n".join(f"def f{i}():\n    return {i}\n" for i in range(20))
    chunks, _ = chunk_snapshot(snapshot_for(tmp_path, source), RetrievalConfig())
    hits = BM25(chunks, RetrievalConfig()).search("no_matching_tokens", set(), 10)
    assert len(hits) == len({h.chunk.definition_id for h in hits}) == 10
    assert all(h.lexical_score == 0 for h in hits)
    assert [h.chunk.id for h in hits] == sorted(h.chunk.id for h in hits)


async def test_truncated_transport_retry_retains_ambiguous_charge(tmp_path, monkeypatch):
    from aiohttp import ClientPayloadError

    store = Store(tmp_path / "db")
    calls = 0

    async def post(self, url, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ClientPayloadError("truncated body")
        return SimpleNamespace(status_code=200, headers={"x-sie-credits-debited": "1"})

    monkeypatch.setattr(SIEAsyncClient, "_post", post)
    client = BudgetedClient(store, "https://api.superlinked.com", "fake")
    token = _scope.set(RequestScope("encode", "model", 1000, 0.06))
    try:
        assert (await client._post("/v1/encode/model")).status_code == 200
    finally:
        _scope.reset(token)
        await client.close()
    assert calls == 2
    assert store.budget()["unknown_charges"] == 1
    assert store.budget()["settled_usd"] == pytest.approx(0.00001)
    assert store.budget()["settled_plus_reserved_usd"] == pytest.approx(0.00008)
    store.close()


@pytest.mark.parametrize("guard", ["cost", "request", "token"])
def test_budget_guard_reason_and_configurable_tokens_preserve_dollar_ceiling(tmp_path, guard):
    from perfpilot.retrieval.storage import BudgetExhausted
    from perfpilot.schemas.retrieval import InferenceConfig

    config = InferenceConfig(token_limit=52000000)
    assert config.ceiling_usd == 5
    assert InferenceConfig().token_limit == 50000000
    with pytest.raises(ValueError):
        InferenceConfig(ceiling_usd=20.01)
    store = Store(tmp_path / "db")
    store.reserve("encode", "model", 1, 100, 5, 10, 1000)
    with pytest.raises(BudgetExhausted, match=guard):
        store.reserve(
            "encode",
            "model",
            5 if guard == "cost" else 1,
            100,
            5,
            1 if guard == "request" else 10,
            100 if guard == "token" else 1000,
        )
    assert store.budget()["http_attempts"] == 1
    store.close()


def test_store_reservation_accepts_the_raised_ceiling_and_keeps_existing_rows(tmp_path):
    from perfpilot.retrieval.storage import BudgetExhausted, Store

    store = Store(tmp_path / "db")
    store.reserve("encode", "model", 4.99, 100, 5, 10, 1000)
    # Raising the cumulative ceiling allows new work; earlier reservations still count.
    store.reserve("query", "model", 10.0, 100, 20, 10, 1000)
    with pytest.raises(BudgetExhausted, match="cost"):
        store.reserve("query", "model", 5.1, 100, 20, 10, 1000)
    with pytest.raises(ValueError, match="Invalid budget reservation"):
        store.reserve("query", "model", 0.01, 100, 20.01, 10, 1000)
    store.close()


async def test_query_and_rerank_dispatch_under_the_raised_ceilings(tmp_path, monkeypatch):
    """Regression for the Tabulate run 0e700453: a $20 client ceiling must not be refused."""
    import httpx
    import msgpack
    import msgpack_numpy

    from perfpilot.retrieval.sie import SIEProvider
    from perfpilot.schemas.retrieval import (
        SIE_REQUEST_CEILING,
        SIE_TOKEN_CEILING,
        SIE_USD_CEILING,
        InferenceConfig,
    )

    store = Store(tmp_path / "db")
    store.reserve("encode", "model", 5.5, 1000, 20, 10, 1000)  # prior exposure above the old $5
    provider = SIEProvider(
        store,
        "https://api.superlinked.com",
        "fake",
        config=InferenceConfig(
            dimension=4,
            ceiling_usd=SIE_USD_CEILING,
            token_limit=SIE_TOKEN_CEILING,
            request_limit=SIE_REQUEST_CEILING,
        ),
    )
    provider.model_key = "contract"
    provider.approve(["public source"], ["public query"])

    async def post(self, url, **kwargs):
        if "encode" in url:
            payload = {"items": [{"id": "q", "dense": {"values": np.ones(4, dtype=np.float32)}}]}
        else:
            payload = {
                "model": provider.reranking_model,
                "scores": [{"item_id": "item", "score": 0.8, "rank": 0}],
            }
        payload["usage"] = {"input_tokens": 12, "credits_charged_decimal": "1.000000"}
        return httpx.Response(
            200,
            content=msgpack.packb(payload, default=msgpack_numpy.encode),
            headers={"content-type": "application/x-msgpack"},
        )

    monkeypatch.setattr(SIEAsyncClient, "_post", post)
    try:
        provider.query_cache.clear()
        vector = await provider.encode([("q", "public query")], query=True)
        assert set(vector) == {"q"}
        assert await provider.score("public query", [("item", "public source")]) == {"item": 0.8}
        assert store.budget()["http_attempts"] == 3  # prior row plus two dispatched requests
        assert store.budget()["settled_plus_reserved_usd"] > 5
    finally:
        await provider.close()
        store.close()


def test_store_rejects_request_and_token_limits_above_the_shared_ceilings(tmp_path):
    from perfpilot.retrieval.storage import Store

    store = Store(tmp_path / "db")
    with pytest.raises(ValueError, match="Invalid budget reservation"):
        store.reserve("query", "model", 0.01, 100, 20, 10_001, 1000)
    with pytest.raises(ValueError, match="Invalid budget reservation"):
        store.reserve("query", "model", 0.01, 100, 20, 10, 500_000_001)
    assert store.budget()["http_attempts"] == 0
    store.close()
