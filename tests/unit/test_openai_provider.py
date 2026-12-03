import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from perfpilot.agents.openai_provider import OpenAIProvider
from perfpilot.schemas.optimization import CandidateProposal, InvestigationResult


class Item:
    def __init__(self, kind, **values):
        self.type = kind
        self.values = values
        for name, value in values.items():
            setattr(self, name, value)

    def model_dump(self, **kwargs):
        return {"type": self.type, **self.values}


def usage():
    return SimpleNamespace(
        input_tokens=100,
        output_tokens=20,
        input_tokens_details=SimpleNamespace(
            cached_tokens=0, cache_write_tokens=0, cache_write_tokens_details=None
        ),
        output_tokens_details=SimpleNamespace(reasoning_tokens=10),
    )


class FakeClient:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = []
        self.responses = self
        self.closed = False

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        result = next(self.outputs)
        if isinstance(result, Exception):
            raise result
        return result

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_stateless_tool_continuation_and_structured_output(tmp_path):
    reasoning = Item("reasoning", encrypted_content="opaque-reasoning")
    call = Item(
        "function_call", name="read_source", arguments='{"source_ref":"chunk"}', call_id="call-1"
    )
    client = FakeClient(
        [
            SimpleNamespace(output=[reasoning, call], usage=usage(), status="completed"),
            SimpleNamespace(
                output=[],
                output_text=json.dumps(
                    {
                        "hypothesis_id": "h",
                        "rationale": "faster",
                        "patch": "diff",
                        "preservation": "same",
                        "risks": "",
                    }
                ),
                usage=usage(),
                status="completed",
            ),
        ]
    )
    provider = OpenAIProvider("offline-key", ledger=tmp_path / "ledger.sqlite", client=client)

    async def tool(name, args):
        assert name == "read_source" and args == {"query": "chunk"}
        return {"value": "source"}

    result = await provider.respond("Find a patch", CandidateProposal, tool, ["read_source"], 1, 2)
    assert result.hypothesis_id == "h"
    assert len(client.calls) == provider.requests == 2
    assert all(c["store"] is False for c in client.calls)
    assert all(c["include"] == ["reasoning.encrypted_content"] for c in client.calls)
    assert client.calls[0]["tools"][0]["parameters"]["required"] == ["source_ref"]
    assert client.calls[1]["input"][1] is reasoning
    assert client.calls[1]["input"][2] is call
    assert client.calls[1]["input"][3] == {
        "type": "function_call_output",
        "call_id": "call-1",
        "output": '{"value": "source"}',
    }
    assert client.calls[1]["text"]["format"]["strict"] is True
    assert provider.usage[0] == {"input": 100, "output": 20, "thinking": 10}
    assert provider.budget()["estimated_settled_usd"] == pytest.approx(0.0008)
    await provider.close()


@pytest.mark.asyncio
async def test_shared_ledger_preserves_gemini_reservation_and_openai_failure(tmp_path):
    path = tmp_path / "ledger.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE attempts(id TEXT PRIMARY KEY,run TEXT,reserved REAL,settled REAL)")
    db.execute("INSERT INTO attempts VALUES('old','prior',0.25,NULL)")
    db.commit()
    db.close()
    provider = OpenAIProvider(
        "offline-key", ledger=path, client=FakeClient([TimeoutError("offline transport")])
    )
    with pytest.raises(TimeoutError):
        await provider._call([{"role": "user", "content": "hello"}])
    assert provider.db.execute("SELECT provider,model FROM attempts WHERE id='old'").fetchone() == (
        "gemini",
        "gemini-4-neon",
    )
    assert provider.db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 2
    assert provider.budget()["unknown_charges"] == 2
    await provider.close()


@pytest.mark.asyncio
async def test_sympy_parallel_budget_exhaustion_still_synthesizes(tmp_path):
    def calls(start, count):
        return [
            Item(
                "function_call",
                name="read_source",
                arguments=json.dumps({"source_ref": f"chunk-{number}"}),
                call_id=f"call-{number}",
            )
            for number in range(start, start + count)
        ]

    client = FakeClient(
        [
            SimpleNamespace(output=calls(0, 3), usage=usage(), status="completed"),
            SimpleNamespace(output=calls(3, 8), usage=usage(), status="completed"),
            SimpleNamespace(
                output=[Item("reasoning", encrypted_content="opaque"), *calls(11, 4)],
                usage=usage(),
                status="completed",
            ),
            SimpleNamespace(
                output=[],
                output_text=json.dumps(
                    {
                        "bottleneck": "No defensible conclusion",
                        "observations": [],
                        "hypotheses": [],
                        "uncertainty": "Further source evidence was not available",
                        "termination_reason": "insufficient_evidence",
                    }
                ),
                usage=usage(),
                status="completed",
            ),
        ]
    )
    provider = OpenAIProvider("offline-key", ledger=tmp_path / "ledger.sqlite", client=client)
    executed = []
    denied = []

    async def tool(name, args):
        executed.append((name, args["query"]))
        return {"value": args["query"]}

    async def on_denied(name, arguments, reason):
        denied.append((name, reason))

    provider.on_tool_denied = on_denied
    result = await provider.respond(
        "Investigate the supplied evidence",
        InvestigationResult,
        tool,
        ["read_source"],
        max_tools=12,
        max_requests=4,
    )
    assert result.hypotheses == []
    assert result.termination_reason == "insufficient_evidence"
    assert provider.requests == len(client.calls) == 4
    assert len(executed) == 12
    assert denied == [("read_source", "tool_budget_exhausted")] * 3
    final_input = client.calls[-1]["input"]
    outputs = [
        item
        for item in final_input
        if isinstance(item, dict) and item.get("type") == "function_call_output"
    ]
    assert [item["call_id"] for item in outputs] == [f"call-{i}" for i in range(15)]
    assert all(
        json.loads(item["output"])["error"] == "tool_budget_exhausted" for item in outputs[-3:]
    )
    assert "tools" not in client.calls[-1]
    assert any(getattr(item, "encrypted_content", None) == "opaque" for item in final_input)
    assert "insufficient_evidence" in final_input[-1]["content"]
    await provider.close()


