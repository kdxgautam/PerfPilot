"""Single place for CLI paths and credential presence checks. Values are never returned.

Every path resolves from one explicit root (default: the working directory), so the
repository-root defaults are unchanged and an installed CLI can point at a checkout with
``--root``. Credentials are read only from the environment and ``<root>/.env.local``;
no other directory is searched.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ARTIFACT_ROOT = Path("artifacts/cli")
DEFAULT_BUNDLE = Path("demo/evidence")
# Studio serves the newest valid bundle by default; the original bundle is the fallback.
STUDIO_BUNDLES = (Path("demo/evidence-m19"), DEFAULT_BUNDLE)
STUDIO_PORT = 8765
LOCAL_SETTINGS = Path(".env.local")
LLM_LEDGER = Path("artifacts/llm-ledger.sqlite")
RETRIEVAL_STORE = Path("artifacts/retrieval")
CREDENTIALS = {
    "openai": ("OPENAI_API_KEY",),
    "gemini": ("GOOGLE_CLOUD_PROJECT",),
    "superlinked": ("SUPERLINKED_API_KEY", "SIE_API_KEY"),
}


@dataclass(frozen=True)
class Paths:
    root: Path
    bundle: Path
    artifacts: Path
    settings: Path
    ledger: Path
    retrieval: Path

    def describe(self) -> dict[str, str]:
        return {k: str(v) for k, v in self.__dict__.items()}


def resolve_paths(
    root: Path | None = None, bundle: Path | None = None, artifacts: Path | None = None
) -> Paths:
    base = (root or Path.cwd()).expanduser().absolute()

    def under(value: Path | None, default: Path) -> Path:
        if value is None:
            return base / default
        value = value.expanduser()
        return value if value.is_absolute() else Path.cwd() / value

    return Paths(
        root=base,
        bundle=under(bundle, DEFAULT_BUNDLE),
        artifacts=under(artifacts, ARTIFACT_ROOT),
        settings=base / LOCAL_SETTINGS,
        ledger=base / LLM_LEDGER,
        retrieval=base / RETRIEVAL_STORE,
    )


def _valid_bundle(path: Path) -> bool:
    from perfpilot.cli.replay import open_bundle

    try:
        open_bundle(path)
    except Exception:
        return False
    return True


def studio_bundle(
    root: Path, explicit: Path | None = None, valid: Callable[[Path], bool] = _valid_bundle
) -> Path:
    """The bundle `perfpilot studio` serves: an explicit --bundle unchanged, else the first
    valid candidate in STUDIO_BUNDLES, else the last candidate (which then fails loudly)."""
    if explicit is not None:
        return resolve_paths(root, explicit).bundle
    for candidate in STUDIO_BUNDLES:
        path = root / candidate
        if path.is_dir() and valid(path):
            return path
    return root / STUDIO_BUNDLES[-1]


def configured_names(path: Path = LOCAL_SETTINGS) -> set[str]:
    """Names with non-empty values in the environment or the given settings file only."""
    names = {k for k, v in os.environ.items() if v}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        lines = []
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            if value.strip().strip('"').strip("'"):
                names.add(key.strip())
    return names


def credential_presence(path: Path = LOCAL_SETTINGS) -> dict[str, bool]:
    names = configured_names(path)
    return {service: any(n in names for n in keys) for service, keys in CREDENTIALS.items()}


def setting(name: str, path: Path = LOCAL_SETTINGS) -> str | None:
    """One named value from the environment, else the given settings file. Never logged."""
    if os.environ.get(name):
        return os.environ[name]
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            if key.strip() == name:
                return value.strip().strip('"').strip("'") or None
    return None
