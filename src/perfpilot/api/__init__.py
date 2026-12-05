"""Local, read-only HTTP projection of recorded PerfPilot evidence."""

from typing import Any

__all__ = ["create_app", "export_bundle"]


def __getattr__(name: str) -> Any:
    """Load operator export code only when requested, not for API serving."""
    if name == "create_app":
        from .app import create_app

        return create_app
    if name == "export_bundle":
        from .evidence import export_bundle

        return export_bundle
    raise AttributeError(name)
