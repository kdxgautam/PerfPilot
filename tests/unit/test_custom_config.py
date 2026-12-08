"""M15 operator TOML configuration: validation, defaults and binding digests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from perfpilot.adapters.custom import CustomConfigError, load_custom, spec_digest
from perfpilot.schemas.execution import EnvironmentConfig, PullPolicy
from perfpilot.schemas.retrieval import RetrievalConfig

IMAGE = "sha256:" + "a" * 64
REVISION = "b" * 40
WORKLOAD = "from pkg.core import run\n\n\ndef setup():\n    pass\n\n\ndef workload():\n    run()\n"

BASE = f"""schema_version = 1

[task]
id = "demo-repo"
repository = "example/demo"
revision = "{REVISION}"

[image]
reference = "perfpilot-custom/demo:1"
id = "{IMAGE}"
repository_dir = "/workspace/repo"

[workload]
file = "workload.py"
setup = "setup"

[correctness]
selections = [["test"]]

[paths]
writable = ["pkg"]
protected = ["test"]
"""


def write(tmp_path: Path, text: str = BASE, workload: str = WORKLOAD) -> Path:
    (tmp_path / "workload.py").write_text(workload)
    config = tmp_path / "perfpilot.toml"
    config.write_text(text)
    return config


def load(tmp_path: Path, text: str = BASE, workload: str = WORKLOAD):  # noqa: ANN201
    return load_custom(write(tmp_path, text, workload), artifact_root=tmp_path / "artifacts")


def test_valid_config_maps_onto_existing_engine_models(tmp_path: Path) -> None:
    target = load(tmp_path)
    spec, env = target.spec, target.spec.environment
    assert target.id == spec.benchmark_id == "demo-repo"
    # The immutable image ID is what runs; the tag is provenance only.
    assert env.image == IMAGE
    assert spec.provenance["image_reference"] == "perfpilot-custom/demo:1"
    assert env.pull_policy == PullPolicy.NEVER
    assert env.repository_dir == "/workspace/repo"
    assert env.writable_paths == ["pkg"]
    assert env.excluded_image_paths == []
    assert spec.workload_source == WORKLOAD
    assert spec.workload_setup_callable == "setup"
    assert spec.test_commands == [["test"]]
    assert spec.historical_pass_to_pass == []
    assert spec.policy.minimum_speedup == 1.05
    assert env.artifact_dir == tmp_path / "artifacts" / "custom" / "demo-repo"
    assert spec.cache_dir == env.artifact_dir / "baselines"
    assert target.retrieval.source_roots == ["pkg"]
    assert len(target.spec_sha256) == 64


def test_operator_rules_extend_and_never_remove_defaults(tmp_path: Path) -> None:
    text = BASE + '\n[retrieval]\nexcludes = ["pkg/vendored"]\n'
    text = text.replace(
        'protected = ["test"]', 'protected = ["test", "tests"]\ninaccessible = ["data"]'
    )
    target = load(tmp_path, text)
    env = target.spec.environment
    defaults = EnvironmentConfig.model_fields["protected_paths"].get_default(
        call_default_factory=True
    )
    assert env.protected_paths[: len(defaults)] == defaults
    assert env.protected_paths.count("tests") == 1 and "test" in env.protected_paths
    assert ".git" in env.inaccessible_paths and "data" in env.inaccessible_paths
    excludes = RetrievalConfig.model_fields["source_excludes"].get_default(
        call_default_factory=True
    )
    assert target.retrieval.source_excludes == [*excludes, "pkg/vendored"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t + "\nunknown = 1\n", "Extra inputs"),
        (lambda t: t.replace('id = "demo-repo"', 'id = "Demo Repo"'), "Task id"),
        (lambda t: t.replace(f'id = "{IMAGE}"', 'id = "perfpilot-custom/demo:1"'), "sha256"),
        (lambda t: t.replace(f'id = "{IMAGE}"', 'id = "sha256:abc"'), "sha256"),
        (lambda t: t.replace(REVISION, "main"), "revision"),
        (lambda t: t.replace("schema_version = 1", "schema_version = 2"), "schema_version"),
        (lambda t: t.replace('[["test"]]', '[["-k", "fast"]]'), "pytest selections"),
        (lambda t: t.replace('[["test"]]', '[["/abs/test.py"]]'), "pytest selections"),
        (lambda t: t.replace('[["test"]]', "[]"), "selections"),
        (lambda t: t.replace('["pkg"]', '["../escape"]'), "repository relative"),
        (lambda t: t.replace('"/workspace/repo"', '"/"'), "absolute"),
        (lambda t: t + '\n[retrieval]\nroots = ["other"]\n', "inside paths.writable"),
        (lambda t: t + '\n[performance]\nmethod = "process"\n', "callable timing"),
        (lambda t: t + "\n[verification]\nminimum_speedup = 1.01\n", "minimum_speedup"),
        (lambda t: t + "\n[resources]\ncpus = 64\n", "cpus"),
    ],
)
def test_invalid_configurations_are_refused(tmp_path: Path, change, message) -> None:  # noqa: ANN001
    with pytest.raises(CustomConfigError, match=message):
        load(tmp_path, change(BASE))


def test_retrieval_roots_may_narrow_writable_paths(tmp_path: Path) -> None:
    target = load(tmp_path, BASE + '\n[retrieval]\nroots = ["pkg/core"]\n')
    assert target.retrieval.source_roots == ["pkg/core"]


@pytest.mark.parametrize(
    ("workload", "message"),
    [
        ("def other():\n    pass\n", "workload()"),
        ("async def workload():\n    pass\n", "synchronous"),
        ("def workload(:\n", "not valid Python"),
        ("   \n", "empty"),
    ],
)
def test_workload_must_define_the_trusted_callables(tmp_path: Path, workload, message) -> None:  # noqa: ANN001
    text = BASE.replace('setup = "setup"\n', "")
    with pytest.raises(CustomConfigError, match=message):
        load(tmp_path, text, workload)


def test_workload_file_must_stay_inside_the_config_directory(tmp_path: Path) -> None:
    outside = tmp_path / "outside.py"
    outside.write_text(WORKLOAD)
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    for name in ("../outside.py", str(outside)):
        config = config_dir / "perfpilot.toml"
        config.write_text(BASE.replace('file = "workload.py"', f'file = "{name}"'))
        with pytest.raises(CustomConfigError, match="inside the config directory"):
            load_custom(config, artifact_root=tmp_path / "a")
    os.symlink(outside, config_dir / "link.py")
    config.write_text(BASE.replace('file = "workload.py"', 'file = "link.py"'))
    with pytest.raises(CustomConfigError, match="symlinks"):
        load_custom(config, artifact_root=tmp_path / "a")


def test_config_and_workload_files_must_be_bounded_regular_files(tmp_path: Path) -> None:
    config = write(tmp_path)
    link = tmp_path / "link.toml"
    os.symlink(config, link)
    with pytest.raises(CustomConfigError, match="regular file"):
        load_custom(link, artifact_root=tmp_path)
    big = tmp_path / "big.toml"
    big.write_text(BASE + "#" * (64 * 1024))
    with pytest.raises(CustomConfigError, match="exceeds"):
        load_custom(big, artifact_root=tmp_path)
    (tmp_path / "workload.py").write_text("def workload():\n    pass\n" + "#" * 1024**2)
    with pytest.raises(CustomConfigError, match="exceeds"):
        load_custom(config, artifact_root=tmp_path)


def test_invalid_toml_is_reported_without_a_traceback(tmp_path: Path) -> None:
    with pytest.raises(CustomConfigError, match="Invalid TOML"):
        load(tmp_path, "schema_version = = 1")


def test_spec_digest_is_stable_and_independent_of_artifact_location(tmp_path: Path) -> None:
    first = load(tmp_path)
    again = load_custom(first.config_path, artifact_root=tmp_path / "elsewhere")
    assert first.spec_sha256 == again.spec_sha256
    assert first.spec_sha256 == spec_digest(first.spec, first.retrieval)


@pytest.mark.parametrize(
    "change",
    [
        lambda t, w: (t.replace(IMAGE, "sha256:" + "c" * 64), w),
        lambda t, w: (t, w + "\n# changed\n"),
        lambda t, w: (t.replace('[["test"]]', '[["test/test_one.py"]]'), w),
        lambda t, w: (t.replace('protected = ["test"]', 'protected = ["test", "docs"]'), w),
        lambda t, w: (t.replace('writable = ["pkg"]', 'writable = ["pkg", "lib"]'), w),
        lambda t, w: (t + '\n[retrieval]\nexcludes = ["pkg/x"]\n', w),
        lambda t, w: (t + "\n[performance]\nmin_samples = 7\nmax_samples = 12\n", w),
        lambda t, w: (t + "\n[verification]\nminimum_speedup = 1.1\n", w),
        lambda t, w: (t + "\n[resources]\nmemory_gib = 3\n", w),
        lambda t, w: (t.replace('"/workspace/repo"', '"/srv/repo"'), w),
        lambda t, w: (t.replace('reference = "perfpilot-custom/demo:1"', 'reference = "x:2"'), w),
    ],
)
def test_every_bound_field_changes_the_spec_digest(tmp_path: Path, change) -> None:  # noqa: ANN001
    (tmp_path / "base").mkdir()
    (tmp_path / "changed").mkdir()
    base = load(tmp_path / "base")
    changed = load(tmp_path / "changed", *change(BASE, WORKLOAD))
    assert changed.spec_sha256 != base.spec_sha256


def test_fixture_example_config_is_valid() -> None:
    root = Path(__file__).resolve().parents[2]
    target = load_custom(root / "examples/custom/fixture/perfpilot.toml", artifact_root=root / "x")
    assert target.spec.environment.repository_dir == "/testbed"
    assert target.spec.test_commands == [["tests/test_algorithmic.py"]]
