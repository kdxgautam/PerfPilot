import copy
import cProfile
import json
import pstats

import pytest
from pydantic import ValidationError

from perfpilot.execution import container_helper
from perfpilot.profiling import analysis
from perfpilot.profiling.engine import environment, summarize, validate_report
from perfpilot.profiling.runner import profile_stats, resolve_source
from perfpilot.schemas.benchmarking import PUBLIC_ENV, BenchmarkSpec
from perfpilot.schemas.execution import EnvironmentConfig
from perfpilot.schemas.profiling import ProfileConfig


def benchmark(tmp_path):
    return BenchmarkSpec(
        benchmark_id="fixture",
        repository="fixture",
        revision="one",
        environment=EnvironmentConfig(
            image="fixture", repository_dir="/testbed", artifact_dir=tmp_path
        ),
        workload_source="def workload(): pass\n",
        test_commands=[["tests/test.py"]],
    )


def location(kind="unknown_dynamic", path=None):
    return {
        "repository_path": path,
        "source_kind": kind,
        "resolved": path is not None,
        "potentially_editable": path is not None and kind == "repository_source",
        "resolution_reason": "synthetic",
    }


def envelope(stats, spec, locations=None):
    graph = analysis.convert_stats(
        stats,
        locations
        or {
            key[0]: location("builtin_native" if key[0] == "~" else "unknown_dynamic")
            for key in stats
        },
    )
    return {
        **graph,
        "protocol": "m3-profile-v1",
        "report_complete": True,
        "workload_completed": True,
        "profile_started": True,
        "requested_invocations": 1,
        "completed_invocations": 1,
        "conditions": {
            "environment": PUBLIC_ENV,
            "executable": spec.environment.python_executable,
            "python": "test",
            "hash_probe": 123,
            "flags": {
                "ignore_environment": 0,
                "isolated": 0,
                "no_user_site": 1,
                "dont_write_bytecode": 1,
            },
        },
        "runtime_paths": {
            "repository": ["/testbed"],
            "trusted": ["/opt/perfpilot-verification"],
            "standard_library": ["/usr/lib/python"],
            "third_party": ["/usr/lib/python/site-packages"],
        },
        "profiler": {
            "name": "cProfile",
            "timer": "default elapsed high-resolution timer",
            "python_version": "test",
            "gc_enabled": False,
            "builtins": True,
            "subcalls": True,
            "thread_scope": "calling_thread",
        },
        "import_seconds": 0.0,
        "profile_elapsed_seconds": 1.0,
        "analysis_seconds": 0.0,
        "report_bytes": 0,
        "error": None,
    }


def report_for(tmp_path, config=None):
    spec = benchmark(tmp_path)
    a, b, c = ("/testbed/src/a.py", 1, "same"), ("/testbed/src/b.py", 1, "same"), ("~", 0, "native")
    stats = {
        a: (1, 1, 0.1, 1.0, {}),
        b: (10, 10, 0.3, 0.3, {a: (10, 10, 0.3, 0.3)}),
        c: (1, 1, 0.6, 0.6, {a: (1, 1, 0.6, 0.6)}),
    }
    stats[("/testbed/src/extra.py", 1, "zero_calls")] = (0, 0, 0.0, 0.0, {})
    locations = {
        "/testbed/src/extra.py": location("repository_source", "src/extra.py"),
        a[0]: location("repository_source", "src/a.py"),
        b[0]: location("repository_source", "src/b.py"),
        c[0]: location("builtin_native"),
    }
    config = config or ProfileConfig()
    raw = analysis.bounded_report(envelope(stats, spec, locations), config.model_dump()).decode()
    return spec, config, raw


@pytest.mark.parametrize(
    "settings",
    [
        {"invocations": 0},
        {"invocations": True},
        {"timeout": 0},
        {"timeout": float("nan")},
        {"max_report_bytes": 100},
        {"max_functions": 0},
        {"max_edges": -1},
        {"top_hotspots": 0},
        {"max_callers": -1},
        {"max_summary_bytes": 1},
        {"repository_include": ["../src"]},
        {"repository_exclude": ["/etc"]},
    ],
)
def test_profile_configuration(settings):
    with pytest.raises(ValidationError):
        ProfileConfig(**settings)


def test_defaults():
    c = ProfileConfig()
    assert (
        c.invocations,
        c.timeout,
        c.max_report_bytes,
        c.max_functions,
        c.max_edges,
        c.top_hotspots,
        c.max_callers,
        c.max_callees,
        c.max_summary_bytes,
    ) == (1, 120, 8388608, 10000, 50000, 20, 5, 5, 32768)


