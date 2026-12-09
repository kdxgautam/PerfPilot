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
import httpx
import openai
from google import genai
from google.auth.credentials import Credentials
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

_HTTPX2_TRANSIENT: tuple[type[BaseException], ...] = ()
try:  # google-genai may use the httpx2 fork, whose classes are distinct from httpx's.
    import httpx2

    _HTTPX2_TRANSIENT = (httpx2.TimeoutException, httpx2.ConnectError, httpx2.RemoteProtocolError)
except ImportError:  # pragma: no cover - depends on the installed SDK transport
    pass

# Match the OpenAI adapter's per-call and per-response-chain tool output bounds.
MAX_TOOL_RESPONSE_BYTES = 16 * 1024
MAX_TOOL_HISTORY_BYTES = 48 * 1024
RETRY_BACKOFF_SECONDS = 1.0
# A provider-requested wait (Retry-After) longer than this is not waited out; the error is raised.
MAX_RETRY_AFTER_SECONDS = 60.0
GENERIC_TOOL_DESCRIPTION = "Read bounded, approved performance or source evidence"
TOOL_DESCRIPTIONS = {
    "get_profile": (
        "Return the top runtime functions for an empty runtime_id, or one function for an exact "
        "runtime reference (FN-<run>-<number>) as shown in supplied evidence."
    ),
    "get_call_context": (
        "Return caller and callee edges for one exact runtime reference (FN-<run>-<number>). "
        "Never a source or definition reference, path or prose."
    ),
    "lookup_symbol": (
        "Find source chunks by a symbol name, such as a Python function name. "
        "Returns SRC and DEF references."
    ),
    "read_source": (
        "Read one exact source reference (SRC-<run>-<number>) or definition reference "
        "(DEF-<run>-<number>) as shown in supplied evidence. Append @<decimal offset> to "
        "continue. Pass one reference only, with no path or description."
    ),
    "search_code": "Search approved source using a short natural-language query.",
}
TOOL_ARGUMENTS = {
    "get_profile": "runtime_id",
    "get_call_context": "runtime_id",
    "lookup_symbol": "symbol",
    "read_source": "source_ref",
    "search_code": "query",
}
# Investigation schemas that receive the exhausted-tools instruction (M19 adds a wire schema).
INVESTIGATION_SCHEMAS = frozenset({"InvestigationResult", "InvestigationResultReviewed"})
EXHAUSTED_TOOLS_INSTRUCTION = (
    " Tool access is exhausted. Cite only FN and SRC references whose content was already "
    "supplied. If the evidence is insufficient, return hypotheses=[] and "
    "termination_reason='insufficient_evidence'. Do not invent findings."
)

_OPENAI_RETRYABLE: tuple[type[BaseException], ...] = (
    TimeoutError,
    openai.APITimeoutError,
    openai.APIConnectionError,
    openai.InternalServerError,
)
_GEMINI_RETRYABLE: tuple[type[BaseException], ...] = (
    TimeoutError,
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
    genai_errors.ServerError,
    *_HTTPX2_TRANSIENT,
)


class LedgerRefused(ValueError):
    """The ledger refused a reservation before any request was sent."""


def openai_retryable(error: BaseException) -> bool:
    """Transport timeouts, connection failures and 5xx only; never 429 or other 4xx."""
    if isinstance(error, (ValueError, asyncio.CancelledError)):
        return False
    return isinstance(error, _OPENAI_RETRYABLE)


def gemini_retryable(error: BaseException) -> bool:
    """Transport timeouts, connection failures and 5xx only; never ClientError (4xx)."""
    if isinstance(error, (ValueError, asyncio.CancelledError, genai_errors.ClientError)):
        return False
    return isinstance(error, _GEMINI_RETRYABLE)


class RetryingProvider(Protocol):
    requests: int
    retries: int
    can_request: Callable[[], bool] | None
    on_retry: Callable[[str, dict[str, Any]], Awaitable[None]] | None


async def _emit(provider: RetryingProvider, event: str, payload: dict[str, Any]) -> None:
    if provider.on_retry is not None:
        await provider.on_retry(event, payload)


