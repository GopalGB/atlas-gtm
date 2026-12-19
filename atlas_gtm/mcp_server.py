"""MCP server: exposes every Atlas tool to any MCP client (Claude Code, Claude Desktop, Cursor, ...).

Run:  atlas mcp           (stdio transport)
The client's own model does the reasoning; Atlas tools spend zero LLM tokens.
Works with the `mcp` Python SDK 2.x (MCPServer) and 1.20+ (FastMCP).
"""

from __future__ import annotations

import inspect
import json
from typing import Annotated, Any, get_type_hints

from pydantic import Field

from .registry import ToolSpec, call, specs

INSTRUCTIONS = """Atlas GTM: research, lead-gen, sales and marketing tools. They run deterministic code
(no LLM calls), so reason with your own model and use these for data. Start with atlas_status.
Research: research_gather -> write your answer citing [source_id] -> research_check_citations ->
research_build_report. Leads: qualify_accounts (discover + enrich + score in one call), or step by step
with discover_companies -> enrich_company -> score_company; then export_accounts. Every result is {"ok": true, "result": ...} or {"ok": false, "error": ...}; read the error
and adapt. Unknown data is reported as missing, not as a negative. Ask the user before crm_push_hubspot."""


def _annotations(spec: ToolSpec):
    from mcp.types import ToolAnnotations

    fields = ToolAnnotations.model_fields
    snake = "read_only_hint" in fields
    values = {
        "read_only_hint" if snake else "readOnlyHint": not spec.side_effects,
        "open_world_hint" if snake else "openWorldHint": spec.network,
        "destructive_hint" if snake else "destructiveHint": False,
    }
    return ToolAnnotations(**values)


def _error_result(text: str):
    from mcp.types import CallToolResult, TextContent

    flag = "is_error" if "is_error" in CallToolResult.model_fields else "isError"  # mcp 2.x / 1.x
    return CallToolResult(content=[TextContent(type="text", text=text)], **{flag: True})


def _handler(spec: ToolSpec):
    import anyio

    hints = get_type_hints(spec.fn)
    sig = inspect.signature(spec.fn)
    params = []
    for p in sig.parameters.values():
        hint = hints.get(p.name, Any)
        desc = spec.args_model.model_fields[p.name].description
        params.append(p.replace(annotation=Annotated[hint, Field(description=desc)] if desc else hint))

    async def handler(**kwargs: Any):
        # Tools do blocking network I/O; keep the event loop responsive. Compact JSON saves the
        # calling agent's context tokens.
        result = await anyio.to_thread.run_sync(lambda: call(spec.name, kwargs))
        text = json.dumps(result, separators=(",", ":"), ensure_ascii=False, default=str)
        if result.get("ok"):
            return text
        return _error_result(text)  # same JSON, flagged so clients can tell a failed call apart

    handler.__signature__ = sig.replace(parameters=params, return_annotation=Any)  # type: ignore[attr-defined]
    handler.__annotations__ = {p.name: p.annotation for p in params} | {"return": Any}
    handler.__name__ = spec.name
    handler.__doc__ = spec.description
    return handler


def build_server():
    try:
        from mcp.server.mcpserver import MCPServer as Server  # mcp >= 2
    except ImportError:  # pragma: no cover - mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server

    server = Server(name="atlas-gtm", instructions=INSTRUCTIONS)
    for spec in specs():
        server.add_tool(_handler(spec), name=spec.name, description=spec.description,
                        annotations=_annotations(spec), structured_output=False)
    return server


def main() -> None:
    import logging

    # The SDK turns on INFO logging; one stderr line per HTTP request drowns the client's MCP log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    build_server().run("stdio")


if __name__ == "__main__":
    main()
