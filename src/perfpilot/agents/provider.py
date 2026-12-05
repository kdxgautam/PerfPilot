"""One explicit Vertex AI model adapter; no automatic tool execution."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

import google.auth
from google import genai
from google.auth.credentials import Credentials
from google.genai import types
from pydantic import BaseModel

# Match the OpenAI adapter's per-call and per-response-chain tool output bounds.
MAX_TOOL_RESPONSE_BYTES = 16 * 1024
MAX_TOOL_HISTORY_BYTES = 48 * 1024


def open_ledger(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE IF NOT EXISTS attempts "
        "(id TEXT PRIMARY KEY, run TEXT, reserved REAL, settled REAL)"
    )
    columns = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
    if "provider" not in columns:
        db.execute("ALTER TABLE attempts ADD COLUMN provider TEXT")
    if "model" not in columns:
        db.execute("ALTER TABLE attempts ADD COLUMN model TEXT")
    db.execute(
        "UPDATE attempts SET provider='gemini', model='gemini-4-neon' WHERE provider IS NULL"
    )
    db.commit()
    return db


def reserve_request(
    db: sqlite3.Connection,
    *,
    run_id: str,
    reservation: float,
    run_limit: float,
    cumulative_limit: float,
    provider: str,
    model: str,
) -> str:
    attempt = uuid.uuid4().hex
    db.execute("BEGIN IMMEDIATE")
    try:
        total = db.execute(
            "SELECT coalesce(sum(coalesce(settled,reserved)),0) FROM attempts"
        ).fetchone()[0]
        run = db.execute(
            "SELECT coalesce(sum(coalesce(settled,reserved)),0) FROM attempts WHERE run=?",
            (run_id,),
        ).fetchone()[0]
        if total + reservation > cumulative_limit or run + reservation > run_limit:
            raise ValueError("LLM financial budget exhausted")
        db.execute(
            "INSERT INTO attempts(id,run,reserved,settled,provider,model) VALUES(?,?,?,NULL,?,?)",
            (attempt, run_id, reservation, provider, model),
        )
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return attempt


class ModelProvider(Protocol):
    requests: int

    async def respond(
        self,
        prompt: str,
        schema: type[BaseModel],
        tool: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
        tool_names: list[str],
        max_tools: int,
        max_requests: int,
    ) -> BaseModel: ...


class GeminiProvider:
    """Vertex-only. Construct after the operator approves source transmission."""

    def __init__(
        self,
        project: str,
        *,
        model: str = "gemini-4-neon",
        location: str = "global",
        ledger: Path = Path("artifacts/llm-ledger.sqlite"),
        run_limit: float = 10,
        cumulative_limit: float = 20,
        credentials: Credentials | None = None,
    ) -> None:
        if model != "gemini-4-neon" or location != "global":
            raise ValueError("Only the priced global Gemini 4 Neon contract is supported")
        if credentials is None:
            credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"],
                quota_project_id=project,
            )
        elif credentials.quota_project_id != project:
            raise ValueError("Vertex credentials must use the configured quota project")
        self.db = open_ledger(ledger)
        self.run_id = uuid.uuid4().hex
        self.run_limit = run_limit
        self.cumulative_limit = cumulative_limit
        self.client = genai.Client(
            vertexai=True,
            project=project,
            location=location,
            credentials=credentials,
            http_options=types.HttpOptions(
                timeout=90_000, retry_options=types.HttpRetryOptions(attempts=1)
            ),
        )
        self.model = model
        self.provider_name = "gemini"
        self.requests = 0
        self.usage: list[dict[str, int]] = []
        self.can_request: Callable[[], bool] | None = None
        self.on_tool_denied: Callable[[str, str, str], Awaitable[None]] | None = None

    async def close(self) -> None:
        await self.client.aio.aclose()
        self.db.close()

    def budget(self) -> dict[str, float | int]:
        settled, exposure, unknown = self.db.execute(
            "SELECT coalesce(sum(settled),0),"
            "coalesce(sum(coalesce(settled,reserved)),0),"
            "sum(settled IS NULL) FROM attempts"
        ).fetchone()
        return {
            "estimated_settled_usd": settled,
            "estimated_exposure_usd": exposure,
            "unknown_charges": unknown or 0,
        }

    async def respond(
        self,
        prompt: str,
        schema: type[BaseModel],
        tool: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
        tool_names: list[str],
        max_tools: int,
        max_requests: int,
    ) -> BaseModel:
        contents: list[types.Content] = [
            types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
        ]
        declarations = [
            types.FunctionDeclaration(
                name=name,
                description="Read bounded, approved performance or source evidence",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={"query": types.Schema(type=types.Type.STRING)},
                ),
            )
            for name in tool_names
        ]
        used = 0
        tool_bytes = 0
        exhausted = max_tools == 0
        while declarations and not exhausted and self.requests < max_requests - 1:
            response = await self._call(
                contents,
                types.GenerateContentConfig(
                    tools=[types.Tool(function_declarations=declarations)],
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                    thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM),
                    max_output_tokens=8192,
                ),
            )
            candidate = (response.candidates or [None])[0]
            if candidate is None or candidate.content is None:
                raise ValueError("Missing model output")
            # Preserve the full content, including opaque thought signatures.
            contents.append(candidate.content)
            calls = [p.function_call for p in candidate.content.parts or [] if p.function_call]
            if not calls:
                break
            responses: list[types.Part] = []
            for call in calls:
                name = str(call.name)
                args = dict(call.args or {})
                reason = ""
                if exhausted or used >= max_tools:
                    # Every call ID still gets a response; the batch never aborts the run.
                    reason = "tool_budget_exhausted"
                    result: dict[str, Any] = {"error": reason, "remaining_tools": 0}
                else:
                    used += 1
                    result = await tool(name, args)
                try:
                    size = len(json.dumps(result, ensure_ascii=True).encode())
                except (TypeError, ValueError):
                    reason = "tool_result_invalid"
                    result = {"error": reason, "remaining_tools": max(0, max_tools - used)}
                    size = len(json.dumps(result).encode())
                if size > MAX_TOOL_RESPONSE_BYTES or tool_bytes + size > MAX_TOOL_HISTORY_BYTES:
                    reason = "tool_response_budget_exhausted"
                    result = {"error": reason, "remaining_tools": 0}
                    size = len(json.dumps(result).encode())
                tool_bytes += size
                if reason and self.on_tool_denied is not None:
                    await self.on_tool_denied(name[:100], str(args.get("query", ""))[:200], reason)
                responses.append(
                    types.Part.from_function_response(name=name, response=result, id=call.id)
                )
                if reason in {"tool_budget_exhausted", "tool_response_budget_exhausted"}:
                    exhausted = True
            contents.append(types.Content(role="user", parts=responses))
            exhausted = exhausted or used >= max_tools
        if self.requests >= max_requests:
            raise ValueError("Model request budget exhausted")
        final_instruction = "Return the final structured result now."
        if exhausted and schema.__name__ == "InvestigationResult":
            final_instruction += (
                " Tool access is exhausted. Cite only runtime and source IDs already supplied. "
                "If the evidence is insufficient, return hypotheses=[] and "
                "termination_reason='insufficient_evidence'. Do not invent findings."
            )
        contents.append(
            types.Content(role="user", parts=[types.Part.from_text(text=final_instruction)])
        )
        response = await self._call(
            contents,
            types.GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=schema.model_json_schema(),
                thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM),
                max_output_tokens=8192,
            ),
        )
        if not response.text:
            raise ValueError("Missing structured model output")
        return schema.model_validate(json.loads(response.text))

    async def _call(
        self, contents: list[types.Content], config: types.GenerateContentConfig
    ) -> Any:
        if self.can_request is not None and not self.can_request():
            raise ValueError("Deadline reserve prevents another model request")
        input_bound = sum(len(str(c.model_dump(mode="json")).encode()) for c in contents)
        if input_bound > 96 * 1024:
            raise ValueError("Model context exceeds configured bound")
        reservation = (input_bound + 4096) * 3 / 1_000_000 + 8192 * 15 / 1_000_000
        attempt = reserve_request(
            self.db,
            run_id=self.run_id,
            reservation=reservation,
            run_limit=self.run_limit,
            cumulative_limit=self.cumulative_limit,
            provider=self.provider_name,
            model=self.model,
        )
        self.requests += 1
        async with asyncio.timeout(90):
            response = await self.client.aio.models.generate_content(
                model=self.model, contents=contents, config=config
            )
        usage = response.usage_metadata
        if usage:
            self.usage.append(
                {
                    "input": usage.prompt_token_count or 0,
                    "tool_input": getattr(usage, "tool_use_prompt_token_count", 0) or 0,
                    "output": usage.candidates_token_count or 0,
                    "thinking": usage.thoughts_token_count or 0,
                }
            )
            actual = (
                (
                    (usage.prompt_token_count or 0)
                    + (getattr(usage, "tool_use_prompt_token_count", 0) or 0)
                )
                * 3
                + ((usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)) * 15
            ) / 1_000_000
            self.db.execute("UPDATE attempts SET settled=? WHERE id=?", (actual, attempt))
            self.db.commit()
        if any(
            candidate.finish_reason == types.FinishReason.MAX_TOKENS
            for candidate in response.candidates or []
        ):
            raise ValueError("Model output limit reached")
        return response
