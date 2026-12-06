"""Unified ``perfpilot`` command line. A thin interface over the existing engine."""

from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    from perfpilot.cli.app import main as run

    return run(argv)


__all__ = ["main"]
