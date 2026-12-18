"""Acceptance test for 'any agent can use it': a real MCP client talks to `atlas_gtm.mcp_server` over stdio."""

import asyncio
import json
import os
import sys

import pytest

mcp = pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

from atlas_gtm import registry  # noqa: E402


def _text(result) -> dict:
    return json.loads(next(c.text for c in result.content if getattr(c, "type", "") == "text"))


def _failed(result) -> bool:
    return bool(getattr(result, "is_error", None) or getattr(result, "isError", None))  # mcp 2.x / 1.x


async def _session_roundtrip(tmp_path):
    env = {**os.environ, "ATLAS_WORKSPACE": str(tmp_path / "ws")}
    params = StdioServerParameters(command=sys.executable, args=["-m", "atlas_gtm.mcp_server"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            names = {t.name for t in tools}
            assert names == {s.name for s in registry.specs()}
            lint = _text(await session.call_tool("lint_email", {"subject": "Quick question", "body": "Hi Sam, worth a chat?"}))
            assert lint["ok"] and "score" in lint["result"]
            cred = _text(await session.call_tool("source_credibility", {"urls": ["https://arxiv.org/abs/1"]}))
            assert cred["result"]["sources"][0]["tier"] == "academic"
            # A failed call carries the same JSON contract and is flagged, so clients can tell it apart.
            missing = await session.call_tool("research_ledger", {"ledger_id": "missing"})
            assert _text(missing)["ok"] is False and "no ledger" in _text(missing)["error"] and _failed(missing)
            assert not _failed(await session.call_tool("atlas_status", {}))
            # Arguments the schema rejects are an error result too, not a protocol failure.
            assert _failed(await session.call_tool("lint_email", {"subject": "x", "body": "y", "kind": "nope"}))
            # Nested objects (an ICP) survive the trip as JSON objects.
            scored = _text(await session.call_tool("score_accounts", {"icp": {"keywords": ["fraud"]}}))
            assert scored == {"ok": True, "result": {"count": 0, "accounts": []}, "elapsed_s": scored["elapsed_s"]}


def test_mcp_stdio_roundtrip(tmp_path):
    asyncio.run(asyncio.wait_for(_session_roundtrip(tmp_path), timeout=60))
