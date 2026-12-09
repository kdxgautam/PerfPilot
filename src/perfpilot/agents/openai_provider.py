"""Explicit OpenAI Responses adapter for the existing optimization workflow."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from openai import AsyncOpenAI
from pydantic import BaseModel

from perfpilot.agents.provider import (
    EXHAUSTED_TOOLS_INSTRUCTION,
    INVESTIGATION_SCHEMAS,
    TOOL_ARGUMENTS,
    TOOL_DESCRIPTIONS,
    call_with_retry,
    final_retry_limit,
    open_ledger,
    openai_retryable,
    reserve_request,
)

MAX_TOOL_RESPONSE_BYTES = 16 * 1024
MAX_TOOL_HISTORY_BYTES = 48 * 1024


def _logged_argument(name: str, raw: Any) -> str:
    """Parse arguments for denial logging only; fall back to the raw string."""
    argument_name = TOOL_ARGUMENTS.get(name)
    try:
        arguments = json.loads(raw)
    except (TypeError, ValueError):
        arguments = None
    if (
        argument_name is not None
        and isinstance(arguments, dict)
        and set(arguments) == {argument_name}
        and isinstance(arguments[argument_name], str)
    ):
        return str(arguments[argument_name])[:200]
    return str(raw)[:200]


class OpenAIProvider:
    """Stateless manual tool loop; construct only after source approval."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "gpt-6.2-sol",
        ledger: Path = Path("artifacts/llm-ledger.sqlite"),
        run_limit: float = 10,
        cumulative_limit: float = 20,
        client: Any = None,
    ) -> None:
        if model != "gpt-6.2-sol":
            raise ValueError("Only the priced GPT-6.2 Sol contract is supported")
        if not api_key:
            raise ValueError("OpenAI API key required")
        self.db = open_ledger(ledger)
        self.client = client or AsyncOpenAI(api_key=api_key, max_retries=0, timeout=90)
        self.model = model
        self.provider_name = "openai"
        self.run_id = uuid.uuid4().hex
        self.run_limit = run_limit
        self.cumulative_limit = cumulative_limit
        self.requests = 0
        self.retries = 1
        self.request_ceiling: int | None = None
        self.usage: list[dict[str, int]] = []
        self.can_request: Callable[[], bool] | None = None
        self.on_tool_denied: Callable[[str, str, str], Awaitable[None]] | None = None
        self.on_retry: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None

    async def close(self) -> None:
        await self.client.close()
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
        history: list[Any] = [{"role": "user", "content": prompt}]
        declarations: list[Any] = [
            {
                "type": "function",
                "name": name,
                "description": TOOL_DESCRIPTIONS[name],
                "parameters": {
                    "type": "object",
                    "properties": {
                        TOOL_ARGUMENTS[name]: {
                            "type": "string",
                            "description": TOOL_DESCRIPTIONS[name],
                        }
                    },
                    "required": [TOOL_ARGUMENTS[name]],
                    "additionalProperties": False,
                },
                "strict": True,
            }
            for name in tool_names
        ]
        used = 0
        tool_bytes = 0
        exhausted = max_tools == 0
        while declarations and not exhausted and self.requests < max_requests - 1:
            response = await self._call(history, retry_limit=max_requests - 1, tools=declarations)
            history.extend(response.output)
            calls = [item for item in response.output if item.type == "function_call"]
            if not calls:
                break
            for call in calls:
                reason = ""
                if exhausted or used >= max_tools:
                    reason = "tool_budget_exhausted"
                elif call.name not in tool_names:
                    used += 1
                    reason = "unknown_tool"
                else:
                    used += 1
                    try:
                        arguments = json.loads(call.arguments)
                    except (TypeError, ValueError):
                        reason = "invalid_tool_arguments"
                    else:
                        argument_name = TOOL_ARGUMENTS[call.name]
                        if (
                            not isinstance(arguments, dict)
                            or set(arguments) != {argument_name}
                            or not isinstance(arguments[argument_name], str)
                        ):
                            reason = "invalid_tool_arguments"
                if reason:
                    result: dict[str, Any] = {
                        "error": reason,
                        "remaining_tools": max(0, max_tools - used),
                    }
                else:
                    try:
                        result = await tool(call.name, {"query": arguments[argument_name]})
                    except Exception as error:
                        reason = f"tool_execution_failed:{type(error).__name__}"
                        result = {"error": reason, "remaining_tools": max(0, max_tools - used)}
                try:
                    output = json.dumps(result, ensure_ascii=True)
                except (TypeError, ValueError):
                    reason = "tool_result_invalid"
                    output = json.dumps(
                        {"error": reason, "remaining_tools": max(0, max_tools - used)}
                    )
                if (
                    len(output.encode()) > MAX_TOOL_RESPONSE_BYTES
                    or tool_bytes + len(output.encode()) > MAX_TOOL_HISTORY_BYTES
                ):
                    reason = "tool_response_budget_exhausted"
                    result = {"error": reason, "remaining_tools": 0}
                    output = json.dumps(result)
                tool_bytes += len(output.encode())
                if reason and self.on_tool_denied is not None:
                    await self.on_tool_denied(
                        call.name[:100], _logged_argument(call.name, call.arguments), reason
                    )
                history.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.call_id,
                        "output": output,
                    }
                )
                if reason in {"tool_budget_exhausted", "tool_response_budget_exhausted"}:
                    exhausted = True
            exhausted = exhausted or used >= max_tools
        if self.requests >= max_requests:
            raise ValueError("Model request budget exhausted")
        final_instruction = "Return the final structured result now using only supplied evidence."
        if exhausted and schema.__name__ in INVESTIGATION_SCHEMAS:
            final_instruction += EXHAUSTED_TOOLS_INSTRUCTION
        history.append({"role": "user", "content": final_instruction})
        response = await self._call(
            history,
            retry_limit=final_retry_limit(self, max_requests),
            text={
                "format": {
                    "type": "json_schema",
                    "name": schema.__name__.lower(),
                    "strict": True,
                    "schema": schema.model_json_schema(),
                }
            },
        )
        if not response.output_text:
            raise ValueError("Missing structured model output")
        return schema.model_validate(json.loads(response.output_text))

    async def _call(
        self, history: list[Any], retry_limit: int | None = None, **options: Any
    ) -> Any:
        """One logical request; ``retry_limit=None`` disables transport retry."""
        if retry_limit is None:
            return await self._attempt(history, **options)
        return await call_with_retry(
            self,
            lambda: self._attempt(history, **options),
            retry_limit=retry_limit,
            retryable=openai_retryable,
        )

    async def _attempt(self, history: list[Any], **options: Any) -> Any:
        if self.can_request is not None and not self.can_request():
            raise ValueError("Deadline reserve prevents another model request")
        payload = [
            item.model_dump(mode="json", exclude_none=True) if hasattr(item, "model_dump") else item
            for item in history
        ]
        input_bound = len(json.dumps({"input": payload, **options}, default=str).encode())
        if input_bound > 96 * 1024:
            raise ValueError("Model context exceeds configured bound")
        # The input reservation uses the highest applicable cache-write rate.
        reservation = (input_bound + 4096) * 5 / 1_000_000 + 8192 * 10 / 1_000_000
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
            response = await self.client.responses.create(
                model=self.model,
                input=history,
                reasoning={"effort": "medium"},
                max_output_tokens=8192,
                include=["reasoning.encrypted_content"],
                store=False,
                **options,
            )
        usage = response.usage
        if usage is not None:
            input_tokens = usage.input_tokens or 0
            output_tokens = usage.output_tokens or 0
            details = usage.input_tokens_details
            cached = (getattr(details, "cached_tokens", 0) or 0) if details else 0
            writes = (getattr(details, "cache_write_tokens", 0) or 0) if details else 0
            write_details = getattr(details, "cache_write_tokens_details", None)
            thirty = (getattr(write_details, "ttl_30m_tokens", 0) or 0) if write_details else 0
            twelve = (getattr(write_details, "ttl_12h_tokens", 0) or 0) if write_details else 0
            ordinary = max(0, input_tokens - cached - writes)
            actual = (
                ordinary * 2
                + cached * 0.1
                + thirty * 2.5
                + (twelve + max(0, writes - thirty - twelve)) * 5
                + output_tokens * 10
            ) / 1_000_000
            reasoning = getattr(usage.output_tokens_details, "reasoning_tokens", 0) or 0
            self.usage.append(
                {"input": input_tokens, "output": output_tokens, "thinking": reasoning}
            )
            self.db.execute("UPDATE attempts SET settled=? WHERE id=?", (actual, attempt))
            self.db.commit()
        if response.status != "completed":
            reason = getattr(response.incomplete_details, "reason", response.status)
            raise ValueError(f"Model response incomplete: {reason}")
        return response
