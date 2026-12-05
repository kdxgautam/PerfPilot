"""Deterministic AST identities and bounded original-source windows; no execution."""

from __future__ import annotations

import ast
import hashlib
import re
from bisect import bisect_right
from typing import Any

from perfpilot.retrieval.snapshot import digest
from perfpilot.schemas.retrieval import CodeChunk, RetrievalConfig, SourceSnapshot

VERSION = "ast-v1.2"
# Line ends recognized by the tokenizer and ast. str.splitlines also splits on form
# feed, \x1c-\x1e, \x85, \u2028 and \u2029, which would shift line offsets.
LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+\Z")


def source_lines(text: str) -> list[str]:
    return LINE.findall(text)


def line_starts(text: str) -> list[int]:
    offsets = [0]
    for line in source_lines(text):
        offsets.append(offsets[-1] + len(line))
    return offsets


def bounded(text: str, size: int) -> str:
    return text.encode()[:size].decode("utf-8", "ignore")


def chunk_snapshot(
    snapshot: SourceSnapshot, cfg: RetrievalConfig
) -> tuple[list[CodeChunk], list[dict[str, str]]]:
    chunks: list[CodeChunk] = []
    skipped: list[dict[str, str]] = []
    for file in snapshot.files:
        try:
            tree = ast.parse(file.content, filename=file.path)
        except (SyntaxError, ValueError, RecursionError) as error:
            skipped.append({"path": file.path, "reason": type(error).__name__})
            continue
        lines = source_lines(file.content)
        offsets = line_starts(file.content)
        module = file.path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
        imports = "".join(
            "".join(lines[n.lineno - 1 : n.end_lineno])
            for n in tree.body
            if isinstance(n, (ast.Import, ast.ImportFrom))
        )

        def emit(
            node: ast.AST,
            name: str,
            qual: str,
            parent: str | None,
            kind: str,
            start: int,
            end: int,
            context: str,
            definition: tuple[int, int] | None = None,
        ) -> None:
            ds, de = definition or (start, end)
            defid = digest(
                [
                    snapshot.id,
                    file.path,
                    qual,
                    ds,
                    de,
                    "class" if kind == "class_attributes" else kind,
                ]
            )
            signature = ""
            doc = None
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                doc = ast.get_docstring(node, clean=False)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    signature = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
                    signature += node.name + "(" + ast.unparse(node.args) + ")"
                    if node.returns is not None:
                        signature += " -> " + ast.unparse(node.returns)
                else:
                    signature = (
                        "class "
                        + node.name
                        + "("
                        + ", ".join(ast.unparse(b) for b in node.bases)
                        + ")"
                    )
                signature = bounded(signature, cfg.context_bytes)
            a, stop = offsets[start - 1], offsets[end]
            while a < stop:
                source = bounded(file.content[a:stop], cfg.chunk_bytes)
                b = a + len(source)
                if b < stop:
                    newline = source.rfind("\n")
                    if newline > len(source) // 2:
                        b = a + newline + 1
                        source = file.content[a:b]
                if b <= a:
                    raise ValueError("Chunk window cannot advance")
                item = CodeChunk(
                    id=digest([VERSION, defid, a, b, source]),
                    definition_id=defid,
                    snapshot_id=snapshot.id,
                    revision=snapshot.revision,
                    path=file.path,
                    module=module,
                    qualified_name=qual,
                    name=name,
                    kind=kind,
                    start_line=bisect_right(offsets, a),
                    end_line=bisect_right(offsets, b - 1),
                    start_offset=a,
                    end_offset=b,
                    definition_start=ds,
                    definition_end=de,
                    parent=parent,
                    signature=signature,
                    docstring=bounded(doc, cfg.context_bytes) if doc else None,
                    source=source,
                    context=bounded(context, cfg.context_bytes),
                    content_hash=hashlib.sha256(source.encode()).hexdigest(),
                    editable=file.editable,
                )
                chunks.append(item)
                if len(chunks) > cfg.max_chunks:
                    raise ValueError("Chunk count limit exceeded")
                if b == stop:
                    break
                overlap = int(len(source) * cfg.overlap_fraction)
                a = max(a + 1, b - overlap)

        def visit(body: list[ast.stmt], parent: str | None, parent_context: str) -> None:
            for node in body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    name = node.name
                    qual = f"{parent}.{name}" if parent else name
                    start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                    end = node.end_lineno or node.lineno
                    header = "".join(lines[start - 1 : min(end, node.body[0].lineno - 1)])
                    doc = ast.get_docstring(node, clean=False) or ""
                    context = (
                        "Parent/signature: "
                        + header
                        + "\n"
                        + bounded(doc, 256)
                        + "\n"
                        + parent_context
                    )
                    if isinstance(node, ast.ClassDef):
                        # Class overview excludes method bodies.
                        class_end = node.body[0].lineno - 1
                        if (
                            isinstance(node.body[0], ast.Expr)
                            and isinstance(node.body[0].value, ast.Constant)
                            and isinstance(node.body[0].value.value, str)
                        ):
                            class_end = node.body[0].end_lineno or node.body[0].lineno
                        emitted = {(start, max(start, class_end))}
                        emit(
                            node,
                            name,
                            qual,
                            parent,
                            "class",
                            start,
                            max(start, class_end),
                            parent_context,
                            (start, end),
                        )
                        for child in node.body:
                            if isinstance(child, (ast.Assign, ast.AnnAssign)):
                                span = child.lineno, child.end_lineno or child.lineno
                                # Same-line statements (e.g. `class Meta: x = 1`) would
                                # repeat an emitted window under the same chunk id.
                                if span in emitted:
                                    continue
                                emitted.add(span)
                                emit(
                                    child,
                                    name,
                                    qual,
                                    parent,
                                    "class_attributes",
                                    span[0],
                                    span[1],
                                    context,
                                    (start, end),
                                )
                    else:
                        emit(
                            node,
                            name,
                            qual,
                            parent,
                            "async_function"
                            if isinstance(node, ast.AsyncFunctionDef)
                            else "function",
                            start,
                            end,
                            parent_context,
                        )
                    visit(node.body, qual, bounded(context, cfg.context_bytes))
                else:
                    # Definitions nested in control-flow still belong to the enclosing scope.
                    for field in ("body", "orelse", "finalbody"):
                        child_body = getattr(node, field, None)
                        if isinstance(child_body, list):
                            visit(child_body, parent, parent_context)
                    for handler in getattr(node, "handlers", []):
                        visit(handler.body, parent, parent_context)
                    for case in getattr(node, "cases", []):  # match statements
                        visit(case.body, parent, parent_context)

        visit(tree.body, None, bounded(imports, cfg.context_bytes))
        blocks: list[list[ast.stmt]] = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                blocks.append([])
            else:
                if not blocks:
                    blocks.append([])
                blocks[-1].append(node)
        for block in blocks:
            if block:
                emit(
                    block[0],
                    "<module>",
                    "<module>",
                    None,
                    "module",
                    block[0].lineno,
                    block[-1].end_lineno or block[-1].lineno,
                    "",
                )
    if len({c.id for c in chunks}) != len(chunks):
        raise ValueError("Duplicate chunk identity")
    return sorted(chunks, key=lambda c: (c.path, c.start_offset, c.kind, c.id)), skipped