@pytest.mark.asyncio
async def test_oversized_context_is_rejected_before_model_reservation(tmp_path):
    client = FakeClient([])
    provider = OpenAIProvider("offline-key", ledger=tmp_path / "ledger.sqlite", client=client)
    with pytest.raises(ValueError, match="Model context exceeds configured bound"):
        await provider._call([{"role": "user", "content": "x" * (97 * 1024)}])
    assert client.calls == []
    assert provider.requests == 0
    assert provider.db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
    await provider.close()


@pytest.mark.asyncio
async def test_every_invalid_or_oversized_call_receives_bounded_output(tmp_path):
    client = FakeClient(
        [
            SimpleNamespace(
                output=[
                    Item("function_call", name="read_source", arguments="{", call_id="bad-json"),
                    Item(
                        "function_call",
                        name="unknown_tool",
                        arguments='{"query":"chunk"}',
                        call_id="unknown",
                    ),
                    Item(
                        "function_call",
                        name="read_source",
                        arguments='{"source_ref":"chunk"}',
                        call_id="large",
                    ),
                ],
                usage=usage(),
                status="completed",
            ),
            SimpleNamespace(
                output=[],
                output_text=json.dumps(
                    {
                        "hypothesis_id": "h",
                        "rationale": "sample",
                        "patch": "sample",
                        "preservation": "sample",
                        "risks": "",
                    }
                ),
                usage=usage(),
                status="completed",
            ),
        ]
    )
    provider = OpenAIProvider("offline-key", ledger=tmp_path / "ledger.sqlite", client=client)
    denied = []

    async def tool(name, args):
        return {"value": "x" * (20 * 1024)}

    async def on_denied(name, arguments, reason):
        denied.append(reason)

    provider.on_tool_denied = on_denied
    await provider.respond("sample", CandidateProposal, tool, ["read_source"], 3, 2)
    outputs = [
        item
        for item in client.calls[-1]["input"]
        if isinstance(item, dict) and item.get("type") == "function_call_output"
    ]
    assert [item["call_id"] for item in outputs] == ["bad-json", "unknown", "large"]
    assert [json.loads(item["output"])["error"] for item in outputs] == [
        "invalid_tool_arguments",
        "unknown_tool",
        "tool_response_budget_exhausted",
    ]
    assert all(len(item["output"].encode()) < 1024 for item in outputs)
    assert denied == [
        "invalid_tool_arguments",
        "unknown_tool",
        "tool_response_budget_exhausted",
    ]
    await provider.close()


@pytest.mark.asyncio
async def test_tool_exception_gets_call_output_but_cancellation_propagates(tmp_path):
    first = SimpleNamespace(
        output=[
            Item(
                "function_call",
                name="read_source",
                arguments='{"source_ref":"chunk"}',
                call_id="call-1",
            )
        ],
        usage=usage(),
        status="completed",
    )
    final = SimpleNamespace(
        output=[],
        output_text=json.dumps(
            {
                "hypothesis_id": "h",
                "rationale": "sample",
                "patch": "sample",
                "preservation": "sample",
                "risks": "",
            }
        ),
        usage=usage(),
        status="completed",
    )
    client = FakeClient([first, final])
    provider = OpenAIProvider("offline-key", ledger=tmp_path / "ledger.sqlite", client=client)

    async def broken_tool(name, args):
        raise RuntimeError("offline failure")

    await provider.respond("sample", CandidateProposal, broken_tool, ["read_source"], 1, 2)
    output = next(
        item
        for item in client.calls[-1]["input"]
        if isinstance(item, dict) and item.get("type") == "function_call_output"
    )
    assert output["call_id"] == "call-1"
    assert json.loads(output["output"])["error"] == "tool_execution_failed:RuntimeError"
    await provider.close()
    assert client.closed

    cancel_client = FakeClient([first])
    cancelled = OpenAIProvider(
        "offline-key", ledger=tmp_path / "cancel-ledger.sqlite", client=cancel_client
    )

    async def cancelled_tool(name, args):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await cancelled.respond("sample", CandidateProposal, cancelled_tool, ["read_source"], 1, 2)
    assert cancelled.requests == 1
    await cancelled.close()
    assert cancel_client.closed
