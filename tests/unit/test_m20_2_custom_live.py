"""M20.2 custom repository autonomous execution support."""

from pathlib import Path

from perfpilot.cli.settings import resolve_paths
from perfpilot.studio.catalog import (
    PreflightRequest,
    Refusal,
    catalog,
    preflight_argv,
)


def test_catalog_indicates_live_support_for_custom_repos():
    """Catalog shows custom repositories support live optimization if images are ready."""
    root = Path.cwd()
    creds = {"gemini": False, "openai": False, "superlinked": False}
    cat = catalog(root, creds)

    repos = {r["config_id"]: r for r in cat["custom_repositories"]}

    # Tabulate and sqlparse should support both profile and live
    for config_id in ["tabulate", "sqlparse"]:
        if config_id in repos:
            repo = repos[config_id]
            # If image is available and ID matches, should support live
            if repo["image_available"] and repo["image_id_matches"]:
                assert "live" in repo["supported_modes"], f"{config_id} should support live mode"
                assert "profile" in repo["supported_modes"], (
                    f"{config_id} should support profile mode"
                )


def test_preflight_argv_for_custom_repository():
    """Preflight command for custom repos uses optimize --config --live."""
    paths = resolve_paths(root=Path.cwd(), bundle=None, artifacts=None)

    request = PreflightRequest(
        config_id="tabulate",
        provider="gemini",
        policy="m19",
        llm_run_usd=2.0,
    )

    argv = preflight_argv(paths.root, paths.artifacts, request)

    # optimize --config PATH --live --provider gemini --investigation-policy m19 ...
    assert "optimize" in argv
    assert "--config" in argv
    assert "--live" in argv
    config_idx = argv.index("--config")
    assert "perfpilot.toml" in argv[config_idx + 1]
    assert "tabulate" in argv[config_idx + 1]
    assert "--provider" in argv
    assert "gemini" in argv
    assert "--investigation-policy" in argv
    assert "m19" in argv
    assert "--llm-run-usd" in argv
    assert "2.0000" in " ".join(argv)


def test_preflight_argv_requires_exactly_one_target():
    """Preflight must specify either task or config_id, not both."""
    paths = resolve_paths(root=Path.cwd(), bundle=None, artifacts=None)

    # Both specified
    try:
        preflight_argv(
            paths.root,
            paths.artifacts,
            PreflightRequest(
                task="sympy__sympy-26063",
                config_id="tabulate",
                provider="gemini",
            ),
        )
        assert False, "Should have raised Refusal"
    except Refusal as e:
        assert "exactly one" in str(e).lower()

    # Neither specified
    try:
        preflight_argv(
            paths.root,
            paths.artifacts,
            PreflightRequest(provider="gemini"),
        )
        assert False, "Should have raised Refusal"
    except Refusal as e:
        assert "exactly one" in str(e).lower()


def test_preflight_argv_refuses_unknown_custom_config():
    """Preflight argv rejects custom config IDs not in the allowlist."""
    paths = resolve_paths(root=Path.cwd(), bundle=None, artifacts=None)

    try:
        preflight_argv(
            paths.root,
            paths.artifacts,
            PreflightRequest(
                config_id="nonexistent-repo",
                provider="gemini",
            ),
        )
        assert False, "Should have raised Refusal"
    except Refusal as e:
        assert "Unknown custom repository config" in str(e)


def test_sympy_task_preflight_unchanged():
    """SymPy task preflight works as before."""
    paths = resolve_paths(root=Path.cwd(), bundle=None, artifacts=None)

    request = PreflightRequest(
        task="sympy__sympy-26063",
        provider="openai",
        policy="m18",
        llm_run_usd=1.5,
    )

    argv = preflight_argv(paths.root, paths.artifacts, request)

    # optimize --task sympy__sympy-26063 --live --provider openai ...
    assert "optimize" in argv
    assert "--task" in argv
    assert "sympy__sympy-26063" in argv
    assert "--live" in argv
    assert "--provider" in argv
    assert "openai" in argv
    assert "--config" not in argv  # Should NOT use --config for registered tasks
