"""Superlinked (SIE Serverless) generation through its OpenAI-compatible chat completions API.

Model-configurable: every behavior and price comes from an operator-approved ``ModelContract``.
The adapter keeps the same contract as the OpenAI and Gemini adapters: a bounded manual tool
loop, a final strict ``json_schema`` request, one ledger reservation per physical request,
bounded transport retries (``call_with_retry``), deadline checks and cancellation.

Accounting. Every physical request is admitted by the combined Superlinked ceiling (SIE store
plus LLM ledger, under one cross-ledger lock) and then reserved in the LLM ledger. Settlement
uses only the authoritative ``X-SIE-Credits-Debited`` header; documented not-run refusals settle
at $0; anything else, including a success without a billing header, stays unresolved at the full
reservation. A debited charge above the reservation or above the contract price stops live work.

Private reasoning. Reasoning text returned by the provider is replayed to the provider within
the same tool loop (some thinking models require it) and is never stored: the sanitized
``billing`` records keep only its presence and length. Construct only after operator approval.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx
import openai
from openai import AsyncOpenAI
from pydantic import BaseModel

from perfpilot.agents.combined_budget import CombinedCeiling
from perfpilot.agents.model_contract import CREDIT_USD, SUPERLINKED_URL, ModelContract
from perfpilot.agents.patch_lines import (
    LINES_INSTRUCTION,
    CandidateProposalLines,
    canonical_proposal,
)
from perfpilot.agents.provider import (
    EXHAUSTED_TOOLS_INSTRUCTION,
    INVESTIGATION_SCHEMAS,
    MAX_TOOL_HISTORY_BYTES,
    MAX_TOOL_RESPONSE_BYTES,
    TOOL_ARGUMENTS,
    TOOL_DESCRIPTIONS,
    LedgerRefused,
    call_with_retry,
    final_retry_limit,
    open_ledger,
    reserve_request,
)
from perfpilot.schemas.optimization import CandidateProposal

MAX_INPUT_BYTES = 96 * 1024
# Documented pre-admission refusals: nothing ran and nothing was billed.
NOT_BILLED_STATUSES = {400, 401, 402, 403, 404, 413, 422, 429}
# 503 codes that mean the request did not run and carry Retry-After (docs: cloud/retries).
RETRY_AFTER_CODES = {"PROVISIONING", "MODEL_LOADING", "KEY_STATE_UNAVAILABLE"}
# The model ran (parse error) or the answer cannot change (load failure): never resend.
NOT_RETRYABLE_CODES = {
    "MODEL_OUTPUT_PARSE_ERROR",
    "PARALLEL_TOOL_CALLS_VIOLATED",
    "MODEL_LOAD_FAILED",
}
DEFAULT_RETRY_AFTER_SECONDS = 5.0  # documented wait when Retry-After is not whole seconds
REASONING_FIELDS = ("reasoning_content", "reasoning")
# Billing and routing headers whose values are kept in sanitized evidence.
EVIDENCE_HEADERS = (
    "x-sie-credits-debited",
    "x-sie-credits-debited-decimal",
    "x-sie-error-code",
    "x-sie-request-id",
    "x-sie-units-input-tokens",
    "x-sie-units-cached-input-tokens",
    "x-sie-units-output-tokens",
    "x-sie-upstream",
)


def _headers(error: BaseException) -> httpx.Headers:
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    return headers if isinstance(headers, httpx.Headers) else httpx.Headers(headers or {})


def _code(error: BaseException) -> str:
    header = _headers(error).get("x-sie-error-code")
    if header:
        return str(header).upper()
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        inner = body.get("error", body)
        if isinstance(inner, dict) and isinstance(inner.get("code"), str):
            return str(inner["code"]).upper()
    return ""


def superlinked_retryable(error: BaseException) -> bool:
    """Timeouts, connection failures, 5xx and Retry-After 503s; never 429, 4xx, a 503 after a
    relay attempt (it may have run), a model output parse error or a model load failure."""
    if isinstance(error, (ValueError, asyncio.CancelledError)):
        return False
    if isinstance(error, openai.APIStatusError):
        headers = _headers(error)
        if "x-sie-fallback-error" in headers:
            return False
        code = _code(error)
        if error.status_code == 503:
            return code in RETRY_AFTER_CODES and "retry-after" in headers
        if error.status_code in (500, 502, 504):
            return code not in NOT_RETRYABLE_CODES
        return False
    return isinstance(error, (TimeoutError, openai.APITimeoutError, openai.APIConnectionError))


def retry_after_seconds(error: BaseException) -> float | None:
    """The provider-requested wait for a Retry-After response, in seconds."""
    if not isinstance(error, openai.APIStatusError):
        return None
    value = _headers(error).get("retry-after")
    if value is None:
        return None
    text = value.strip()
    return float(text) if text.isascii() and text.isdigit() else DEFAULT_RETRY_AFTER_SECONDS


def _not_run(error: BaseException) -> bool:
    """True when Superlinked documents that the request did not run (so it is not billed)."""
    status = getattr(error, "status_code", None)
    if status is None or "x-sie-fallback-error" in _headers(error):
        return False
    if status in NOT_BILLED_STATUSES:
        return True
    return status == 503 and _code(error) in RETRY_AFTER_CODES


def credits_usd(headers: Any) -> float | None:
    for name in ("x-sie-credits-debited-decimal", "x-sie-credits-debited"):
        value = headers.get(name) if headers is not None else None
        if value is None:
            continue
        try:
            credits = Decimal(str(value))
        except InvalidOperation:
            continue
        if credits.is_finite() and credits >= 0:
            return float(credits * Decimal(str(CREDIT_USD)))
    return None


def _arguments(name: str, raw: Any) -> str | None:
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    key = TOOL_ARGUMENTS.get(name)
    if isinstance(parsed, dict) and key and set(parsed) == {key} and isinstance(parsed[key], str):
        return str(parsed[key])
    return None


def reasoning_of(message: Any) -> tuple[str, str] | None:
    """The provider's reasoning field and text, if the message carries one."""
    extra = getattr(message, "model_extra", None) or {}
    for name in REASONING_FIELDS:
        value = getattr(message, name, None) or extra.get(name)
        if isinstance(value, str) and value:
            return name, value
    return None


