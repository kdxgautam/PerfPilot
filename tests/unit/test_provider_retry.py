"""Deterministic transport-retry and ledger accounting tests for both model providers."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import openai
import pytest
from google.genai import errors as genai_errors
from google.genai import types
from google.oauth2.credentials import Credentials

from perfpilot.agents import provider as provider_module
from perfpilot.agents.openai_provider import OpenAIProvider
from perfpilot.agents.provider import (
    GeminiProvider,
    LedgerRefused,
    gemini_retryable,
    openai_retryable,
)
from perfpilot.schemas.optimization import CandidateProposal

KINDS = ["openai", "gemini"]
REQUEST = httpx.Request("POST", "https://offline.invalid")
PROPOSAL = json.dumps(
    {"hypothesis_id": "h", "rationale": "r", "patch": "p", "preservation": "s", "risks": ""}
)
FINAL_PREFIX = "Return the final structured result now"


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(provider_module, "RETRY_BACKOFF_SECONDS", 0)


class Transport:
    """Scripted SDK call: values are returned, exceptions raised, callables awaited."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        result = self.outputs.pop(0)
        if callable(result):
            result = await result()
        if isinstance(result, BaseException):
            raise result
        return result


class Item:
    def __init__(self, kind, **values):
        self.type = kind
        self.values = values
        for name, value in values.items():
            setattr(self, name, value)

    def model_dump(self, **kwargs):
        return {"type": self.type, **self.values}


def openai_usage():
    return SimpleNamespace(
        input_tokens=100,
        output_tokens=20,
        input_tokens_details=SimpleNamespace(
            cached_tokens=0, cache_write_tokens=0, cache_write_tokens_details=None
        ),
        output_tokens_details=SimpleNamespace(reasoning_tokens=10),
    )


def gemini_usage():
    return SimpleNamespace(prompt_token_count=10, candidates_token_count=2, thoughts_token_count=3)


def make(kind, tmp_path, outputs, **limits):
    transport = Transport(outputs)
    ledger = tmp_path / "ledger.sqlite"
    if kind == "openai":

        async def close():
            return None

        client = SimpleNamespace(responses=SimpleNamespace(create=transport), close=close)
        provider = OpenAIProvider("offline-key", ledger=ledger, client=client, **limits)
    else:
        provider = GeminiProvider(
            "offline-project",
            ledger=ledger,
            credentials=Credentials(token="offline", quota_project_id="offline-project"),
            **limits,
        )
        provider.client.aio.models.generate_content = transport
    events = []

    async def on_retry(name, payload):
        events.append((name, payload))

    provider.on_retry = on_retry
    return provider, transport, events


def ok(kind, text=PROPOSAL):
    if kind == "openai":
        return SimpleNamespace(
            output=[], output_text=text, usage=openai_usage(), status="completed"
        )
    return SimpleNamespace(
        usage_metadata=gemini_usage(),
        candidates=[SimpleNamespace(finish_reason=types.FinishReason.STOP)],
        text=text,
    )


def tool_round(kind, *calls):
    """A response requesting tools; ``calls`` are (name, argument value) pairs."""
    if kind == "openai":
        output = [Item("reasoning", encrypted_content="opaque")]
        output += [
            Item(
                "function_call",
                name=name,
                arguments=json.dumps({_argument(name): value}),
                call_id=f"call-{number}",
            )
            for number, (name, value) in enumerate(calls)
        ]
        return SimpleNamespace(output=output, usage=openai_usage(), status="completed")
    content = types.Content(
        role="model",
        parts=[
            types.Part(
                function_call=types.FunctionCall(
                    id=f"call-{number}", name=name, args={"query": value}
                ),
                thought_signature=b"signature",
            )
            for number, (name, value) in enumerate(calls)
        ],
    )
    return SimpleNamespace(
        usage_metadata=gemini_usage(),
        candidates=[SimpleNamespace(content=content, finish_reason=types.FinishReason.STOP)],
    )


def _argument(name):
    return {"read_source": "source_ref", "get_profile": "runtime_id"}[name]


async def direct_call(kind, provider, retry_limit):
    if kind == "openai":
        return await provider._call([{"role": "user", "content": "hello"}], retry_limit=retry_limit)
    return await provider._call(
        [types.Content(role="user", parts=[types.Part(text="hello")])],
        types.GenerateContentConfig(max_output_tokens=8192),
        retry_limit=retry_limit,
    )


def model_input(kind, call):
    return call["input"] if kind == "openai" else call["contents"]


