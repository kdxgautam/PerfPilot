"""Run after building the fixture image as described in README.md."""

import asyncio
import difflib

from perfpilot.execution import CommandSpec, DockerExecutionEnvironment, EnvironmentConfig
from perfpilot.schemas.execution import PullPolicy


async def main() -> None:
    config = EnvironmentConfig(
        image="perfpilot-fixture:m1",
        repository_dir="/testbed",
        writable_paths=["src"],
        pull_policy=PullPolicy.NEVER,
    )
    async with DockerExecutionEnvironment(config) as environment:
        result = await environment.execute(CommandSpec(args=["python", "src/calculation.py"]))
        print(result.model_dump_json(indent=2))
        path = "src/calculation.py"
        original = await environment.read_file(path)
        modified = original + "# temporary candidate\n"
        patch = f"diff --git a/{path} b/{path}\n" + "".join(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                modified.splitlines(keepends=True),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
            )
        )
        print((await environment.apply_patch(patch)).model_dump_json(indent=2))
        await environment.reset()
        assert await environment.read_file(path) == original
    print("Container removed; original and prepared images retained.")


if __name__ == "__main__":
    asyncio.run(main())