async def call_with_retry(
    provider: RetryingProvider,
    attempt: Callable[[], Awaitable[Any]],
    *,
    retry_limit: int,
    retryable: Callable[[BaseException], bool],
    retry_delay: Callable[[BaseException], float | None] | None = None,
) -> Any:
    """Run one logical request with bounded transport retries.

    Every physical attempt reserves its own ledger row inside ``attempt``. A retry is made
    only while ``provider.requests < retry_limit``, the deadline allows it and the ledger
    accepts the new reservation; otherwise the triggering error is raised unchanged.
    Cancellation is never caught, including during backoff. ``retry_delay`` (optional) returns
    a provider-requested wait such as Retry-After; a wait above ``MAX_RETRY_AFTER_SECONDS``
    skips the retry. Without it the fixed backoff applies, as before.
    """
    retries_used = 0
    failure: Exception | None = None
    while True:
        try:
            return await attempt()
        except LedgerRefused:
            if failure is None:
                raise
            await _skip(provider, "budget", failure)
            raise failure from None
        except Exception as error:
            if not retryable(error):
                raise
            failure = error
        reason = _skip_reason(provider, retry_limit)
        if reason is None and retries_used >= provider.retries:
            reason = "retries_exhausted"
        if reason is not None:
            await _skip(provider, reason, failure)
            raise failure
        delay = RETRY_BACKOFF_SECONDS
        payload: dict[str, Any] = {}
        if retry_delay is not None:
            wanted = retry_delay(failure)
            if wanted is not None:
                if wanted > MAX_RETRY_AFTER_SECONDS:
                    await _skip(provider, "retry_after_too_long", failure)
                    raise failure
                delay = max(delay, wanted)
            payload["delay_seconds"] = delay
        retries_used += 1
        await _emit(
            provider,
            "model_retry",
            {"attempt": retries_used + 1, "error_type": type(failure).__name__, **payload},
        )
        await asyncio.sleep(delay)
        reason = _skip_reason(provider, retry_limit)
        if reason is not None:
            await _skip(provider, reason, failure)
            raise failure


def _skip_reason(provider: RetryingProvider, retry_limit: int) -> str | None:
    if provider.requests >= retry_limit:
        return "request_limit"
    if provider.can_request is not None and not provider.can_request():
        return "deadline"
    return None


async def _skip(provider: RetryingProvider, reason: str, error: BaseException) -> None:
    await _emit(
        provider, "model_retry_skipped", {"reason": reason, "error_type": type(error).__name__}
    )


def final_retry_limit(provider: Any, max_requests: int) -> int:
    """A final-request retry may exceed the phase cap only under an explicit ceiling."""
    if provider.request_ceiling is None:
        return max_requests
    return int(min(provider.request_ceiling, max_requests + provider.retries))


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
            raise LedgerRefused("LLM financial budget exhausted")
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
        self.retries = 1
        self.request_ceiling: int | None = None
        self.usage: list[dict[str, int]] = []
        self.can_request: Callable[[], bool] | None = None
        self.on_tool_denied: Callable[[str, str, str], Awaitable[None]] | None = None
        self.on_retry: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None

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
                description=TOOL_DESCRIPTIONS.get(name, GENERIC_TOOL_DESCRIPTION),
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
                retry_limit=max_requests - 1,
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
        if exhausted and schema.__name__ in INVESTIGATION_SCHEMAS:
            final_instruction += EXHAUSTED_TOOLS_INSTRUCTION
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
            retry_limit=final_retry_limit(self, max_requests),
        )
        if not response.text:
            raise ValueError("Missing structured model output")
        return schema.model_validate(json.loads(response.text))

    async def _call(
        self,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
        retry_limit: int | None = None,
    ) -> Any:
        """One logical request; ``retry_limit=None`` disables transport retry."""
        if retry_limit is None:
            return await self._attempt(contents, config)
        return await call_with_retry(
            self,
            lambda: self._attempt(contents, config),
            retry_limit=retry_limit,
            retryable=gemini_retryable,
        )

    async def _attempt(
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