def recurse(n):
    return recurse(n - 1) + 1 if n else 0


def mutual_a(n):
    return mutual_b(n - 1) + 1 if n else 0


def mutual_b(n):
    return mutual_a(n - 1) + 1 if n else 0


def test_actual_recursive_and_mutually_recursive_cprofile(tmp_path):
    profile = cProfile.Profile()
    profile.enable()
    assert recurse(6) == 6
    assert mutual_a(6) == 6
    profile.disable()
    stats = pstats.Stats(profile).stats
    spec = benchmark(tmp_path)
    config = ProfileConfig()
    raw = analysis.bounded_report(envelope(stats, spec), config.model_dump()).decode()
    result = validate_report(raw, spec, config, "/testbed")
    functions = {f.identity.name: f for f in result.functions}
    assert functions["recurse"].total_calls == 7 and functions["recurse"].primitive_calls == 1
    assert functions["mutual_a"].total_calls == 4 and functions["mutual_a"].primitive_calls == 1
    ids = {name: f.identity.id for name, f in functions.items()}
    edges = {(e.caller_id, e.callee_id): e for e in result.edges}
    recursive_edge = edges[ids["recurse"], ids["recurse"]]
    assert recursive_edge.total_calls == 6 and recursive_edge.primitive_calls == 1
    assert (ids["mutual_a"], ids["mutual_b"]) in edges
    assert (ids["mutual_b"], ids["mutual_a"]) in edges
    # Verify conversion against actual raw tuples and low-level profiler records.
    for entry in profile.getstats():
        if hasattr(entry.code, "co_name") and entry.code.co_name in {
            "recurse",
            "mutual_a",
            "mutual_b",
        }:
            function = functions[entry.code.co_name]
            assert function.total_calls == entry.callcount
            assert function.primitive_calls == entry.callcount - entry.reccallcount
    for key, (primitive, total, own, cumulative, callers) in stats.items():
        for caller, values in callers.items():
            edge = edges[analysis.function_id(caller), analysis.function_id(key)]
            assert (
                edge.total_calls,
                edge.primitive_calls,
                edge.self_seconds,
                edge.cumulative_seconds,
            ) == values


def busy(n):
    total = 0
    for i in range(n):
        total += i
    return total


# Two code objects sharing one (file, line, name) label.
first_lambda, second_lambda = (lambda: busy(2000)), (lambda: busy(10))


def colliding_work():
    for _ in range(5):
        first_lambda()
    for _ in range(3):
        second_lambda()


def test_colliding_cprofile_labels_are_aggregated(tmp_path):
    profile = cProfile.Profile(subcalls=True, builtins=True)
    profile.enable()
    colliding_work()
    profile.disable()
    raw_lambdas = [e for e in profile.getstats() if getattr(e.code, "co_name", "") == "<lambda>"]
    assert len(raw_lambdas) == 2 and len({cProfile.label(e.code) for e in raw_lambdas}) == 1
    stats = profile_stats(profile)
    key = cProfile.label(raw_lambdas[0].code)
    primitive, total, own, cumulative, callers = stats[key]
    assert (primitive, total) == (8, 8)
    assert own == sum(e.inlinetime for e in raw_lambdas)
    assert cumulative == sum(e.totaltime for e in raw_lambdas)
    assert callers[cProfile.label(colliding_work.__code__)][0] == 8
    # Labels without collisions match pstats exactly.
    reference = pstats.Stats(profile).stats
    assert reference[key][1] in {3, 5}
    assert all(stats[k] == v for k, v in reference.items() if k != key)
    spec = benchmark(tmp_path)
    config = ProfileConfig()
    report = validate_report(
        analysis.bounded_report(envelope(stats, spec), config.model_dump()).decode(),
        spec,
        config,
        "/testbed",
    )
    functions = {f.identity.name: f for f in report.functions}
    edge = next(e for e in report.edges if e.callee_id == functions["busy"].identity.id)
    assert functions["<lambda>"].total_calls == functions["busy"].total_calls == 8
    assert edge.caller_id == functions["<lambda>"].identity.id and edge.total_calls == 8


def test_incoming_edge_calls_cannot_exceed_callee_calls(tmp_path):
    spec, config, raw = report_for(tmp_path)
    value = json.loads(raw)
    edge = value["edges"][0]
    callee = next(f for f in value["functions"] if f["identity"]["id"] == edge["callee_id"])
    edge["total_calls"] = callee["total_calls"] + 1
    with pytest.raises(ValueError, match="caller/callee counts"):
        validate_report(analysis.encode(value).decode(), spec, config, "/testbed")


