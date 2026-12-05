"""Standard-library-only helper copied into trusted, root-owned container storage.

No repository modules, site packages, or user environment are loaded by maintenance calls.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

CONTROL = Path("/opt/perfpilot")


def relative_path(path: str, allow_root: bool = False) -> str:
    parts = PurePosixPath(path).parts
    if (
        not path
        or path.startswith("/")
        or ".." in parts
        or "\x00" in path
        or "\\" in path
        or (not parts and not allow_root)
    ):
        raise ValueError("Unsafe repository-relative path")
    return str(PurePosixPath(path))


def matches(path: str, rules: list[str]) -> bool:
    parts = PurePosixPath(path).parts
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    return any(
        rule == "."
        or any(fnmatch.fnmatchcase(p, rule) for p in prefixes)
        or ("/" not in rule and any(fnmatch.fnmatchcase(p, rule) for p in parts))
        for rule in rules
    )


def check_policy(path: str, config: dict[str, Any], write: bool = False) -> str:
    path = relative_path(path)
    if matches(path, [".git", *config["inaccessible_paths"]]):
        raise ValueError("Repository path is inaccessible")
    if write and (
        matches(path, config["protected_paths"]) or not matches(path, config["writable_paths"])
    ):
        raise ValueError("Repository path is not writable")
    return path


def open_relative(root: str, path: str, flags: int = os.O_RDONLY, directory: bool = False) -> int:
    """Open each component without following links; callers own the returned fd."""
    path = relative_path(path, allow_root=directory)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = PurePosixPath(path).parts
        for index, part in enumerate(parts):
            final = index == len(parts) - 1
            mode = flags if final else os.O_RDONLY | os.O_DIRECTORY
            if final and directory:
                mode |= os.O_DIRECTORY
            next_fd = os.open(part, mode | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        result = fd
        fd = -1
        return result
    finally:
        if fd >= 0:
            os.close(fd)


def read_bytes(root: str, path: str, limit: int) -> bytes:
    fd = open_relative(root, path)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular file without hard links")
        if info.st_size > limit:
            raise ValueError("File exceeds configured size limit")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("File exceeds configured size limit")
        return data


def write_bytes(root: str, path: str, data: bytes, limit: int) -> None:
    if len(data) > limit:
        raise ValueError("File exceeds configured size limit")
    fd = open_relative(root, path, os.O_WRONLY)
    with os.fdopen(fd, "wb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular file without hard links")
        stream.write(data)
        stream.truncate()
        stream.flush()
        os.fsync(stream.fileno())


def patch_paths(patch: str, config: dict[str, Any]) -> list[str]:
    if len(patch.encode()) > config["max_patch_bytes"] or not patch.endswith("\n"):
        raise ValueError("Patch is oversized or missing its final newline")
    paths: list[str] = []
    headers: list[str] = []
    old = new = 0
    # Git splits only on LF; hunk counts decide where file headers can appear.
    for line in patch.split("\n")[:-1]:
        if old or new:
            if line == "" or line.startswith(" "):
                old, new = old - 1, new - 1
            elif line.startswith("-"):
                old -= 1
            elif line.startswith("+"):
                new -= 1
            elif not line.startswith("\\"):
                raise ValueError("Malformed patch hunk")
            if old < 0 or new < 0:
                raise ValueError("Malformed patch hunk")
            continue
        if line.startswith("@@"):
            hunk = re.match(r"@@ -[0-9]+(?:,([0-9]+))? \+[0-9]+(?:,([0-9]+))? @@", line)
            if not hunk:
                raise ValueError("Malformed patch hunk")
            old = int(hunk[1]) if hunk[1] is not None else 1
            new = int(hunk[2]) if hunk[2] is not None else 1
        elif line.startswith("diff --git "):
            match = re.fullmatch(r"diff --git a/([^\s\"\\]+) b/([^\s\"\\]+)", line)
            if not match or match[1] != match[2]:
                raise ValueError("Only existing-file text patches with simple paths are supported")
            path = check_policy(match[1], config, write=True)
            if path in paths:
                raise ValueError("Duplicate patch path")
            paths.append(path)
        elif line.startswith(("--- ", "+++ ")):
            headers.append(line)
        elif line.startswith(
            (
                "new file ",
                "deleted file ",
                "old mode ",
                "new mode ",
                "rename ",
                "copy ",
                "similarity ",
                "dissimilarity ",
                "GIT binary patch",
                "Binary files",
            )
        ):
            raise ValueError("Patch operation is unsupported in M1")
    if old or new:
        raise ValueError("Malformed patch hunk")
    expected = [header for path in paths for header in (f"--- a/{path}", f"+++ b/{path}")]
    if not paths or not patch.startswith("diff --git ") or headers != expected:
        raise ValueError("Invalid unified diff headers")
    return paths


def git_apply(root: str, patch: str, check: bool) -> subprocess.CompletedProcess[str]:
    args = ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "apply", "--whitespace=nowarn"]
    if check:
        args.append("--check")
    return subprocess.run(
        args,
        input=patch,
        text=True,
        capture_output=True,
        cwd=root,
        timeout=30,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": "/nonexistent",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            "LC_ALL": "C",
        },
    )


def apply_patch(patch: str, config: dict[str, Any]) -> dict[str, Any]:
    paths = patch_paths(patch, config)
    root = config["repository_dir"]
    snapshots = {p: read_bytes(root, p, config["max_file_bytes"]) for p in paths}
    modes = {p: stat.S_IMODE(os.lstat(Path(root) / p).st_mode) for p in paths}
    checked = git_apply(root, patch, True)
    if checked.returncode:
        return {
            "accepted": False,
            "applied": False,
            "error": "Patch does not apply",
            "validation_output": checked.stderr[:8192],
        }
    try:
        applied = git_apply(root, patch, False)
        if applied.returncode:
            raise ValueError("Git application failed")
        for path in paths:
            read_bytes(root, path, config["max_file_bytes"])
            os.chmod(Path(root) / path, modes[path])
        digest = hashlib.sha256()
        for path in paths:
            digest.update(path.encode())
            digest.update(read_bytes(root, path, config["max_file_bytes"]))
        return {
            "accepted": True,
            "applied": True,
            "modified_paths": paths,
            "validation_output": checked.stderr[:8192],
            "repository_state": digest.hexdigest(),
        }
    except Exception:
        try:
            for path, original in snapshots.items():
                write_bytes(root, path, original, config["max_file_bytes"])
                os.chmod(Path(root) / path, modes[path])
                if read_bytes(root, path, config["max_file_bytes"]) != original:
                    raise ValueError("Rollback verification failed")
        except Exception:
            return {"fatal": True, "error": "Patch rollback failed; container must be discarded"}
        return {"accepted": False, "applied": False, "error": "Application failed; restored files"}


def prepare(config: dict[str, Any]) -> None:
    if sys.version_info < (3, 8):  # noqa: UP036 - runs under the container interpreter
        raise ValueError("Container maintenance requires Python 3.8 or newer")
    root = Path(config["repository_dir"])
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Repository must be a real directory")
    for parent in [root, *root.parents]:
        if parent.is_symlink():
            raise ValueError("Repository ancestors must not be symlinks")
        # Protect ancestor replacement, not just the final directory.
        os.chown(parent, 0, 0)
        os.chmod(parent, stat.S_IMODE(parent.stat().st_mode) & ~0o022)
    for excluded in config["excluded_image_paths"]:
        target = Path(excluded)
        if target == root or target in root.parents:
            raise ValueError("An exclusion would remove the repository")
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
    for directory, dirs, files in os.walk(root, followlinks=False):
        folder = Path(directory)
        os.chown(folder, 0, 0)
        os.chmod(folder, 0o755)
        for name in list(dirs):
            p = folder / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                if matches(
                    rel, [".git", *config["protected_paths"], *config["inaccessible_paths"]]
                ):
                    raise ValueError("Protected paths must not be symlinks")
                dirs.remove(name)
                continue
            if matches(rel, [".git", *config["inaccessible_paths"]]):
                os.chown(p, 0, 0)
                os.chmod(p, 0o700)
                dirs.remove(name)
        for name in files:
            p = folder / name
            if p.is_symlink():
                rel = p.relative_to(root).as_posix()
                if matches(
                    rel, [".git", *config["protected_paths"], *config["inaccessible_paths"]]
                ):
                    raise ValueError("Protected paths must not be symlinks")
                continue
            info = p.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Unsupported special or hard-linked repository file")
            rel = p.relative_to(root).as_posix()
            hidden = matches(rel, [".git", *config["inaccessible_paths"]])
            writable = (
                not hidden
                and matches(rel, config["writable_paths"])
                and not matches(rel, config["protected_paths"])
            )
            os.chown(p, 0, config["workload_gid"] if writable else 0)
            os.chmod(
                p,
                (0o600 if hidden else 0o664 if writable else 0o644)
                | (info.st_mode & 0o111 if not hidden else 0),
            )
    if config.get("verification_enabled"):
        bundle = Path("/opt/perfpilot-verification")
        os.chown(bundle, 0, 0)
        os.chmod(bundle, 0o755)
        for entry in bundle.iterdir():
            os.chown(entry, 0, 0)
            os.chmod(entry, 0o444)
    os.chmod("/root", 0o700)
    os.chmod(CONTROL, 0o700)
    (CONTROL / "inbox").mkdir(mode=0o700, exist_ok=True)
    # Reject writable interpreter/helper dependencies for the chosen workload identity.
    runtime = Path(config["python_executable"]).resolve(strict=True)
    for p in [runtime, *runtime.parents]:
        info = p.stat()
        if info.st_uid == config["workload_uid"] or info.st_mode & 0o002:
            raise ValueError("Runtime path is writable by workload")
        if info.st_gid == config["workload_gid"] and info.st_mode & 0o020:
            raise ValueError("Runtime path is group writable by workload")


def dispatch(request: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    root = config["repository_dir"]
    action = request["action"]
    if action in {"prepare_report", "read_report"}:
        if not config.get("verification_enabled"):
            raise ValueError("Verification capability is disabled")
        handle = request["handle"]
        if not re.fullmatch(r"[a-f0-9]{32}", handle):
            raise ValueError("Invalid report handle")
        # Exclusive root-owned directory: workload can write the file, never replace it.
        folder = Path("/tmp") / ("perfpilot-report-" + handle)
        if action == "prepare_report":
            folder.mkdir(mode=0o755)
            fd = os.open(
                str(folder / "report.json"),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o660,
            )
            try:
                os.fchown(fd, 0, config["workload_gid"])
                os.fchmod(fd, 0o660)
            finally:
                os.close(fd)
            return {"path": str(folder / "report.json")}
        return {"content": read_bytes(str(folder), "report.json", config["report_limit"]).decode()}
    if action == "read":
        path = check_policy(request["path"], config)
        return {"content": read_bytes(root, path, config["max_file_bytes"]).decode("utf-8")}
    if action == "write":
        path = check_policy(request["path"], config, write=True)
        original = read_bytes(root, path, config["max_file_bytes"])
        try:
            write_bytes(root, path, request["content"].encode(), config["max_file_bytes"])
        except Exception:
            try:
                write_bytes(root, path, original, config["max_file_bytes"])
                if read_bytes(root, path, config["max_file_bytes"]) != original:
                    raise ValueError("Restore verification failed")
            except Exception:
                return {"fatal": True, "error": "File restore failed; container must be discarded"}
            raise
        return {"ok": True}
    if action == "patch":
        return apply_patch(request["patch"], config)
    if action == "cwd":
        path = relative_path(request["path"], allow_root=True)
        if matches(path, [".git", *config["inaccessible_paths"]]):
            raise ValueError("Working directory is inaccessible")
        fd = open_relative(root, path, directory=True)
        os.close(fd)
        return {"cwd": str(Path(root) / path)}
    raise ValueError("Unknown helper operation")


def main() -> None:
    config = json.loads((CONTROL / "config.json").read_text())
    if sys.argv[1] == "prepare":
        prepare(config)
        return
    request_id = sys.argv[1]
    if not re.fullmatch(r"[a-f0-9]{32}", request_id):
        raise ValueError("Invalid request identifier")
    request_file = CONTROL / "inbox" / (request_id + ".json")
    try:
        request = json.loads(request_file.read_text())
        response = dispatch(request, config)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        response = {"error": str(error)[:1024], "kind": type(error).__name__}
    finally:
        request_file.unlink(missing_ok=True)
    print(json.dumps(response))


if __name__ == "__main__":
    main()