def final_instructions(kind, call):
    if kind == "openai":
        return [
            item
            for item in call["input"]
            if isinstance(item, dict)
            and item.get("role") == "user"
            and item["content"].startswith(FINAL_PREFIX)
        ]
    return [
        content
        for content in call["contents"]
        if content.role == "user" and (content.parts[0].text or "").startswith(FINAL_PREFIX)
    ]


def rows(provider):
    return [row[0] for row in provider.db.execute("SELECT settled FROM attempts ORDER BY rowid")]


async def read_tool(executed):
    async def tool(name, args):
        executed.append((name, args["query"]))
        return {"value": args["query"]}

    return tool


# --- R10/R16: one retry of the final structured request ---------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_final_request_timeout_then_success_keeps_exact_accounting(tmp_path, kind):
    provider, transport, events = make(
        kind,
        tmp_path,
        [tool_round(kind, ("read_source", "SRC-a1b2c3-001")), TimeoutError(), ok(kind)],
    )
    executed = []
    result = await provider.respond(
        "prompt", CandidateProposal, await read_tool(executed), ["read_source"], 1, 3
    )
    assert result.hypothesis_id == "h"
    assert executed == [("read_source", "SRC-a1b2c3-001")]
    assert provider.requests == len(transport.calls) == 3
    settled = rows(provider)
    assert len(settled) == 3
    assert settled[0] is not None  # tool round
    assert settled[1] is None and settled[2] is not None  # the one logical final request
    assert events == [("model_retry", {"attempt": 2, "error_type": "TimeoutError"})]
    assert len(final_instructions(kind, transport.calls[-1])) == 1
    assert model_input(kind, transport.calls[1]) is model_input(kind, transport.calls[2])
    assert provider.budget()["unknown_charges"] == 1
    await provider.close()


# --- Eligibility --------------------------------------------------------------------------


def openai_status(error_type, code):
    return error_type("offline", response=httpx.Response(code, request=REQUEST), body=None)


def gemini_status(error_type, code):
    return error_type(code, {"error": {"code": code, "message": "offline", "status": "X"}})


RETRYABLE = [
    ("openai", openai.APIConnectionError(request=REQUEST)),
    ("openai", openai.APITimeoutError(request=REQUEST)),
    ("openai", openai_status(openai.InternalServerError, 500)),
    ("openai", TimeoutError()),
    ("gemini", gemini_status(genai_errors.ServerError, 503)),
    ("gemini", httpx.ReadTimeout("offline", request=REQUEST)),
    ("gemini", httpx.ConnectError("offline", request=REQUEST)),
    ("gemini", httpx.RemoteProtocolError("offline", request=REQUEST)),
    ("gemini", TimeoutError()),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "error"), RETRYABLE, ids=[f"{k}-{type(e).__name__}" for k, e in RETRYABLE]
)
async def test_transport_errors_are_retried_once(tmp_path, kind, error):
    provider, transport, events = make(kind, tmp_path, [error, ok(kind)])
    await direct_call(kind, provider, retry_limit=5)
    assert len(transport.calls) == provider.requests == 2
    assert rows(provider)[0] is None and rows(provider)[1] is not None
    assert events == [("model_retry", {"attempt": 2, "error_type": type(error).__name__})]
    await provider.close()


NOT_RETRYABLE = [
    ("openai", openai_status(openai.RateLimitError, 429)),
    ("openai", openai_status(openai.AuthenticationError, 401)),
    ("openai", openai_status(openai.PermissionDeniedError, 403)),
    ("openai", openai_status(openai.BadRequestError, 400)),
    ("openai", openai_status(openai.NotFoundError, 404)),
    ("openai", openai_status(openai.UnprocessableEntityError, 422)),
    ("gemini", gemini_status(genai_errors.ClientError, 429)),
    ("gemini", gemini_status(genai_errors.ClientError, 400)),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "error"),
    NOT_RETRYABLE,
    ids=[f"{k}-{type(e).__name__}-{getattr(e, 'code', '')}" for k, e in NOT_RETRYABLE],
)
async def test_client_errors_are_not_retried(tmp_path, kind, error):
    provider, transport, events = make(kind, tmp_path, [error, ok(kind)])
    with pytest.raises(type(error)) as raised:
        await direct_call(kind, provider, retry_limit=5)
    assert raised.value is error
    assert len(transport.calls) == provider.requests == 1
    assert rows(provider) == [None]
    assert events == []
    await provider.close()


