"""Read-only source export; standalone Python 3.10, never imports repository code."""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import sys
import tokenize
from typing import Any


def collect(root: str, settings: dict[str, Any], policy: Any) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    total = 0
    seen: set[str] = set()
    cfg = settings["policy"]
    excluded = [
        ".git",
        *cfg["protected_paths"],
        *cfg["inaccessible_paths"],
        *settings["source_excludes"],
    ]

    def walk(path: str) -> None:
        nonlocal total
        path = policy.relative_path(path)
        if policy.matches(path, excluded):
            skipped.append({"path": path, "reason": "excluded policy or source rule"})
            return
        try:
            fd = policy.open_relative(root, path, directory=True)
        except (OSError, ValueError):
            skipped.append({"path": path, "reason": "unsafe or missing directory"})
            return
        try:
            entries = sorted(os.listdir(fd))
            for name in entries:
                rel = policy.relative_path(path + "/" + name)
                if policy.matches(rel, excluded):
                    skipped.append({"path": rel, "reason": "excluded policy or source rule"})
                    continue
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    walk(rel)
                    continue
                if not name.endswith(".py") or rel in seen:
                    continue
                seen.add(rel)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    skipped.append({"path": rel, "reason": "nonregular file or link"})
                    continue
                if info.st_size > settings["max_file_bytes"]:
                    skipped.append({"path": rel, "reason": "file size limit"})
                    continue
                policy.check_policy(rel, cfg)
                with os.fdopen(policy.open_relative(root, rel), "rb") as stream:
                    before = os.fstat(stream.fileno())
                    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                        raise ValueError("File changed during export")
                    data = stream.read(settings["max_file_bytes"] + 1)
                    after = os.fstat(stream.fileno())
                if len(data) > settings["max_file_bytes"] or (
                    before.st_size,
                    before.st_mtime_ns,
                    before.st_ino,
                ) != (after.st_size, after.st_mtime_ns, after.st_ino):
                    raise ValueError("File changed or exceeded limit during export")
                total += len(data)
                if total > settings["max_source_bytes"] or len(files) >= settings["max_files"]:
                    raise ValueError("Source corpus limit exceeded")
                try:
                    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
                    text = data.decode(encoding)
                except (UnicodeError, SyntaxError):
                    skipped.append({"path": rel, "reason": "unsupported source encoding"})
                    continue
                editable = True
                try:
                    policy.check_policy(rel, cfg, write=True)
                except ValueError:
                    editable = False
                files.append(
                    {
                        "path": rel,
                        "content": text,
                        "encoding": encoding,
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "byte_count": len(data),
                        "lines": len(text.splitlines()),
                        "editable": editable,
                    }
                )
        finally:
            os.close(fd)

    for path in sorted(settings["source_roots"]):
        walk(path)
    return {
        "complete": True,
        "files": sorted(files, key=lambda f: f["path"]),
        "skipped": skipped,
        "bytes": total,
    }


def main() -> None:
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent))
    import source_policy  # type: ignore[import-not-found]

    settings = json.loads(Path(__file__).with_name("settings.json").read_text())
    result = collect(os.getcwd(), settings, source_policy)
    raw = json.dumps(result, ensure_ascii=True, allow_nan=False).encode()
    if len(raw) > settings["export_bytes"]:
        raise ValueError("Serialized source export limit exceeded")
    with open(sys.argv[1], "wb") as stream:
        stream.write(raw)


if __name__ == "__main__":
    main()