def test_rankings_duplicate_names_metrics_and_summary(tmp_path):
    spec, config, raw = report_for(tmp_path)
    report = validate_report(raw, spec, config, "/testbed")
    ids = {f.identity.runtime_filename: f.identity.id for f in report.functions}
    assert len(set(ids.values())) == 4
    assert report.rankings["self_time"][0] == ids["~"]
    assert report.rankings["cumulative_time"][0] == ids["/testbed/src/a.py"]
    assert report.rankings["call_count"][0] == ids["/testbed/src/b.py"]
    assert report.rankings["repository_cumulative_time"][0] == ids["/testbed/src/a.py"]
    summary, text, truncated = summarize(report, config)
    native = next(item for item in summary if item.function.identity.runtime_filename == "~")
    assert native.callers[0].caller_id == ids["/testbed/src/a.py"]
    assert "src/a.py" in text and "inefficient" not in text and not truncated
    small = config.model_copy(update={"max_summary_bytes": 256})
    _, text, truncated = summarize(report, small)
    assert truncated and len(text.encode()) <= 256


@pytest.mark.parametrize(
    "mutation",
    [
        lambda r: r.update(profile_started=False),
        lambda r: r["profiler"].update(timer="CPU time"),
        lambda r: r["functions"][0]["identity"].update(source_kind="standard_library"),
        lambda r: r.update(report_complete=False),
        lambda r: r.update(report_complete="true"),
        lambda r: r.update(protocol="old"),
        lambda r: r.update(completed_invocations=0),
        lambda r: r.update(total_calls=-1),
        lambda r: r.update(total_calls=1),
        lambda r: r.update(primitive_calls=True),
        lambda r: r.update(total_profile_seconds=float("inf")),
        lambda r: r["functions"][0].update(self_seconds=-1),
        lambda r: r["functions"][0].update(self_seconds=float("nan")),
        lambda r: r["functions"][0].update(self_per_total_call=100),
        lambda r: r["functions"].append(r["functions"][0]),
        lambda r: r["functions"][0]["identity"].update(id="a" * 64),
        lambda r: r["functions"][0]["identity"].update(repository_path="../escape"),
        lambda r: r["functions"][0]["identity"].update(
            potentially_editable=not r["functions"][0]["identity"]["potentially_editable"]
        ),
        lambda r: r["edges"][0].update(caller_id="missing"),
        lambda r: r["edges"].append(r["edges"][0]),
        lambda r: r.update(omitted_functions=1),
        lambda r: r.update(retained_self_time_coverage=0.5),
        lambda r: r.update(ranking_scope="retained_evidence"),
        lambda r: r["rankings"]["call_count"].reverse(),
        lambda r: r["conditions"]["flags"].update(ignore_environment=1),
    ],
)
def test_malformed_evidence(tmp_path, mutation):
    spec, config, raw = report_for(tmp_path)
    value = copy.deepcopy(json.loads(raw))
    mutation(value)
    if any(str(x) in str(value) for x in ("nan", "inf")):
        raw = json.dumps(value)
    else:
        raw = analysis.encode(value).decode()
    with pytest.raises(ValueError):
        validate_report(raw, spec, config, "/testbed")


def test_ties_zero_denominators_and_source_filters(tmp_path):
    spec = benchmark(tmp_path)
    keys = [
        ("/testbed/src/b.py", 4, "same"),
        ("/testbed/src/a.py", 12, "same"),
        ("/testbed/src/a.py", 2, "same"),
    ]
    stats = {key: (0, 0, 0.0, 0.0, {}) for key in keys}
    locations = {
        key[0]: location("repository_source", key[0].removeprefix("/testbed/")) for key in keys
    }
    config = ProfileConfig(repository_include=["src/*"], repository_exclude=["src/b.py"])
    raw = analysis.bounded_report(envelope(stats, spec, locations), config.model_dump()).decode()
    report = validate_report(raw, spec, config, "/testbed")
    assert report.rankings["self_time"] == [analysis.function_id(key) for key in sorted(keys)]
    assert len(report.rankings["repository_cumulative_time"]) == 2
    assert all(
        f.self_per_total_call is None
        and f.cumulative_per_primitive_call is None
        and f.self_time_fraction is None
        for f in report.functions
    )


@pytest.mark.parametrize(
    "settings", [{"max_functions": 1}, {"max_edges": 0}, {"max_report_bytes": 4096}]
)
def test_deterministic_truncation_and_totals(tmp_path, settings):
    config = ProfileConfig(**settings)
    spec, _, raw = report_for(tmp_path, config)
    assert report_for(tmp_path, config)[2] == raw
    report = validate_report(raw, spec, config, "/testbed")
    assert report.truncated and report.ranking_scope == "retained_evidence"
    assert report.original_function_count == 4
    assert report.total_profile_seconds == 1
    assert len(raw.encode()) <= config.max_report_bytes
    assert all(e.caller_id in {f.identity.id for f in report.functions} for e in report.edges)