@pytest.mark.asyncio
async def test_incomplete_openai_response_is_not_retried(tmp_path):
    incomplete = SimpleNamespace(
        output=[],
        output_text="",
        usage=openai_usage(),
        status="incomplete",
        incomplete_details=SimpleNamespace(reason="max_output_tokens"),
    )
    provider, transport, events = make("openai", tmp_path, [incomplete, ok("openai")])
    with pytest.raises(ValueError, match="incomplete"):
        await direct_call("openai", provider, retry_limit=5)
    assert len(transport.calls) == 1 and events == []
    await provider.close()


@pytest.mark.asyncio
async def test_gemini_max_tokens_is_not_retried(tmp_path):
    truncated = SimpleNamespace(
        usage_metadata=gemini_usage(),
        candidates=[SimpleNamespace(finish_reason=types.FinishReason.MAX_TOKENS)],
        text="",
    )
    provider, transport, events = make("gemini", tmp_path, [truncated, ok("gemini")])
    with pytest.raises(ValueError, match="output limit"):
        await direct_call("gemini", provider, retry_limit=5)
    assert len(transport.calls) == 1 and events == []
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "text", "match"),
    [
        ("openai", "", "Missing structured model output"),  # refusal / missing output
        ("openai", "not json", "Expecting value"),
        ("gemini", "not json", "Expecting value"),
    ],
)
async def test_invalid_structured_output_is_not_retried(tmp_path, kind, text, match):
    provider, transport, events = make(kind, tmp_path, [ok(kind, text), ok(kind)])
    with pytest.raises(ValueError, match=match):
        await provider.respond("prompt", CandidateProposal, await read_tool([]), [], 0, 5)
    assert len(transport.calls) == provider.requests == 1
    assert events == []
    await provider.close()


def test_eligibility_predicates_reject_values_and_cancellation():
    for predicate in (openai_retryable, gemini_retryable):
        assert predicate(TimeoutError())
        assert not predicate(ValueError("Deadline reserve prevents another model request"))
        assert not predicate(LedgerRefused("LLM financial budget exhausted"))
        assert not predicate(asyncio.CancelledError())
        assert not predicate(RuntimeError("other"))
    assert not openai_retryable(gemini_status(genai_errors.ServerError, 503))
    assert not gemini_retryable(openai_status(openai.InternalServerError, 500))
    assert isinstance(LedgerRefused("x"), ValueError)


# --- R11: financial ineligibility of the retry --------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_retry_refused_by_ledger_raises_original_error(tmp_path, kind):
    # One reservation is about $0.10 (OpenAI) or $0.14 (Gemini); a second does not fit.
    first = TimeoutError("offline transport")
    provider, transport, events = make(kind, tmp_path, [first, ok(kind)], run_limit=0.2)
    with pytest.raises(TimeoutError) as raised:
        await direct_call(kind, provider, retry_limit=5)
    assert raised.value is first
    assert len(transport.calls) == provider.requests == 1
    assert rows(provider) == [None]
    assert events == [
        ("model_retry", {"attempt": 2, "error_type": "TimeoutError"}),
        ("model_retry_skipped", {"reason": "budget", "error_type": "TimeoutError"}),
    ]
    await provider.close()


# --- R12: deadline ------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_no_retry_when_deadline_forbids_at_decision_time(tmp_path, kind):
    provider, transport, events = make(kind, tmp_path, [TimeoutError(), ok(kind)])
    checks = []

    def can_request():
        checks.append(True)
        return len(checks) == 1  # the first attempt is allowed, the retry is not

    provider.can_request = can_request
    with pytest.raises(TimeoutError):
        await direct_call(kind, provider, retry_limit=5)
    assert len(transport.calls) == 1
    assert events == [("model_retry_skipped", {"reason": "deadline", "error_type": "TimeoutError"})]
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_deadline_expiring_during_backoff_prevents_second_attempt(
    tmp_path, kind, monkeypatch
):
    first = TimeoutError("offline transport")
    provider, transport, events = make(kind, tmp_path, [first, ok(kind)])
    state = {"open": True, "slept": 0}
    real_sleep = asyncio.sleep

    async def fake_sleep(delay, *args, **kwargs):
        state["slept"] += 1
        state["open"] = False
        await real_sleep(0)

    monkeypatch.setattr(provider_module.asyncio, "sleep", fake_sleep)
    provider.can_request = lambda: state["open"]
    with pytest.raises(TimeoutError) as raised:
        await direct_call(kind, provider, retry_limit=5)
    assert raised.value is first
    assert state["slept"] == 1
    assert len(transport.calls) == provider.requests == 1
    assert rows(provider) == [None]
    assert events == [
        ("model_retry", {"attempt": 2, "error_type": "TimeoutError"}),
        ("model_retry_skipped", {"reason": "deadline", "error_type": "TimeoutError"}),
    ]
    await provider.close()


