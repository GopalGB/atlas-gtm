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


# ---------------------------------------------------------------------------
# Multi-turn paths: pause_turn resume, native citations, and the autopilot tool loop.
# Blocks follow the SDK's own types (BetaServerToolUseBlock, BetaWebSearchToolResultBlock,
# BetaWebFetchToolResultBlock, BetaCitationsWebSearchResultLocation, BetaToolUseBlock).

def _sse_blocks(model: str, blocks: list[dict], stop_reason: str, container: dict | None = None) -> str:
    """Stream `blocks` the way the API does: text and tool inputs arrive as deltas, results whole."""
    events = [("message_start", {"type": "message_start", "message": {
        "id": "msg_x", "type": "message", "role": "assistant", "model": model, "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 1}}})]
    for i, block in enumerate(blocks):
        kind = block["type"]
        if kind == "text":
            events.append(("content_block_start", {"type": "content_block_start", "index": i,
                                                   "content_block": {"type": "text", "text": ""}}))
            events.append(("content_block_delta", {"type": "content_block_delta", "index": i,
                                                   "delta": {"type": "text_delta", "text": block["text"]}}))
            for c in block.get("citations", []):
                events.append(("content_block_delta", {"type": "content_block_delta", "index": i,
                                                       "delta": {"type": "citations_delta", "citation": c}}))
        elif kind in ("tool_use", "server_tool_use"):
            start = {k: v for k, v in block.items() if k != "input"} | {"input": {}}
            events.append(("content_block_start", {"type": "content_block_start", "index": i, "content_block": start}))
            events.append(("content_block_delta", {"type": "content_block_delta", "index": i, "delta": {
                "type": "input_json_delta", "partial_json": json.dumps(block["input"])}}))
        else:
            events.append(("content_block_start", {"type": "content_block_start", "index": i, "content_block": block}))
        events.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
    delta: dict = {"stop_reason": stop_reason, "stop_sequence": None}
    if container:
        delta["container"] = container
    events.append(("message_delta", {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 80}}))
    events.append(("message_stop", {"type": "message_stop"}))
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events)


def _scripted(turns):
    """A client whose mock server answers successive requests with successive scripted turns."""
    seen: list[dict] = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        blocks, stop, container = turns[len(seen) - 1]
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               text=_sse_blocks(body["model"], blocks, stop, container))

    client = anthropic.Anthropic(api_key="sk-ant-test-not-real", max_retries=0,
                                 http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    return client, seen


SEARCH_CALL = {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search",
               "input": {"query": "stripe radar pricing"}}
SEARCH_RESULT = {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": [
    {"type": "web_search_result", "url": "https://stripe.com/radar/pricing", "title": "Radar pricing",
     "encrypted_content": "enc-1", "page_age": "2026-11-02"},
    {"type": "web_search_result", "url": "https://example-blog.com/radar", "title": "Radar review",
     "encrypted_content": "enc-2", "page_age": None}]}
FETCH_CALL = {"type": "server_tool_use", "id": "srvtoolu_2", "name": "web_fetch",
              "input": {"url": "https://docs.stripe.com/radar"}}
FETCH_RESULT = {"type": "web_fetch_tool_result", "tool_use_id": "srvtoolu_2", "content": {
    "type": "web_fetch_result", "url": "https://docs.stripe.com/radar", "retrieved_at": "2026-12-09T10:00:00Z",
    "content": {"type": "document", "title": "Radar docs",
                "source": {"type": "text", "media_type": "text/plain", "data": "Radar uses machine learning."}}}}
CITED_TEXT = {"type": "text", "text": "Radar costs 5 cents per screened transaction.", "citations": [
    {"type": "web_search_result_location", "url": "https://stripe.com/radar/pricing", "title": "Radar pricing",
     "cited_text": "Radar for Fraud Teams: 7¢ per screened transaction; Radar: 5¢", "encrypted_index": "ei-1"}]}
UNCITED_TEXT = {"type": "text", "text": "This suggests pricing is usage based."}


def test_web_research_resumes_after_pause_turn():
    container = {"id": "cntr_abc", "expires_at": "2026-12-10T12:00:00Z"}
    client, seen = _scripted([
        ([SEARCH_CALL, SEARCH_RESULT], "pause_turn", container),
        ([FETCH_CALL, FETCH_RESULT, CITED_TEXT, UNCITED_TEXT], "end_turn", None),
    ])
    llm = LLM(get_settings(), client=client)
    blocks = llm.web_research("What does Stripe Radar cost?", system="Research.")

    assert len(seen) == 2
    first, second = seen
    assert "container" not in first
    assert second["container"] == "cntr_abc"
    # The paused assistant turn goes back verbatim (server blocks included) so the server resumes it.
    assert [m["role"] for m in second["messages"]] == ["user", "assistant"]
    resent = second["messages"][1]["content"]
    assert [b["type"] for b in resent] == ["server_tool_use", "web_search_tool_result"]
    assert resent[0]["input"] == {"query": "stripe radar pricing"}
    assert resent[1]["content"][0]["encrypted_content"] == "enc-1"
    assert all("parsed_output" not in b for b in resent)
    assert [getattr(b, "type", None) for b in blocks] == [
        "server_tool_use", "web_search_tool_result", "server_tool_use", "web_fetch_tool_result", "text", "text"]


def test_extract_findings_on_sdk_typed_blocks():
    from atlas_gtm.citations import SourceRegistry, extract_findings

    client, _ = _scripted([([SEARCH_CALL, SEARCH_RESULT, FETCH_CALL, FETCH_RESULT, CITED_TEXT, UNCITED_TEXT],
                            "end_turn", None)])
    blocks = LLM(get_settings(), client=client).web_research("Radar cost?", system="Research.")
    reg = SourceRegistry()
    found = extract_findings(blocks, reg, "q1")

    urls = [s.url for s in reg.all()]
    assert "https://stripe.com/radar/pricing" in urls and "https://docs.stripe.com/radar" in urls
    assert reg.find_by_title("Radar docs") is not None  # fetched document title registered
    assert len(found.evidence) == 1
    ev = found.evidence[0]
    assert ev.claim == "Radar costs 5 cents per screened transaction."
    assert ev.quotes[0].text.startswith("Radar for Fraud Teams")
    assert reg.get(ev.quotes[0].source_id).url == "https://stripe.com/radar/pricing"
    assert found.uncited_text == "This suggests pricing is usage based."


def test_autopilot_round_trips_a_client_tool(tmp_path):
    from atlas_gtm.ai import autopilot

    call = {"type": "tool_use", "id": "toolu_1", "name": "atlas_status", "input": {}}
    client, seen = _scripted([
        ([{"type": "text", "text": "Checking status."}, call], "tool_use", None),
        ([{"type": "text", "text": "## Done\nAtlas is ready."}], "end_turn", None),
    ])
    llm = LLM(get_settings(), client=client)
    out = autopilot.run("Is Atlas ready?", max_steps=4, llm=llm)

    assert len(seen) == 2
    tools = seen[0]["tools"]
    names = [t["name"] for t in tools]
    assert names[:2] == ["web_search", "web_fetch"] and "multi_source_search" in names
    assert "atlas_status" in names
    msgs = seen[1]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assistant = msgs[1]["content"]
    assert {k: assistant[1][k] for k in ("type", "id", "name", "input")} == call
    assert all("parsed_output" not in b for b in assistant)
    result = msgs[2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_1" and "is_error" not in result
    assert json.loads(result["content"])["ok"] is True
    assert out["result"].startswith("## Done") and out["tool_calls"] == [{"step": 1, "tool": "atlas_status", "ok": True}]
    assert out["artifact"].startswith(str(tmp_path))  # conftest points the workspace here
