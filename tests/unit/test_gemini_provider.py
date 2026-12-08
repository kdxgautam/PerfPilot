import json
from types import SimpleNamespace

import pytest
from google.genai import models, types
from google.oauth2.credentials import Credentials

from perfpilot.agents.provider import GeminiProvider
from perfpilot.schemas.optimization import CandidateProposal


def offline_provider(tmp_path):
    return GeminiProvider(
        "offline-project",
        ledger=tmp_path / "ledger.sqlite",
        credentials=Credentials(token="offline", quota_project_id="offline-project"),
    )


def test_rejects_mismatched_quota_project(tmp_path):
    with pytest.raises(ValueError, match="quota project"):
        GeminiProvider(
            "offline-project",
            ledger=tmp_path / "ledger.sqlite",
            credentials=Credentials(token="offline", quota_project_id="other-project"),
        )


@pytest.mark.asyncio
async def test_vertex_sdk_accepts_stateless_config_and_json_schema(tmp_path):
    provider = offline_provider(tmp_path)
    assert provider.client._api_client._credentials.quota_project_id == "offline-project"
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_json_schema=CandidateProposal.model_json_schema(),
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM),
        max_output_tokens=8192,
    )
    wire = models._GenerateContentConfig_to_vertex(provider.client._api_client, config)
    assert wire["responseMimeType"] == "application/json"
    assert wire["responseJsonSchema"] == CandidateProposal.model_json_schema()
    assert wire["maxOutputTokens"] == 8192
    assert "store" not in wire
    await provider.close()


@pytest.mark.asyncio
async def test_manual_sdk_tool_call_preserves_signed_content(tmp_path, monkeypatch):
    provider = offline_provider(tmp_path)
    signature = b"opaque-signature"
    signed = types.Content(
        role="model",
        parts=[
            types.Part(
                function_call=types.FunctionCall(name="read_source", args={"query": "id"}),
                thought_signature=signature,
            )
        ],
    )
    calls = []

    async def fake_call(contents, config, retry_limit=None):
        calls.append((list(contents), config))
        assert config.store is None  # Vertex GenerateContent rejects the store field.
        provider.requests += 1
        if len(calls) == 1:
            return SimpleNamespace(candidates=[SimpleNamespace(content=signed)])
        if len(calls) == 2:
            assert contents[1] is signed
            assert contents[2].parts[0].function_response.response == {"value": "source"}
            return SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        content=types.Content(role="model", parts=[types.Part(text="done")])
                    )
                ]
            )
        assert config.response_json_schema is not None
        return SimpleNamespace(
            text=json.dumps(
                {
                    "hypothesis_id": "h",
                    "rationale": "r",
                    "patch": "p",
                    "preservation": "same",
                    "risks": "",
                }
            )
        )

    monkeypatch.setattr(provider, "_call", fake_call)

    async def tool(name, args):
        assert (name, args) == ("read_source", {"query": "id"})
        return {"value": "source"}

    result = await provider.respond("prompt", CandidateProposal, tool, ["read_source"], 2, 5)
    assert result.hypothesis_id == "h" and len(calls) == 3
    await provider.close()


@pytest.mark.asyncio
async def test_parallel_calls_keep_ids_order_and_one_response_turn(tmp_path, monkeypatch):
    provider = offline_provider(tmp_path)
    signed = types.Content(
        role="model",
        parts=[
            types.Part(
                function_call=types.FunctionCall(id="one", name="read_source", args={"query": "a"}),
                thought_signature=b"signature",
            ),
            types.Part(
                function_call=types.FunctionCall(id="two", name="read_source", args={"query": "b"})
            ),
        ],
    )
    calls = []

    async def fake_call(contents, config, retry_limit=None):
        calls.append(list(contents))
        provider.requests += 1
        if len(calls) == 1:
            return SimpleNamespace(candidates=[SimpleNamespace(content=signed)])
        assert contents[1] is signed
        assert len(contents[2].parts) == 2 and contents[2].role == "user"
        assert [p.function_response.id for p in contents[2].parts] == ["one", "two"]
        assert [p.function_response.response for p in contents[2].parts] == [
            {"value": "a"},
            {"value": "b"},
        ]
        return SimpleNamespace(
            text=json.dumps(
                {
                    "hypothesis_id": "h",
                    "rationale": "r",
                    "patch": "p",
                    "preservation": "s",
                    "risks": "",
                }
            )
        )

    monkeypatch.setattr(provider, "_call", fake_call)

    async def tool(name, args):
        return {"value": args["query"]}

    await provider.respond("prompt", CandidateProposal, tool, ["read_source"], 2, 3)
    await provider.close()