# --- R13: request limits ------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_tool_round_retry_may_not_consume_final_slot(tmp_path, kind):
    provider, transport, events = make(kind, tmp_path, [TimeoutError(), ok(kind)])
    with pytest.raises(TimeoutError):
        await provider.respond(
            "prompt", CandidateProposal, await read_tool([]), ["read_source"], 1, 2
        )
    assert len(transport.calls) == provider.requests == 1
    assert events == [
        ("model_retry_skipped", {"reason": "request_limit", "error_type": "TimeoutError"})
    ]
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_final_request_at_phase_cap_without_ceiling_is_not_retried(tmp_path, kind):
    provider, transport, events = make(kind, tmp_path, [TimeoutError(), ok(kind)])
    with pytest.raises(TimeoutError):
        await provider.respond("prompt", CandidateProposal, await read_tool([]), [], 0, 1)
    assert len(transport.calls) == provider.requests == 1
    assert events[-1][1]["reason"] == "request_limit"
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_final_request_ceiling_allows_one_retry_beyond_phase_cap(tmp_path, kind):
    provider, transport, events = make(kind, tmp_path, [TimeoutError(), ok(kind)])
    provider.request_ceiling = 10
    result = await provider.respond("prompt", CandidateProposal, await read_tool([]), [], 0, 1)
    assert result.hypothesis_id == "h"
    assert len(transport.calls) == provider.requests == 2
    assert [name for name, _ in events] == ["model_retry"]
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("retries", "ceiling", "expected_calls"),
    [
        (1, 10, 2),  # never beyond max_requests + retries
        (3, 2, 2),  # never beyond request_ceiling
        (2, 10, 3),
        (2, 1, 1),  # ceiling already reached by the first attempt
    ],
)
async def test_final_retries_are_bounded_by_ceiling_and_retries(
    tmp_path, kind, retries, ceiling, expected_calls
):
    provider, transport, events = make(kind, tmp_path, [TimeoutError() for _ in range(5)])
    provider.retries = retries
    provider.request_ceiling = ceiling
    with pytest.raises(TimeoutError):
        await provider.respond("prompt", CandidateProposal, await read_tool([]), [], 0, 1)
    assert len(transport.calls) == provider.requests == expected_calls
    assert provider.requests <= min(ceiling, 1 + retries)
    assert rows(provider) == [None] * expected_calls
    assert [name for name, _ in events].count("model_retry") == expected_calls - 1
    assert events[-1][0] == "model_retry_skipped"
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_retry_count_is_per_logical_request(tmp_path, kind):
    second = TimeoutError("second")
    provider, transport, events = make(kind, tmp_path, [TimeoutError("first"), second])
    with pytest.raises(TimeoutError) as raised:
        await direct_call(kind, provider, retry_limit=10)
    assert raised.value is second  # the latest attempt's error, unchanged
    assert len(transport.calls) == 2
    assert events[-1] == (
        "model_retry_skipped",
        {"reason": "retries_exhausted", "error_type": "TimeoutError"},
    )
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_call_without_retry_limit_never_retries(tmp_path, kind):
    provider, transport, events = make(kind, tmp_path, [TimeoutError(), ok(kind)])
    with pytest.raises(TimeoutError):
        await direct_call(kind, provider, retry_limit=None)
    assert len(transport.calls) == 1 and events == []
    await provider.close()


# --- R14: cancellation --------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_cancellation_during_backoff_propagates(tmp_path, kind, monkeypatch):
    monkeypatch.setattr(provider_module, "RETRY_BACKOFF_SECONDS", 30)
    provider, transport, events = make(kind, tmp_path, [TimeoutError(), ok(kind)])
    announced = asyncio.Event()

    async def on_retry(name, payload):
        events.append((name, payload))
        announced.set()

    provider.on_retry = on_retry
    task = asyncio.create_task(direct_call(kind, provider, retry_limit=5))
    await announced.wait()
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(transport.calls) == provider.requests == 1
    assert rows(provider) == [None]
    assert [name for name, _ in events] == ["model_retry"]
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_cancellation_during_second_attempt_leaves_rows_unresolved(tmp_path, kind):
    started = asyncio.Event()

    async def hang():
        started.set()
        await asyncio.Event().wait()

    provider, transport, events = make(kind, tmp_path, [TimeoutError(), hang, ok(kind)])
    task = asyncio.create_task(direct_call(kind, provider, retry_limit=5))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(transport.calls) == provider.requests == 2
    assert rows(provider) == [None, None]
    assert provider.budget()["estimated_settled_usd"] == 0
    assert [name for name, _ in events] == ["model_retry"]
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_cancelled_attempt_is_never_retried(tmp_path, kind):
    provider, transport, events = make(kind, tmp_path, [asyncio.CancelledError(), ok(kind)])
    with pytest.raises(asyncio.CancelledError):
        await direct_call(kind, provider, retry_limit=5)
    assert len(transport.calls) == 1 and rows(provider) == [None] and events == []
    await provider.close()