def _header_evidence(headers: Any) -> dict[str, Any]:
    names = sorted({str(k).lower() for k in headers.keys()}) if headers is not None else []
    return {
        "sie_header_names": [n for n in names if n.startswith("x-sie-")],
        **{n: headers.get(n) for n in EVIDENCE_HEADERS if headers.get(n) is not None},
    }


class SuperlinkedProvider:
    """Stateless manual tool loop over /v1/chat/completions for one approved model contract."""

    def __init__(
        self,
        api_key: str,
        contract: ModelContract,
        *,
        combined: CombinedCeiling,
        ledger: Path = Path("artifacts/llm-ledger.sqlite"),
        run_limit: float = 10,
        cumulative_limit: float = 20,
        client: Any = None,
        base_url: str = SUPERLINKED_URL,
    ) -> None:
        if not api_key:
            raise ValueError("Superlinked API key required")
        if base_url.rstrip("/") != SUPERLINKED_URL:
            raise ValueError("Only the approved Superlinked endpoint is supported")
        if combined.llm_ledger.resolve() != ledger.resolve():
            raise ValueError("Combined ceiling must guard this provider's LLM ledger")
        self.contract = contract
        self.combined = combined
        self.db = open_ledger(ledger)
        self.client = client or AsyncOpenAI(
            api_key=api_key,
            base_url=SUPERLINKED_URL + "/v1",
            max_retries=0,
            timeout=contract.request_timeout_seconds,
        )
        self.model = contract.model
        # The workflow sizes its deadline gates from the provider's physical request timeout.
        self.request_timeout_seconds = float(contract.request_timeout_seconds)
        self.provider_name = "superlinked"
        self.run_id = uuid.uuid4().hex
        self.run_limit = run_limit
        self.cumulative_limit = cumulative_limit
        self.requests = 0
        self.retries = 1
        self.last_cost_usd: float | None = None
        self.request_ceiling: int | None = None
        self.usage: list[dict[str, int]] = []
        # Sanitized per-attempt billing and timing records; never contains message content.
        self.billing: list[dict[str, Any]] = []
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
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        declarations = [
            {
                "type": "function",
                "function": {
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
                },
            }
            for name in tool_names
        ]
        used = 0
        tool_bytes = 0
        exhausted = max_tools == 0
        while declarations and not exhausted and self.requests < max_requests - 1:
            response = await self._call(
                messages,
                retry_limit=max_requests - 1,
                reasoning=self.contract.reasoning_effort,
                tools=declarations,
                tool_choice="auto",
                parallel_tool_calls=True,
            )
            choice = response.choices[0]
            if choice.finish_reason == "length":
                raise ValueError("Model output limit reached")
            message = choice.message
            calls = list(message.tool_calls or [])
            assistant: dict[str, Any] = {"role": "assistant", "content": message.content}
            if calls:
                assistant["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.function.name,
                            "arguments": call.function.arguments,
                        },
                    }
                    for call in calls
                ]
                reasoning = reasoning_of(message)
                if reasoning is not None:
                    # Thinking models may require their reasoning back on tool turns.
                    assistant[reasoning[0]] = reasoning[1]
            messages.append(assistant)
            if not calls:
                break
            for call in calls:
                name = str(call.function.name)
                argument = _arguments(name, call.function.arguments)
                reason = ""
                if exhausted or used >= max_tools:
                    reason = "tool_budget_exhausted"
                elif name not in tool_names:
                    used += 1
                    reason = "unknown_tool"
                else:
                    used += 1
                    if argument is None:
                        reason = "invalid_tool_arguments"
                if reason:
                    result: dict[str, Any] = {
                        "error": reason,
                        "remaining_tools": max(0, max_tools - used),
                    }
                else:
                    try:
                        result = await tool(name, {"query": argument})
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
                    output = json.dumps({"error": reason, "remaining_tools": 0})
                tool_bytes += len(output.encode())
                if reason and self.on_tool_denied is not None:
                    logged = argument if argument is not None else str(call.function.arguments)
                    await self.on_tool_denied(name[:100], logged[:200], reason)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": output})
                if reason in {"tool_budget_exhausted", "tool_response_budget_exhausted"}:
                    exhausted = True
            exhausted = exhausted or used >= max_tools
        if self.requests >= max_requests:
            raise ValueError("Model request budget exhausted")
        final_instruction = "Return the final structured result now using only supplied evidence."
        if exhausted and schema.__name__ in INVESTIGATION_SCHEMAS:
            final_instruction += EXHAUSTED_TOOLS_INSTRUCTION
        # Strict JSON output can drop newlines inside one long string, so patches travel as an
        # ordered array of lines and are rebuilt exactly on the host.
        wire: type[BaseModel] = CandidateProposalLines if schema is CandidateProposal else schema
        if wire is not schema:
            final_instruction += LINES_INSTRUCTION
        messages.append({"role": "user", "content": final_instruction})
        # Tool history stays well-formed when the same tools are declared; "none" forbids calls
        # and, unlike a forced tool_choice, combines with response_format.
        tools: dict[str, Any] = (
            {"tools": declarations, "tool_choice": "none"} if declarations else {}
        )
        response = await self._call(
            messages,
            retry_limit=final_retry_limit(self, max_requests),
            reasoning=self.contract.structured_reasoning_effort,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__.lower(),
                    "strict": True,
                    "schema": wire.model_json_schema(),
                },
            },
            **tools,
        )
        choice = response.choices[0]
        if choice.finish_reason != "stop":
            raise ValueError(f"Structured output incomplete: {choice.finish_reason}")
        if not choice.message.content:
            raise ValueError("Missing structured model output")
        parsed = wire.model_validate(json.loads(choice.message.content))
        if isinstance(parsed, CandidateProposalLines):
            return canonical_proposal(parsed)
        return parsed

    async def _call(
        self,
        messages: list[dict[str, Any]],
        retry_limit: int | None = None,
        *,
        reasoning: str | None = None,
        **options: Any,
    ) -> Any:
        """One logical request; ``retry_limit=None`` disables transport retry."""
        if retry_limit is None:
            return await self._attempt(messages, reasoning, **options)
        return await call_with_retry(
            self,
            lambda: self._attempt(messages, reasoning, **options),
            retry_limit=retry_limit,
            retryable=superlinked_retryable,
            retry_delay=retry_after_seconds,
        )

    def _reserve(self, reservation: float) -> str:
        """Admit through the combined ceiling, then reserve, under one cross-ledger lock."""
        with self.combined.admit(reservation, LedgerRefused):
            return reserve_request(
                self.db,
                run_id=self.run_id,
                reservation=reservation,
                run_limit=self.run_limit,
                cumulative_limit=self.cumulative_limit,
                provider=self.provider_name,
                model=self.model,
            )

    async def _attempt(
        self, messages: list[dict[str, Any]], reasoning: str | None, **options: Any
    ) -> Any:
        if self.can_request is not None and not self.can_request():
            raise ValueError("Deadline reserve prevents another model request")
        extra = {"reasoning_effort": reasoning} if reasoning is not None else {}
        input_bound = len(
            json.dumps(
                {
                    "model": self.model,
                    "messages": messages,
                    "max_tokens": self.contract.max_output_tokens,
                    **options,
                    **extra,
                },
                default=str,
            ).encode()
        )
        if input_bound > MAX_INPUT_BYTES:
            raise ValueError("Model context exceeds configured bound")
        reservation = self.contract.reservation_usd(input_bound)
        attempt = self._reserve(reservation)
        self.requests += 1
        record: dict[str, Any] = {
            "phase": "structured" if "response_format" in options else "tool_round",
            "reasoning_effort": reasoning or "model_default",
            "input_bytes": input_bound,
            "max_output_tokens": self.contract.max_output_tokens,
            "reservation_usd": round(reservation, 8),
        }
        self.billing.append(record)
        start = time.monotonic()
        try:
            async with asyncio.timeout(self.contract.request_timeout_seconds):
                create: Any = self.client.chat.completions.with_raw_response.create
                raw = await create(
                    model=self.model,
                    messages=messages,
                    max_tokens=self.contract.max_output_tokens,
                    extra_body=extra or None,
                    **options,
                )
        except BaseException as error:
            record["latency_seconds"] = round(time.monotonic() - start, 3)
            record["error_type"] = type(error).__name__
            record["http_status"] = getattr(error, "status_code", None)
            record["error_code"] = _code(error)
            record.update(_header_evidence(_headers(error)))
            charge = credits_usd(_headers(error)) if isinstance(error, Exception) else None
            if charge is not None:
                self._settle(attempt, charge, record, "credits_header")
                if charge > reservation + 1e-9:
                    raise ValueError("Provider charge exceeded conservative reservation") from error
            elif isinstance(error, Exception) and _not_run(error):
                self._settle(attempt, 0.0, record, "not_run_zero")
            else:
                record["settlement"] = "unresolved"  # full reservation stays held
            raise
        record["latency_seconds"] = round(time.monotonic() - start, 3)
        record["http_status"] = 200
        record.update(_header_evidence(raw.headers))
        response = raw.parse()
        usage = getattr(response, "usage", None)
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        details = getattr(usage, "completion_tokens_details", None)
        thinking = int(getattr(details, "reasoning_tokens", 0) or 0) if details else 0
        cached_details = getattr(usage, "prompt_tokens_details", None)
        cached = int(getattr(cached_details, "cached_tokens", 0) or 0) if cached_details else 0
        price = self.contract.usage_usd(prompt_tokens, completion_tokens)
        record.update(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            reasoning_tokens=thinking,
            cached_tokens=cached,
            usage_reported=usage is not None,
            contract_price_usd=round(price, 8),
        )
        choices = getattr(response, "choices", None) or []
        if choices:
            message = choices[0].message
            reasoning_text = reasoning_of(message)
            record.update(
                finish_reason=choices[0].finish_reason,
                tool_calls=len(getattr(message, "tool_calls", None) or []),
                content_chars=len(getattr(message, "content", None) or ""),
                reasoning_field=reasoning_text[0] if reasoning_text else None,
                reasoning_chars=len(reasoning_text[1]) if reasoning_text else 0,
            )
        if usage is not None:
            self.usage.append(
                {"input": prompt_tokens, "output": completion_tokens, "thinking": thinking}
            )
        charge = credits_usd(raw.headers)
        if charge is None:
            record["settlement"] = "unresolved"  # no authoritative billing information
        else:
            self._settle(attempt, charge, record, "credits_header")
            if charge > reservation + 1e-9:
                # The price basis (published or operator ceiling) was wrong; stop live work.
                raise ValueError("Provider charge exceeded conservative reservation")
            if usage is not None and charge > price * 1.01 + 2 * CREDIT_USD:
                raise ValueError(
                    f"Provider charge exceeded the contract {self.contract.price_basis} price"
                )
        if not choices:
            raise ValueError("Missing model output")
        return response

    def _settle(self, attempt: str, amount: float, record: dict[str, Any], how: str) -> None:
        self.db.execute("UPDATE attempts SET settled=? WHERE id=?", (amount, attempt))
        self.db.commit()
        self.last_cost_usd = round(amount, 8)
        record["settlement"] = how
        record["charge_usd"] = round(amount, 8)
