"""Deterministic host checks; filesystem checks also run inside the container."""

from pathlib import PurePosixPath

from perfpilot.execution.container_helper import check_policy, relative_path
from perfpilot.execution.exceptions import UnsafeCommand, UnsafeRepositoryPath
from perfpilot.schemas.execution import CommandSpec, EnvironmentConfig

DENIED_EXECUTABLES = {
    "sh",
    "bash",
    "dash",
    "zsh",
    "fish",
    "docker",
    "podman",
    "sudo",
    "su",
    "mount",
    "umount",
    "nsenter",
    "unshare",
    "chroot",
    "env",
}


def validate_command(command: CommandSpec, config: EnvironmentConfig) -> list[str]:
    allowed = [config.python_executable, *config.executable_paths]
    name = command.args[0]
    if PurePosixPath(name).name in DENIED_EXECUTABLES:
        raise UnsafeCommand("Executable is denied")
    candidates = [
        p for p in allowed if p == name or ("/" not in name and PurePosixPath(p).name == name)
    ]
    if len(candidates) != 1:
        raise UnsafeCommand("Executable is not uniquely permitted by configuration")
    try:
        relative_path(command.working_directory, allow_root=True)
    except ValueError as error:
        raise UnsafeCommand(str(error)) from None
    return [candidates[0], *command.args[1:]]


def validate_path(path: str, config: EnvironmentConfig, write: bool = False) -> str:
    try:
        return check_policy(path, config.model_dump(), write)
    except ValueError as error:
        raise UnsafeRepositoryPath(str(error)) from None