@pytest.mark.asyncio
async def test_financial_reservation_survives_transport_failure(tmp_path, monkeypatch):
    provider = offline_provider(tmp_path)

    async def fail(**kwargs):
        raise TimeoutError

    monkeypatch.setattr(provider.client.aio.models, "generate_content", fail)
    with pytest.raises(TimeoutError):
        await provider._call(
            [types.Content(role="user", parts=[types.Part(text="hello")])],
            types.GenerateContentConfig(max_output_tokens=8192),
        )
    assert provider.db.execute("SELECT settled FROM attempts").fetchone()[0] is None
    await provider.close()


@pytest.mark.asyncio
async def test_usage_includes_thinking_tokens_and_output_limit(tmp_path, monkeypatch):
    provider = offline_provider(tmp_path)

    async def fake_generate_content(**kwargs):
        assert kwargs["config"].max_output_tokens == 8192
        return SimpleNamespace(
            usage_metadata=SimpleNamespace(
                prompt_token_count=39, candidates_token_count=2, thoughts_token_count=83
            ),
            candidates=[SimpleNamespace(finish_reason=types.FinishReason.STOP)],
        )

    monkeypatch.setattr(provider.client.aio.models, "generate_content", fake_generate_content)
    await provider._call(
        [types.Content(role="user", parts=[types.Part(text="hello")])],
        types.GenerateContentConfig(max_output_tokens=8192),
    )
    expected = (39 * 3 + (2 + 83) * 15) / 1_000_000
    assert provider.budget()["estimated_settled_usd"] == expected
    await provider.close()


def function_calls(*queries):
    return SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                id=f"call-{query}", name="read_source", args={"query": query}
                            )
                        )
                        for query in queries
                    ],
                )
            )
        ]
    )


FINAL_PROPOSAL = SimpleNamespace(
    text=json.dumps(
        {"hypothesis_id": "h", "rationale": "r", "patch": "p", "preservation": "s", "risks": ""}
    )
)


@pytest.mark.asyncio
async def test_parallel_calls_over_tool_budget_are_denied_not_fatal(tmp_path, monkeypatch):
    provider = offline_provider(tmp_path)
    calls = []

    async def fake_call(contents, config, retry_limit=None):
        calls.append((list(contents), config))
        provider.requests += 1
        if len(calls) == 1:
            return function_calls("a", "b", "c")
        assert config.tools is None and config.response_json_schema is not None
        return FINAL_PROPOSAL

    monkeypatch.setattr(provider, "_call", fake_call)
    executed = []
    denied = []

    async def tool(name, args):
        executed.append(args["query"])
        return {"value": args["query"]}

    async def on_denied(name, query, reason):
        denied.append((name, query, reason))

    provider.on_tool_denied = on_denied
    result = await provider.respond("prompt", CandidateProposal, tool, ["read_source"], 2, 5)
    assert result.hypothesis_id == "h"
    assert executed == ["a", "b"]
    assert len(calls) == 2
    responses = calls[1][0][2].parts
    assert [p.function_response.id for p in responses] == ["call-a", "call-b", "call-c"]
    assert responses[2].function_response.response == {
        "error": "tool_budget_exhausted",
        "remaining_tools": 0,
    }
    assert denied == [("read_source", "c", "tool_budget_exhausted")]
    await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("queries", "expected"),
    [
        # Three 15 KiB outputs fit the 48 KiB chain; the fourth exceeds it.
        (("a", "b", "c", "d"), ["value", "value", "value", "tool_response_budget_exhausted"]),
        # One output above 16 KiB is replaced and ends tool access, as in OpenAI.
        (("big", "a"), ["tool_response_budget_exhausted", "tool_budget_exhausted"]),
    ],
)
async def test_tool_output_byte_caps_match_openai_adapter(tmp_path, monkeypatch, queries, expected):
    provider = offline_provider(tmp_path)
    calls = []

    async def fake_call(contents, config, retry_limit=None):
        calls.append(list(contents))
        provider.requests += 1
        return function_calls(*queries) if len(calls) == 1 else FINAL_PROPOSAL

    monkeypatch.setattr(provider, "_call", fake_call)

    async def tool(name, args):
        return {"value": "x" * (17 * 1024 if args["query"] == "big" else 15 * 1024)}

    await provider.respond("prompt", CandidateProposal, tool, ["read_source"], 12, 5)
    results = [p.function_response.response for p in calls[1][2].parts]
    assert [r.get("error", "value") for r in results] == expected
    assert len(calls) == 2  # no further tool turn; the final structured call follows
    await provider.close()