def test_external_hotspot_prioritizes_direct_repository_caller(tmp_path):
    spec = benchmark(tmp_path)
    repo = ("/testbed/src/a.py", 1, "repository_caller")
    external = ("/usr/lib/python/helper.py", 1, "external_caller")
    native = ("~", 0, "expensive")
    stats = {
        repo: (1, 1, 0.1, 0.4, {}),
        external: (1, 1, 0.1, 0.9, {}),
        native: (2, 2, 0.8, 0.8, {repo: (1, 1, 0.1, 0.1), external: (1, 1, 0.7, 0.7)}),
    }
    locations = {
        repo[0]: location("repository_source", "src/a.py"),
        external[0]: location(),
        native[0]: location("builtin_native"),
    }
    config = ProfileConfig(
        max_callers=1, max_callees=0, top_hotspots=1, max_functions=3, max_edges=1
    )
    raw = analysis.bounded_report(envelope(stats, spec, locations), config.model_dump()).decode()
    report = validate_report(raw, spec, config, "/testbed")
    assert any(
        e.caller_id == analysis.function_id(repo) and e.callee_id == analysis.function_id(native)
        for e in report.edges
    )


def test_source_classification_and_policy(tmp_path):
    root, stdlib, trusted = tmp_path / "repo", tmp_path / "python", tmp_path / "trusted"
    dependency = stdlib / "site-packages"
    paths = {
        "repository": [str(root)],
        "standard_library": [str(stdlib)],
        "third_party": [str(dependency)],
        "trusted": [str(trusted)],
    }
    config = benchmark(tmp_path).environment.model_dump()
    cases = [
        (root / "src/a.py", "repository_source", True),
        (root / "tests/a.py", "repository_protected", False),
        (root / "other/a.py", "repository_source", False),
        (stdlib / "json/a.py", "standard_library", False),
        (dependency / "package/a.py", "third_party", False),
        (trusted / "runner.py", "trusted_infrastructure", False),
    ]
    for path, kind, editable in cases:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("pass\n")
        result = resolve_source(str(path), paths, config, container_helper)
        assert (
            result["resolved"]
            and result["source_kind"] == kind
            and result["potentially_editable"] == editable
        )
    linked = root / "src/link.py"
    linked.symlink_to(stdlib / "json/a.py")
    for path in [
        str(linked),
        str(root / "src/../tests/a.py"),
        str(root) + "2/src/a.py",
        "<string>",
        "",
        str(root / "missing.py"),
    ]:
        result = resolve_source(path, paths, config, container_helper)
        assert not result["resolved"] and not result["potentially_editable"]
    assert resolve_source("~", paths, config, container_helper)["source_kind"] == "builtin_native"
    assert (
        resolve_source("src/a.py", paths, config, container_helper)["repository_path"] == "src/a.py"
    )


def test_bundle_reuses_unchanged_workload_and_policy(tmp_path):
    spec = benchmark(tmp_path)
    env = environment(spec, ProfileConfig())
    assert env._bundle["workload.py"] == spec.workload_source
    assert "def open_relative" in env._bundle["source_policy.py"]
    assert "def dispatch" not in env._bundle["source_policy.py"]
    settings = json.loads(env._bundle["settings.json"])
    assert settings["profile"]["invocations"] == 1
    assert settings["environment"] == PUBLIC_ENV
    assert not spec.environment.public_environment_keys
    # Container code must not depend on the host package or Pydantic.
    assert "pydantic" not in env._bundle["profile_runner.py"]
    assert "perfpilot.schemas" not in env._bundle["profile_analysis.py"]


def test_actual_profile_includes_waiting_time():
    import time

    profiler = cProfile.Profile()
    profiler.runcall(time.sleep, 0.02)
    sleep = next(
        value for key, value in pstats.Stats(profiler).stats.items() if "time.sleep" in key[2]
    )
    assert sleep[2] >= 0.01  # Broad lower bound distinguishes elapsed time from CPU-only time.


async def test_process_workloads_are_rejected_before_docker(tmp_path):
    from perfpilot.profiling import profile_workload

    value = benchmark(tmp_path).model_dump()
    value["performance"]["method"] = "process"
    value["workload_command"] = ["/usr/local/bin/python", "-B", "-s", "-c", "pass"]
    with pytest.raises(ValueError, match="callable"):
        await profile_workload(BenchmarkSpec.model_validate(value))
