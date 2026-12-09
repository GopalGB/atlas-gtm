"""Autopilot: Claude drives the *same* zero-token tools any external agent uses, plus Claude's
server-side web search/fetch. Optional; spends tokens. Never sends email, and tools that write to
external systems are withheld unless explicitly allowed.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .. import registry
from ..store import Workspace
from .client import LLM

SYSTEM = """You are Atlas Autopilot, an autonomous go-to-market and research agent. You have tools
for multi-source search, page reading, citation-grounded research ledgers, company enrichment,
hiring and tech signals, ICP scoring, outreach drafting, SEO and competitor monitoring.

Work like a senior analyst: plan briefly, gather evidence with tools, and ground every factual
claim in a tool result (cite ledger sources as [n] when you build research). Prefer several cheap
tool calls in parallel over long speculation. Outreach is drafts only. When the goal is met, reply
with a concise final deliverable in markdown: findings, ranked accounts or drafts as requested,
and what you could not verify."""

MAX_TOOL_RESULT_CHARS = 12_000
_RENAMES = {"web_search": "multi_source_search"}  # avoid clashing with Claude's server web_search


def _client_tools(allow_side_effects: bool) -> list[dict[str, Any]]:
    tools = []
    for spec in registry.specs():
        if spec.side_effects and not allow_side_effects:
            continue
        tools.append({"name": _RENAMES.get(spec.name, spec.name), "description": spec.description,
                      "input_schema": spec.input_schema})
    return tools


def run(goal: str, *, max_steps: int | None = None, allow_side_effects: bool = False,
        llm: LLM | None = None, on_event: Callable[[str], None] | None = None) -> dict:
    llm = llm or LLM(on_event=on_event)
    max_steps = max_steps or llm.settings.autopilot_max_steps
    reverse = {v: k for k, v in _RENAMES.items()}
    tools = [
        {"type": "web_search_20260318", "name": "web_search", "max_uses": 20},
        {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 20},
        *_client_tools(allow_side_effects),
    ]
    messages: list[dict[str, Any]] = [{"role": "user", "content": goal}]
    container_id: str | None = None
    transcript: list[dict] = []
    final_text = ""

    for step in range(1, max_steps + 1):
        msg = llm.agent_turn(messages, system=SYSTEM, tools=tools, container_id=container_id)
        container = getattr(msg, "container", None)
        if container is not None and getattr(container, "id", None):
            container_id = container.id
        messages.append({"role": "assistant", "content": msg.content})
        final_text = LLM.text_of(msg.content) or final_text
        if msg.stop_reason == "pause_turn":
            continue
        calls = [b for b in msg.content if getattr(b, "type", None) == "tool_use"]
        if msg.stop_reason != "tool_use" or not calls:
            break

        def execute(block, step=step):
            name = reverse.get(block.name, block.name)
            llm.event(f"step {step}: {name}({json.dumps(block.input)[:160]})")
            result = registry.call(name, block.input)
            text = json.dumps(result, separators=(",", ":"), ensure_ascii=False, default=str)
            if len(text) > MAX_TOOL_RESULT_CHARS:
                text = text[:MAX_TOOL_RESULT_CHARS] + '..."[truncated: narrow the request or lower limit/max_chars]"'
            transcript.append({"step": step, "tool": name, "ok": result.get("ok")})
            return {"type": "tool_result", "tool_use_id": block.id, "content": text,
                    **({"is_error": True} if not result.get("ok") else {})}

        with ThreadPoolExecutor(max_workers=llm.settings.max_parallel) as pool:
            results = list(pool.map(execute, calls))
        # All results for one turn go back in a single user message.
        messages.append({"role": "user", "content": results})
    else:
        llm.event(f"stopped after max_steps={max_steps}")

    ws = Workspace(llm.settings.workspace)
    path = ws.save_artifact(None, "autopilot", goal[:60], f"# Goal\n\n{goal}\n\n# Result\n\n{final_text}\n")
    return {"goal": goal, "result": final_text, "artifact": str(path), "tool_calls": transcript,
            "usage": llm.usage.summary()}