def lookup(
    chunks: list[CodeChunk],
    *,
    chunk_id: str | None = None,
    path: str | None = None,
    line: int | None = None,
    symbol: str | None = None,
) -> list[CodeChunk]:
    found = [
        c
        for c in chunks
        if (chunk_id is None or c.id == chunk_id)
        and (path is None or c.path == path)
        and (
            symbol is None
            or symbol in {c.name, c.qualified_name, c.module + "." + c.qualified_name}
        )
    ]
    if line is not None:
        found = [c for c in found if c.definition_start <= line <= c.definition_end]
        if found:
            width = min(c.definition_end - c.definition_start for c in found)
            found = [c for c in found if c.definition_end - c.definition_start == width]
            containing = [c for c in found if c.start_line <= line <= c.end_line]
            if containing:
                found = containing
    return sorted(found, key=lambda c: (c.path, c.definition_start, c.start_offset, c.id))


def distribution(chunks: list[CodeChunk]) -> dict[str, Any]:
    sizes = sorted(len(c.representation().encode()) for c in chunks)
    return {
        "chunks": len(chunks),
        "definitions": len({c.definition_id for c in chunks}),
        "representation_bytes": sum(sizes),
        "estimated_tokens": (sum(sizes) + 3) // 4,
        "conservative_tokens": sum(sizes) + 128 * len(chunks),
        "bytes_percentiles": {
            str(p): sizes[int((len(sizes) - 1) * p / 100)] if sizes else 0
            for p in [0, 50, 90, 95, 99, 100]
        },
    }
