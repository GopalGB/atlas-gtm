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
            bad = _text(await session.call_tool("research_ledger", {"ledger_id": "missing"}))
            assert bad["ok"] is False


def test_mcp_stdio_roundtrip(tmp_path):
    asyncio.run(asyncio.wait_for(_session_roundtrip(tmp_path), timeout=60))
