"""M20.1 multi-repository Studio support."""

from pathlib import Path

from perfpilot.cli.settings import resolve_paths
from perfpilot.studio.catalog import (
    Refusal,
    catalog,
    custom_config_files,
    custom_profile_argv,
)


def test_custom_configs_discovered():
    """Studio discovers custom repository configs."""
    root = Path.cwd()
    configs = custom_config_files(root)
    assert "tabulate" in configs
    assert "sqlparse" in configs
    assert configs["tabulate"].name == "perfpilot.toml"
    assert "examples/custom/tabulate" in str(configs["tabulate"])


def test_catalog_includes_custom_repositories():
    """Catalog includes custom repositories with their metadata and capabilities."""
    root = Path.cwd()
    creds = {"gemini": False, "openai": False, "superlinked": False}
    cat = catalog(root, creds)

    assert "custom_repositories" in cat
    repos = {r["config_id"]: r for r in cat["custom_repositories"]}

    # Tabulate should be present
    assert "tabulate" in repos
    tabulate = repos["tabulate"]
    assert tabulate["task_id"] == "tabulate-format"
    assert "python-tabulate" in tabulate["repository"]
    assert tabulate["image_reference"] == "perfpilot-custom/tabulate:0.10.0"
    # Image availability depends on local Docker state, but field should exist
    assert "image_available" in tabulate
    assert "image_id_matches" in tabulate
    assert "supported_modes" in tabulate

    # SQLparse should be present
    assert "sqlparse" in repos
    sqlparse = repos["sqlparse"]
    assert sqlparse["task_id"] == "sqlparse-format"
    assert "sqlparse" in sqlparse["repository"]
    assert sqlparse["image_reference"] == "perfpilot-custom/sqlparse:0.6.1"


def test_custom_profile_argv_generation():
    """Profile commands for custom repositories use correct CLI structure."""
    paths = resolve_paths(root=Path.cwd(), bundle=None, artifacts=None)

    argv = custom_profile_argv(paths.root, paths.artifacts, "tabulate")

    # Should be: python -m perfpilot.cli profile --config PATH --json --root ... --artifacts ...
    assert "profile" in argv
    assert "--config" in argv
    config_idx = argv.index("--config")
    assert "perfpilot.toml" in argv[config_idx + 1]
    assert "tabulate" in argv[config_idx + 1]
    assert "--json" in argv
    assert "--root" in argv
    assert "--artifacts" in argv


def test_custom_profile_argv_refuses_unknown_config():
    """Profile argv rejects unknown config IDs."""
    paths = resolve_paths(root=Path.cwd(), bundle=None, artifacts=None)

    try:
        custom_profile_argv(paths.root, paths.artifacts, "nonexistent-repo")
        assert False, "Should have raised Refusal"
    except Refusal as e:
        assert "Unknown custom repository config" in str(e)


def test_sympy_task_still_in_catalog():
    """SymPy task remains available alongside custom repositories."""
    root = Path.cwd()
    creds = {"gemini": False, "openai": False, "superlinked": False}
    cat = catalog(root, creds)

    tasks = {t["id"]: t for t in cat["tasks"]}
    assert "sympy__sympy-26063" in tasks
    assert tasks["sympy__sympy-26063"]["mode"] == "live"
