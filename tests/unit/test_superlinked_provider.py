"""M18 Superlinked generation adapter and model contracts. Every client is a fake; no request
leaves the process."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest

from perfpilot.agents.combined_budget import CombinedCeiling
from perfpilot.agents.model_contract import (
    ModelContract,
    catalog_digest,
    catalog_failures,
    load_contract,
)
from perfpilot.agents.superlinked_provider import (
    SuperlinkedProvider,
    credits_usd,
    superlinked_retryable,
)
from perfpilot.schemas.optimization import CandidateProposal

MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
# Wire form returned by Superlinked models: the patch is an ordered array of lines.
PROPOSAL = {
    "hypothesis_id": "h",
    "rationale": "faster",
    "patch_lines": ["diff"],
    "preservation": "same",
    "risks": "",
}


def entry(**changes):
    data = {
        "name": MODEL,
        "revision": None,
        "context_length": 1_000_000,
        "max_output_tokens": 32_768,
        "capabilities": {
            "tools": True,
            "grammar": ["json_schema"],
            "reasoning": {
                "effort": ["none", "low", "medium", "high", "xhigh", "max"],
                "default_effort": "high",
                "grammar_effort": "none",
            },
        },
        "routing": {"remote_only": True},
        "partner": "deepseek",
        "inputs": ["text"],
        "outputs": ["text"],
        "state": "available",
        "pending_generation": 3,
    }
    data.update(changes)
    return data


def contract(**changes):
    values = {
        "model": MODEL,
        "reasoning_effort": "high",
        "structured_reasoning_effort": "high",
        "max_output_tokens": 4096,
        "price_basis": "published",
        "input_usd_per_million": 0.30,
        "output_usd_per_million": 1.20,
        "price_source": "Superlinked list price",
        "catalog_digest": catalog_digest(entry()),
    }
    values.update(changes)
    return ModelContract(**values)


class Raw:
    def __init__(self, response, headers=None):
        self.response = response
        self.headers = httpx.Headers(headers or {})

    def parse(self):
        return self.response


def completion(*, content=None, calls=None, finish="stop", prompt=1000, completion_tokens=200):
    message = SimpleNamespace(content=content, tool_calls=calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish)],
        usage=SimpleNamespace(
            prompt_tokens=prompt,
            completion_tokens=completion_tokens,
            completion_tokens_details=SimpleNamespace(reasoning_tokens=150),
        ),
    )


def tool_call(call_id, name="read_source", arguments='{"source_ref":"SRC-1"}'):
    return SimpleNamespace(
        id=call_id, function=SimpleNamespace(name=name, arguments=arguments), type="function"
    )


class FakeClient:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = []
        self.closed = False
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(with_raw_response=SimpleNamespace(create=self.create))
        )

    async def create(self, **kwargs):
        self.calls.append(json.loads(json.dumps(kwargs, default=str)))
        result = next(self.outputs)
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            return await result()
        return result

    async def close(self):
        self.closed = True


def guard(tmp_path, ceiling=20.0):
    return CombinedCeiling(
        tmp_path / "retrieval" / "index.sqlite", tmp_path / "ledger.sqlite", ceiling
    )


def provider(tmp_path, outputs, **kwargs):
    client = FakeClient(outputs)
    model = SuperlinkedProvider(
        "offline-key",
        kwargs.pop("contract", None) or contract(),
        combined=kwargs.pop("combined", None) or guard(tmp_path),
        ledger=tmp_path / "ledger.sqlite",
        client=client,
        **kwargs,
    )
    return model, client


BILLED = {"X-SIE-Credits-Debited": "50"}


def rows(model):
    return model.db.execute("SELECT reserved,settled,provider,model FROM attempts").fetchall()


def status_error(cls, status, *, code=None, headers=None):
    request = httpx.Request("POST", "https://api.superlinked.com/v1/chat/completions")
    response = httpx.Response(status, request=request, headers=headers or {})
    body = {"error": {"code": code, "message": "offline"}} if code else None
    return cls("offline", response=response, body=body)


async def tool(name, args):
    return {"value": f"{name}:{args['query']}"}


# Tool loop and request shape


async def test_tool_loop_then_strict_structured_output(tmp_path):
    model, client = provider(
        tmp_path,
        [
            Raw(completion(calls=[tool_call("c1")], finish="tool_calls")),
            Raw(completion(content=json.dumps(PROPOSAL)), {"X-SIE-Credits-Debited": "50"}),
        ],
    )
    result = await model.respond("Find a patch", CandidateProposal, tool, ["read_source"], 1, 4)
    assert result.hypothesis_id == "h" and model.requests == 2
    assert result.patch == "diff\n"  # rebuilt canonical patch
    first, final = client.calls
    assert first["model"] == MODEL and first["max_tokens"] == 4096
    assert first["extra_body"] == {"reasoning_effort": "high"}
    assert first["tools"][0]["function"]["parameters"]["required"] == ["source_ref"]
    assert first["parallel_tool_calls"] is True and "response_format" not in first
    roles = [m["role"] for m in final["messages"]]
    assert roles == ["user", "assistant", "tool", "user"]
    assert final["messages"][1]["tool_calls"][0]["id"] == "c1"
    assert final["messages"][2] == {
        "role": "tool",
        "tool_call_id": "c1",
        "content": '{"value": "read_source:SRC-1"}',
    }
    assert final["response_format"]["json_schema"]["strict"] is True
    wire = final["response_format"]["json_schema"]["schema"]
    assert "patch_lines" in wire["properties"] and "patch" not in wire["properties"]
    assert final["response_format"]["json_schema"]["name"] == "candidateproposal"
    assert "patch_lines" in final["messages"][-1]["content"]
    assert final["tool_choice"] == "none" and final["tools"] == first["tools"]
    assert model.usage[0] == {"input": 1000, "output": 200, "thinking": 150}
    settled = [r[1] for r in rows(model)]
    assert settled[0] is None  # no billing header: the full reservation stays unresolved
    assert settled[1] == pytest.approx(50 * 0.00001)  # authoritative credits header
    assert [b["settlement"] for b in model.billing] == ["unresolved", "credits_header"]
    assert {r[2:] for r in rows(model)} == {("superlinked", MODEL)}
    await model.close()
    assert client.closed


async def test_model_default_reasoning_sends_no_reasoning_field(tmp_path):
    glm = contract(reasoning_effort=None, structured_reasoning_effort=None)
    model, client = provider(
        tmp_path, [Raw(completion(content=json.dumps(PROPOSAL)))], contract=glm
    )
    await model.respond("p", CandidateProposal, tool, ["read_source"], 0, 2)
    assert client.calls[0]["extra_body"] is None
    assert glm.reasoning_label == "model_default"
    await model.close()


async def test_invalid_and_unknown_tool_calls_are_recoverable_denials(tmp_path):
    denied = []
    model, client = provider(
        tmp_path,
        [
            Raw(
                completion(
                    calls=[
                        tool_call("c1", arguments="not json"),
                        tool_call("c2", name="shell", arguments='{"source_ref":"x"}'),
                    ],
                    finish="tool_calls",
                )
            ),
            Raw(completion(content=json.dumps(PROPOSAL))),
        ],
    )

    async def on_denied(name, argument, reason):
        denied.append((name, reason))

    model.on_tool_denied = on_denied
    await model.respond("p", CandidateProposal, tool, ["read_source"], 2, 4)
    assert denied == [
        ("read_source", "invalid_tool_arguments"),
        ("shell", "unknown_tool"),
    ]
    outputs = [json.loads(m["content"]) for m in client.calls[1]["messages"] if m["role"] == "tool"]
    assert [o["error"] for o in outputs] == ["invalid_tool_arguments", "unknown_tool"]
    await model.close()


@pytest.mark.parametrize("finish", ["length", "content_filter"])
async def test_incomplete_structured_output_is_refused(tmp_path, finish):
    model, _ = provider(
        tmp_path, [Raw(completion(content=json.dumps(PROPOSAL), finish=finish), BILLED)]
    )
    with pytest.raises(ValueError, match="incomplete"):
        await model.respond("p", CandidateProposal, tool, [], 0, 2)
    assert rows(model)[0][1] == pytest.approx(0.0005)  # billed output is still settled
    await model.close()


async def test_tool_round_length_finish_stops(tmp_path):
    model, _ = provider(tmp_path, [Raw(completion(content="partial", finish="length"))])
    with pytest.raises(ValueError, match="output limit"):
        await model.respond("p", CandidateProposal, tool, ["read_source"], 2, 4)
    await model.close()


async def test_oversized_context_is_refused_before_reservation(tmp_path):
    model, client = provider(tmp_path, [])
    with pytest.raises(ValueError, match="context exceeds"):
        await model._call([{"role": "user", "content": "x" * (97 * 1024)}])
    assert client.calls == [] and rows(model) == []
    await model.close()


# Accounting


@pytest.mark.parametrize(
    "error",
    [
        status_error(openai.RateLimitError, 429),
        status_error(openai.APIStatusError, 402, code="KEY_SPEND_LIMIT_EXCEEDED"),
        status_error(openai.BadRequestError, 400, code="unsupported_field"),
        status_error(openai.InternalServerError, 503, headers={"X-SIE-Error-Code": "PROVISIONING"}),
    ],
)
async def test_documented_not_run_responses_settle_at_zero(tmp_path, error):
    model, _ = provider(tmp_path, [error])
    with pytest.raises(type(error)):
        await model._call([{"role": "user", "content": "hi"}])
    assert rows(model)[0][1] == 0.0
    await model.close()


async def test_provisioning_with_fallback_error_stays_unresolved(tmp_path):
    error = status_error(
        openai.InternalServerError,
        503,
        headers={"X-SIE-Error-Code": "PROVISIONING", "X-SIE-Fallback-Error": "upstream"},
    )
    model, _ = provider(tmp_path, [error])
    with pytest.raises(openai.InternalServerError):
        await model._call([{"role": "user", "content": "hi"}])
    reserved, settled, *_ = rows(model)[0]
    assert settled is None and reserved > 0
    assert model.budget()["unknown_charges"] == 1
    await model.close()


async def test_timeout_keeps_the_full_reservation_unresolved(tmp_path):
    model, _ = provider(tmp_path, [TimeoutError("offline")])
    with pytest.raises(TimeoutError):
        await model._call([{"role": "user", "content": "hi"}])
    assert rows(model)[0][1] is None
    assert model.budget()["estimated_exposure_usd"] == pytest.approx(rows(model)[0][0])
    await model.close()


async def test_charge_above_the_reservation_stops_live_work(tmp_path):
    raw = Raw(completion(content="{}"), {"X-SIE-Credits-Debited-Decimal": "999999"})
    model, _ = provider(tmp_path, [raw])
    with pytest.raises(ValueError, match="exceeded conservative reservation"):
        await model._call([{"role": "user", "content": "hi"}])
    assert rows(model)[0][1] == pytest.approx(9.99999)  # recorded at the real amount
    await model.close()


async def test_run_and_cumulative_limits_refuse_before_any_request(tmp_path):
    model, client = provider(tmp_path, [], run_limit=0.001)
    with pytest.raises(ValueError, match="financial budget"):
        await model._call([{"role": "user", "content": "hi"}])
    assert client.calls == [] and model.requests == 0
    await model.close()


def test_credits_header_parsing():
    assert credits_usd(httpx.Headers({"X-SIE-Credits-Debited-Decimal": "12.5"})) == pytest.approx(
        0.000125
    )
    assert credits_usd(httpx.Headers({"X-SIE-Credits-Debited": "7"})) == pytest.approx(0.00007)
    assert credits_usd(httpx.Headers({"X-SIE-Credits-Debited": "nan"})) is None
    assert credits_usd(httpx.Headers({"X-SIE-Credits-Debited": "-1"})) is None
    assert credits_usd(httpx.Headers({})) is None


# Retry classes and cancellation


def test_retry_classification():
    provisioning = {"X-SIE-Error-Code": "PROVISIONING", "Retry-After": "10"}
    assert superlinked_retryable(TimeoutError())
    assert superlinked_retryable(status_error(openai.InternalServerError, 500))
    assert superlinked_retryable(
        status_error(openai.InternalServerError, 503, headers=provisioning)
    )
    # Without Retry-After, or after a relay attempt that may have run, a 503 is not resent.
    assert not superlinked_retryable(
        status_error(openai.InternalServerError, 503, headers={"X-SIE-Error-Code": "PROVISIONING"})
    )
    assert not superlinked_retryable(
        status_error(
            openai.InternalServerError,
            503,
            headers={**provisioning, "X-SIE-Fallback-Error": "upstream_timeout"},
        )
    )
    for code in ("MODEL_OUTPUT_PARSE_ERROR", "model_output_parse_error", "MODEL_LOAD_FAILED"):
        assert not superlinked_retryable(status_error(openai.InternalServerError, 500, code=code))
    assert not superlinked_retryable(
        status_error(
            openai.InternalServerError,
            500,
            headers={"X-SIE-Error-Code": "MODEL_OUTPUT_PARSE_ERROR"},
        )
    )
    assert not superlinked_retryable(status_error(openai.RateLimitError, 429))
    assert not superlinked_retryable(status_error(openai.BadRequestError, 400))
    assert not superlinked_retryable(status_error(openai.APIStatusError, 402))
    assert not superlinked_retryable(ValueError("budget"))
    assert not superlinked_retryable(asyncio.CancelledError())


async def test_one_transport_retry_creates_a_second_reservation(tmp_path):
    model, client = provider(
        tmp_path,
        [status_error(openai.InternalServerError, 500), Raw(completion(content="{}"), BILLED)],
    )
    await model._call([{"role": "user", "content": "hi"}], retry_limit=4)
    assert len(client.calls) == 2 and model.requests == 2
    assert [r[1] is None for r in rows(model)] == [True, False]
    await model.close()


async def test_rate_limit_is_never_retried(tmp_path):
    model, client = provider(tmp_path, [status_error(openai.RateLimitError, 429)])
    with pytest.raises(openai.RateLimitError):
        await model._call([{"role": "user", "content": "hi"}], retry_limit=4)
    assert len(client.calls) == 1
    await model.close()


async def test_cancellation_propagates_and_leaves_the_reservation_unresolved(tmp_path):
    started = asyncio.Event()

    async def hang():
        started.set()
        await asyncio.sleep(60)

    model, _ = provider(tmp_path, [hang])
    task = asyncio.create_task(model._call([{"role": "user", "content": "hi"}], retry_limit=4))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rows(model)[0][1] is None and model.requests == 1
    await model.close()


async def test_deadline_gate_refuses_before_reservation(tmp_path):
    model, client = provider(tmp_path, [])
    model.can_request = lambda: False
    with pytest.raises(ValueError, match="Deadline"):
        await model._call([{"role": "user", "content": "hi"}])
    assert client.calls == [] and rows(model) == []
    await model.close()


def test_only_the_superlinked_endpoint_is_accepted(tmp_path):
    with pytest.raises(ValueError, match="endpoint"):
        SuperlinkedProvider(
            "k",
            contract(),
            combined=guard(tmp_path),
            ledger=tmp_path / "ledger.sqlite",
            base_url="https://example.test",
        )
    with pytest.raises(ValueError, match="key"):
        SuperlinkedProvider("", contract(), combined=guard(tmp_path), ledger=tmp_path / "l.sqlite")


# Model contracts


def test_contract_matches_its_catalog_entry():
    assert catalog_failures(contract(), entry()) == []


def test_catalog_digest_ignores_volatile_state_and_list_order():
    base = catalog_digest(entry())
    assert catalog_digest(entry(pending_generation=99, state="provisioning")) == base
    assert catalog_digest(entry(inputs=["text"], outputs=["text"])) == base
    shuffled = entry()
    shuffled["capabilities"]["reasoning"]["effort"].reverse()
    assert catalog_digest(shuffled) == base
    assert catalog_digest(entry(context_length=131_072)) != base
    assert catalog_digest(entry(revision="abc")) != base


def test_catalog_drift_and_capability_failures_are_reported():
    assert catalog_failures(contract(), None) == [
        f"model {MODEL} is not in the authenticated catalog"
    ]
    drift = catalog_failures(contract(), entry(revision="new"))
    assert any("catalog contract changed" in f for f in drift)
    no_tools = entry(capabilities={"tools": False, "grammar": [], "reasoning": {"effort": []}})
    failures = catalog_failures(contract(catalog_digest=catalog_digest(no_tools)), no_tools)
    assert "model does not support tool calling" in failures
    assert "model does not support json_schema structured output" in failures
    assert any("reasoning_effort 'high'" in f for f in failures)
    small = entry(context_length=65_536)
    failures = catalog_failures(contract(catalog_digest=catalog_digest(small)), small)
    assert failures == ["model context is smaller than the contract allowance"]
    failed = entry(state="failed")
    assert catalog_failures(contract(), failed) == ["model is in a failed state"]


def test_contract_validation_rules(tmp_path):
    with pytest.raises(ValueError, match="ceiling"):
        contract(price_basis="operator_ceiling", price_source="Z.ai list price")
    contract(price_basis="operator_ceiling", price_source="Operator ceiling, 2x Z.ai")
    for bad in (
        {"input_usd_per_million": 0},  # an unknown price is never zero
        {"output_usd_per_million": float("inf")},
        {"request_timeout_seconds": 600},
        {"request_timeout_seconds": 120},
        {"reasoning_effort": "ultra"},
        {"model": "bad model; rm"},
    ):
        with pytest.raises(ValueError):
            contract(**bad)
    path = tmp_path / "contract.json"
    path.write_text(contract().model_dump_json())
    assert load_contract(path) == contract()
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(ValueError, match="regular file"):
        load_contract(link)
    path.write_text(path.read_text()[:-1] + ', "extra": 1}')
    with pytest.raises(ValueError):
        load_contract(path)


def test_reservation_covers_bytes_as_tokens_plus_the_full_output_allowance():
    c = contract(max_output_tokens=32_768)
    assert c.reservation_usd(96 * 1024) == pytest.approx(
        ((96 * 1024 + 4096) * 0.30 + 32_768 * 1.20) / 1e6
    )


EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "models"


@pytest.mark.parametrize("name", sorted(p.name for p in EXAMPLES.glob("*.json")))
def test_example_contracts_load(name):
    c = load_contract(EXAMPLES / name)
    assert c.provider == "superlinked"
    if c.price_basis == "operator_ceiling":
        assert "ceiling" in c.price_source.lower()


# M18 review: Retry-After, parse errors, billing, reasoning, combined ceiling


@pytest.fixture
def sleeps(monkeypatch):
    from perfpilot.agents import provider as shared

    waited = []

    async def fake_sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(shared.asyncio, "sleep", fake_sleep)
    return waited


async def test_provisioning_retry_waits_for_retry_after(tmp_path, sleeps):
    events = []
    cold = status_error(
        openai.InternalServerError,
        503,
        headers={"X-SIE-Error-Code": "PROVISIONING", "Retry-After": "12"},
    )
    model, client = provider(tmp_path, [cold, Raw(completion(content="{}"), BILLED)])

    async def on_retry(event, payload):
        events.append((event, payload))

    model.on_retry = on_retry
    await model._call([{"role": "user", "content": "hi"}], retry_limit=4)
    assert sleeps == [12.0] and len(client.calls) == 2
    assert events == [
        ("model_retry", {"attempt": 2, "error_type": "InternalServerError", "delay_seconds": 12.0})
    ]
    assert [r[1] for r in rows(model)] == [0.0, pytest.approx(0.0005)]  # not run, then billed
    await model.close()


async def test_non_numeric_retry_after_waits_the_documented_default(tmp_path, sleeps):
    cold = status_error(
        openai.InternalServerError,
        503,
        headers={"X-SIE-Error-Code": "MODEL_LOADING", "Retry-After": "soon"},
    )
    model, _ = provider(tmp_path, [cold, Raw(completion(content="{}"), BILLED)])
    await model._call([{"role": "user", "content": "hi"}], retry_limit=4)
    assert sleeps == [5.0]
    await model.close()


async def test_retry_after_beyond_the_bound_is_not_waited_out(tmp_path, sleeps):
    events = []
    cold = status_error(
        openai.InternalServerError,
        503,
        headers={"X-SIE-Error-Code": "PROVISIONING", "Retry-After": "600"},
    )
    model, client = provider(tmp_path, [cold])

    async def on_retry(event, payload):
        events.append((event, payload["reason"] if "reason" in payload else None))

    model.on_retry = on_retry
    with pytest.raises(openai.InternalServerError):
        await model._call([{"role": "user", "content": "hi"}], retry_limit=4)
    assert sleeps == [] and len(client.calls) == 1
    assert events == [("model_retry_skipped", "retry_after_too_long")]
    await model.close()


async def test_retry_after_respects_the_deadline(tmp_path, sleeps):
    cold = status_error(
        openai.InternalServerError,
        503,
        headers={"X-SIE-Error-Code": "PROVISIONING", "Retry-After": "30"},
    )
    model, client = provider(tmp_path, [cold])
    windows = iter([True, False])
    model.can_request = lambda: next(windows)
    with pytest.raises(openai.InternalServerError):
        await model._call([{"role": "user", "content": "hi"}], retry_limit=4)
    assert len(client.calls) == 1
    await model.close()


async def test_model_output_parse_error_is_settled_from_its_header_and_never_retried(
    tmp_path, sleeps
):
    error = status_error(
        openai.InternalServerError,
        500,
        code="MODEL_OUTPUT_PARSE_ERROR",
        headers={"X-SIE-Credits-Debited": "80"},
    )
    model, client = provider(tmp_path, [error])
    with pytest.raises(openai.InternalServerError):
        await model._call([{"role": "user", "content": "hi"}], retry_limit=4)
    assert len(client.calls) == 1 and sleeps == []
    assert rows(model)[0][1] == pytest.approx(0.0008)  # the model ran, so it was billed
    assert model.billing[0]["error_code"] == "MODEL_OUTPUT_PARSE_ERROR"
    await model.close()


async def test_parse_error_without_billing_stays_unresolved(tmp_path, sleeps):
    error = status_error(openai.InternalServerError, 500, code="MODEL_OUTPUT_PARSE_ERROR")
    model, _ = provider(tmp_path, [error])
    with pytest.raises(openai.InternalServerError):
        await model._call([{"role": "user", "content": "hi"}], retry_limit=4)
    assert rows(model)[0][1] is None and model.billing[0]["settlement"] == "unresolved"
    await model.close()


async def test_success_without_billing_header_stays_unresolved(tmp_path):
    model, _ = provider(tmp_path, [Raw(completion(content="{}"))])
    await model._call([{"role": "user", "content": "hi"}])
    reserved, settled, *_ = rows(model)[0]
    assert settled is None and model.budget()["estimated_exposure_usd"] == pytest.approx(reserved)
    assert model.billing[0]["contract_price_usd"] == pytest.approx(0.00054)
    await model.close()


async def test_charge_above_the_contract_price_stops_and_is_recorded(tmp_path):
    ceiling = contract(price_basis="operator_ceiling", price_source="Operator ceiling, 2x Z.ai")
    # 1000 in + 200 out at the contract price is $0.00054; 120 credits is $0.0012.
    model, _ = provider(
        tmp_path,
        [Raw(completion(content="{}"), {"X-SIE-Credits-Debited": "120"})],
        contract=ceiling,
    )
    with pytest.raises(ValueError, match="exceeded the contract operator_ceiling price"):
        await model._call([{"role": "user", "content": "hi"}])
    assert rows(model)[0][1] == pytest.approx(0.0012)
    assert model.billing[0]["x-sie-credits-debited"] == "120"
    await model.close()


async def test_reasoning_is_replayed_on_tool_turns_and_kept_out_of_evidence(tmp_path):
    secret = "PRIVATE-CHAIN-OF-THOUGHT " * 20
    first = completion(calls=[tool_call("c1")], finish="tool_calls")
    first.choices[0].message.reasoning_content = secret
    final = completion(content=json.dumps(PROPOSAL))
    final.choices[0].message.reasoning_content = secret
    model, client = provider(tmp_path, [Raw(first, BILLED), Raw(final, BILLED)])
    await model.respond("p", CandidateProposal, tool, ["read_source"], 1, 4)
    assistant = client.calls[1]["messages"][1]
    assert assistant["reasoning_content"] == secret  # replayed to the provider only
    evidence = json.dumps([model.billing, model.usage])
    assert "PRIVATE-CHAIN" not in evidence
    assert model.billing[0]["reasoning_field"] == "reasoning_content"
    assert model.billing[0]["reasoning_chars"] == len(secret)
    await model.close()


async def test_combined_ceiling_refuses_generation_before_any_request(tmp_path):
    from perfpilot.retrieval.storage import Store

    store = Store(tmp_path / "retrieval")
    store.reserve("encode", "m", 0.999, 10, 5.0, 100, 1000)
    model, client = provider(tmp_path, [], combined=guard(tmp_path, ceiling=1.0))
    with pytest.raises(ValueError, match="Combined Superlinked ceiling"):
        await model._call([{"role": "user", "content": "hi"}])
    assert client.calls == [] and rows(model) == []
    store.db.close()
    await model.close()


def test_combined_ceiling_refuses_sie_reservations_counting_generation(tmp_path):
    from perfpilot.agents.provider import open_ledger, reserve_request
    from perfpilot.retrieval.storage import BudgetExhausted, Store

    db = open_ledger(tmp_path / "ledger.sqlite")
    reserve_request(
        db,
        run_id="r",
        reservation=0.9,
        run_limit=10,
        cumulative_limit=20,
        provider="superlinked",
        model=MODEL,
    )
    reserve_request(  # other providers do not count toward the Superlinked ceiling
        db,
        run_id="r",
        reservation=5,
        run_limit=10,
        cumulative_limit=20,
        provider="openai",
        model="x",
    )
    store = Store(tmp_path / "retrieval")
    store.admission = guard(tmp_path, ceiling=1.0)
    store.reserve("encode", "m", 0.05, 10, 5.0, 100, 1000)
    with pytest.raises(BudgetExhausted, match="Combined Superlinked ceiling"):
        store.reserve("encode", "m", 0.06, 10, 5.0, 100, 1000)
    assert store.budget()["http_attempts"] == 1
    store.db.close()
    db.close()


def test_simultaneous_reservations_across_both_ledgers_never_exceed_the_ceiling(tmp_path):
    """Threads with their own connections race SIE and generation reservations; the shared
    lock must admit exactly as many as fit."""
    import threading

    from perfpilot.agents.provider import LedgerRefused
    from perfpilot.retrieval.storage import BudgetExhausted, Store

    Store(tmp_path / "retrieval").db.close()
    amount, ceiling, workers = 0.1, 1.0, 24
    barrier = threading.Barrier(workers)
    outcomes = []
    lock = threading.Lock()
    setup = threading.Lock()  # connection setup writes schema; only the race is concurrent

    def sie():
        with setup:
            store = Store(tmp_path / "retrieval")
            store.admission = guard(tmp_path, ceiling)
        barrier.wait(timeout=30)
        try:
            store.reserve("encode", "m", amount, 1, 5.0, 1000, 10_000)
            result = "admitted"
        except BudgetExhausted:
            result = "refused"
        finally:
            store.db.close()
        with lock:
            outcomes.append(result)

    def generation():
        with setup:
            model = SuperlinkedProvider(
                "k",
                contract(),
                combined=guard(tmp_path, ceiling),
                ledger=tmp_path / "ledger.sqlite",
                client=FakeClient([]),
            )
        barrier.wait(timeout=30)
        try:
            model._reserve(amount)
            result = "admitted"
        except LedgerRefused:
            result = "refused"
        finally:
            model.db.close()
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=sie if i % 2 else generation) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    exposure = guard(tmp_path, ceiling).exposure()
    assert outcomes.count("admitted") == 10 and outcomes.count("refused") == workers - 10
    assert sum(exposure.values()) == pytest.approx(1.0)
    assert exposure["sie_usd"] > 0 and exposure["superlinked_llm_usd"] > 0


def test_provider_refuses_a_guard_for_another_ledger(tmp_path):
    with pytest.raises(ValueError, match="guard this provider"):
        SuperlinkedProvider(
            "k",
            contract(),
            combined=CombinedCeiling(tmp_path / "s.sqlite", tmp_path / "other.sqlite", 20),
            ledger=tmp_path / "ledger.sqlite",
            client=FakeClient([]),
        )
