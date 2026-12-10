"""Drive the Claude layer through the REAL anthropic SDK against a mock HTTP server.

The FakeClient tests in test_ai.py check our control flow; these check the wire format the SDK
actually sends (thinking, effort, beta header, fallbacks, structured-output schema, server tools,
caching) and that streamed / parsed responses come back as the objects our code expects.
"""

import json

import pytest

anthropic = pytest.importorskip("anthropic")
httpx2 = pytest.importorskip("httpx2")

from pydantic import BaseModel  # noqa: E402

from atlas_gtm.ai.client import FALLBACK_BETA, LLM  # noqa: E402
from atlas_gtm.config import get_settings  # noqa: E402


def _sse(model: str, text: str) -> str:
    events = [
        ("message_start", {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 50}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events)


class Verdict(BaseModel):
    verdict: str
    confidence: float


@pytest.fixture
def wire():
    seen: list[dict] = []

    def handler(request):
        body = json.loads(request.content)
        seen.append({"beta": request.headers.get("anthropic-beta") or "", "body": body})
        if body.get("stream"):
            return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                                   text=_sse(body["model"], "hello from mock"))
        return httpx2.Response(200, json={
            "id": "msg_2", "type": "message", "role": "assistant", "model": body["model"],
            "content": [{"type": "text", "text": json.dumps({"verdict": "supported", "confidence": 0.9})}],
            "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 50, "output_tokens": 20}})

    client = anthropic.Anthropic(api_key="sk-ant-test-not-real", max_retries=0,
                                 http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    return LLM(get_settings(), client=client), seen


def test_text_request_shape(wire):
    llm, seen = wire
    assert llm.text("Say hi", system="Be terse.", effort="medium") == "hello from mock"
    req = seen[-1]
    body = req["body"]
    assert body["stream"] is True
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "medium"}
    assert body["fallbacks"] == "default" and FALLBACK_BETA in req["beta"] and "betas" not in body
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in body and "budget_tokens" not in json.dumps(body)


def test_structured_output_round_trip(wire):
    llm, seen = wire
    v = llm.structured("Is it supported?", Verdict, system="Verify.", effort="low")
    assert isinstance(v, Verdict) and v.verdict == "supported"
    cfg = seen[-1]["body"]["output_config"]
    assert cfg["effort"] == "low" and cfg["format"]["type"] == "json_schema"


def test_web_research_and_agent_turn_shapes(wire):
    llm, seen = wire
    llm.web_research("How does it work?", system="Research.", allowed_domains=["stripe.com"])
    tools = seen[-1]["body"]["tools"]
    assert [t["type"] for t in tools] == ["web_search_20260318", "web_fetch_20260318"]
    assert tools[0]["allowed_domains"] == ["stripe.com"] and "blocked_domains" not in tools[0]

    llm.agent_turn([{"role": "user", "content": "go"}], system="Agent.",
                   tools=[{"name": "atlas_status", "description": "status",
                           "input_schema": {"type": "object", "properties": {}}}])
    body = seen[-1]["body"]
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["output_config"]["effort"] == "high" and body["max_tokens"] == 64000
    assert llm.usage.summary()["models"]["claude-opus-5-5"]["calls"] == 2
