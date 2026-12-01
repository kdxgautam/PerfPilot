"""The execution interface has no dependency on an agent framework."""

from abc import ABC, abstractmethod
from types import TracebackType

from perfpilot.schemas.execution import CommandSpec, ExecutionResult, PatchResult


class ExecutionEnvironment(ABC):
    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def execute(self, command: CommandSpec) -> ExecutionResult: ...

    @abstractmethod
    async def read_file(self, path: str) -> str: ...

    @abstractmethod
    async def write_file(self, path: str, content: str) -> None: ...

    @abstractmethod
    async def apply_patch(self, patch: str) -> PatchResult: ...

    @abstractmethod
    async def reset(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    async def __aenter__(self) -> "ExecutionEnvironment":
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.stop()