# --- Tool loop retry ----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_tool_round_retry_runs_tools_once_and_keeps_history_order(tmp_path, kind):
    tool_response = tool_round(kind, ("read_source", "SRC-a1b2c3-001"))
    provider, transport, events = make(kind, tmp_path, [TimeoutError(), tool_response, ok(kind)])
    executed = []
    await provider.respond(
        "prompt", CandidateProposal, await read_tool(executed), ["read_source"], 1, 3
    )
    assert executed == [("read_source", "SRC-a1b2c3-001")]
    assert len(transport.calls) == provider.requests == 3
    assert rows(provider)[0] is None and None not in rows(provider)[1:]
    assert [name for name, _ in events] == ["model_retry"]
    final = model_input(kind, transport.calls[-1])
    if kind == "openai":
        assert final[0] == {"role": "user", "content": "prompt"}
        assert [getattr(item, "type", None) or item.get("type") for item in final[1:4]] == [
            "reasoning",
            "function_call",
            "function_call_output",
        ]
        assert final[1] is tool_response.output[0] and final[2] is tool_response.output[1]
        assert final[3]["call_id"] == "call-0"
        assert len(final) == 5
    else:
        assert final[1] is tool_response.candidates[0].content
        assert final[2].parts[0].function_response.id == "call-0"
        assert len(final) == 4
    assert len(final_instructions(kind, transport.calls[-1])) == 1
    await provider.close()


# --- Denial logging and descriptions ------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_budget_denial_logs_parsed_reference(tmp_path, kind):
    provider, transport, _ = make(
        kind,
        tmp_path,
        [
            tool_round(kind, ("get_profile", ""), ("get_profile", "FN-a1b2c3-001")),
            ok(kind),
        ],
    )
    denied = []

    async def on_denied(name, query, reason):
        denied.append((name, query, reason))

    provider.on_tool_denied = on_denied
    await provider.respond("prompt", CandidateProposal, await read_tool([]), ["get_profile"], 1, 3)
    assert denied == [("get_profile", "FN-a1b2c3-001", "tool_budget_exhausted")]
    await provider.close()


@pytest.mark.asyncio
async def test_unparseable_denial_logs_raw_arguments(tmp_path):
    bad = SimpleNamespace(
        output=[Item("function_call", name="read_source", arguments="{", call_id="c")],
        usage=openai_usage(),
        status="completed",
    )
    provider, _, _ = make("openai", tmp_path, [bad, ok("openai")])
    denied = []

    async def on_denied(name, query, reason):
        denied.append((query, reason))

    provider.on_tool_denied = on_denied
    await provider.respond("prompt", CandidateProposal, await read_tool([]), ["read_source"], 1, 3)
    assert denied == [("{", "invalid_tool_arguments")]
    await provider.close()


@pytest.mark.asyncio
async def test_gemini_declarations_use_shared_reference_descriptions(tmp_path):
    text_only = SimpleNamespace(
        usage_metadata=gemini_usage(),
        candidates=[
            SimpleNamespace(
                content=types.Content(role="model", parts=[types.Part(text="done")]),
                finish_reason=types.FinishReason.STOP,
            )
        ],
    )
    provider, transport, _ = make("gemini", tmp_path, [text_only, ok("gemini")])
    await provider.respond(
        "prompt", CandidateProposal, await read_tool([]), ["read_source", "custom"], 1, 3
    )
    declarations = transport.calls[0]["config"].tools[0].function_declarations
    assert declarations[0].description == provider_module.TOOL_DESCRIPTIONS["read_source"]
    assert "SRC-<run>-<number>" in declarations[0].description
    assert declarations[1].description == provider_module.GENERIC_TOOL_DESCRIPTION
    assert all("64" not in text for text in provider_module.TOOL_DESCRIPTIONS.values())
    await provider.close()
