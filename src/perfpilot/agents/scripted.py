"""Scripted offline responses for the approved local fixture only. Never live inference.

The responses are fixed in advance. Tool calls use scripted arguments but are executed by the
host workflow, so their results, denials and journal entries are real.
"""

from __future__ import annotations

import difflib
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel

from perfpilot.retrieval.engine import RetrievalIndex
from perfpilot.schemas.profiling import ProfileResult

FIXTURE_PATH = "src/algorithmic.py"


class FakeProvider:
    """Offline scripted provider accepted by the workflow without live approval."""

    provider_name = "scripted_fixture"
    model = "scripted-fixture-responses"

    def __init__(self, index: RetrievalIndex, profile: ProfileResult) -> None:
        chunks = [c for c in index.chunks if c.qualified_name == "unique_members"]
        if not chunks or chunks[0].path != FIXTURE_PATH or profile.report is None:
            raise ValueError("Scripted responses exist only for the approved local fixture")
        self.index = index
        self.profile = profile
        self.chunk = chunks[0]
        self.requests = 0

    async def respond(
        self,
        prompt: str,
        schema: type[BaseModel],
        tool: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
        tool_names: list[str],
        max_tools: int,
        max_requests: int,
    ) -> BaseModel:
        self.requests += 1
        chunk = self.chunk
        if schema.__name__ == "InvestigationResult":
            for name, query in (("get_profile", ""), ("read_source", chunk.id)):
                if name in tool_names:
                    await tool(name, {"query": query})
            assert self.profile.report is not None
            function_id = next(
                f.identity.id
                for f in self.profile.report.functions
                if f.identity.name == "unique_members"
            )
            return schema.model_validate(
                {
                    "bottleneck": "Repeated linear membership on integer inputs",
                    "observations": ["Membership scans the growing list"],
                    "hypotheses": [
                        {
                            "id": "fixture-h1",
                            "observation": "Repeated membership",
                            "mechanism": "Use a hash table for plain integers",
                            "risk": "Preserve equality and unhashable inputs",
                            "function_ids": [function_id],
                            "chunk_ids": [chunk.id],
                        }
                    ],
                    "uncertainty": "Scripted fixture finding",
                    "termination_reason": "fixture",
                }
            )
        if "read_source" in tool_names:
            await tool("read_source", {"query": chunk.id})
        old = next(f.content for f in self.index.snapshot.files if f.path == chunk.path)
        new = old.replace(
            "    seen = []\n",
            "    items = list(items)\n"
            "    if all(type(item) is int for item in items):\n"
            "        return list(dict.fromkeys(items))\n"
            "    seen = []\n",
        )
        diff = f"diff --git a/{FIXTURE_PATH} b/{FIXTURE_PATH}\n" + "".join(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                new.splitlines(keepends=True),
                fromfile=f"a/{FIXTURE_PATH}",
                tofile=f"b/{FIXTURE_PATH}",
            )
        )
        return schema.model_validate(
            {
                "hypothesis_id": "fixture-h1",
                "rationale": "Fast path for ordinary integers",
                "patch": diff,
                "preservation": "Generic equality fallback remains",
                "risks": "None",
            }
        )
