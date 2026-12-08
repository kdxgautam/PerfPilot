"""Unit-test isolation guard: no real network, Docker daemon or live CLI dispatch.

Unit tests must use fakes. This guard refuses outbound socket connections other than
loopback (which covers OpenAI, Gemini/Vertex, Superlinked SIE and any other provider), refuses
connections to the Docker daemon socket, and refuses any live optimization dispatched with
artifact paths inside the real repository. A blocked attempt fails the test loudly. Docker
integration tests live in tests/integration and are not affected.
"""

from __future__ import annotations

import ipaddress
import socket
from pathlib import Path
from typing import Any

import pytest

REPOSITORY = Path(__file__).resolve().parents[2]
_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex


class RealAccessBlocked(RuntimeError):
    pass


def _allowed(family: int, address: Any) -> bool:
    if family == socket.AF_UNIX:
        target = address.decode() if isinstance(address, bytes) else str(address)
        return "docker" not in target
    if family in (socket.AF_INET, socket.AF_INET6):
        host = address[0]
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return host == "localhost"
    return False


def _guarded(original: Any) -> Any:
    def connect(self: socket.socket, address: Any) -> Any:
        if not _allowed(self.family, address):
            raise RealAccessBlocked(f"unit tests may not connect to {address!r}; use a fake")
        return original(self, address)

    return connect


@pytest.fixture(autouse=True)
def no_real_access(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket.socket, "connect", _guarded(_connect))
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded(_connect_ex))
    from perfpilot.cli import live

    real = live.optimize_live

    async def guarded(
        task_id: str, approval: Any, provider: str, reporter: Any, rt: Any, *args: Any
    ) -> int:
        if Path(rt.paths.artifacts).resolve().is_relative_to(REPOSITORY):
            raise RealAccessBlocked("unit tests may not dispatch live runs against the repository")
        return await real(task_id, approval, provider, reporter, rt, *args)

    monkeypatch.setattr(live, "optimize_live", guarded)
    from perfpilot.cli import custom_live

    real_custom = custom_live.run

    async def guarded_custom(
        command: str, config: Any, approval: Any, reporter: Any, rt: Any, **kwargs: Any
    ) -> int:
        if Path(rt.paths.artifacts).resolve().is_relative_to(REPOSITORY):
            raise RealAccessBlocked(
                "unit tests may not dispatch custom indexing or live runs against the repository"
            )
        return await real_custom(command, config, approval, reporter, rt, **kwargs)

    monkeypatch.setattr(custom_live, "run", guarded_custom)
