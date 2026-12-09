"""One place that talks to Claude (optional layer: `pip install atlas-gtm[llm]`).

Every engine in Atlas goes through `LLM`, which gives us:
  * adaptive thinking + per-step `effort` (cost is tuned per step, not by swapping models)
  * server-side refusal fallbacks (beta) so a long autonomous run doesn't die on one decline
  * streaming for long outputs (no HTTP timeouts on big reports)
  * `pause_turn` handling for Anthropic's server-side web search / web fetch tools
  * structured outputs validated into Pydantic models
  * cost accounting + budget enforcement on every call
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel

from ..config import Settings, get_settings
from ..usage import UsageTracker

log = logging.getLogger("atlas")

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept `fallbacks: "default"`. (Haiku 5.5 has no server-side fallback.)
_FALLBACK_MODELS = {
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-fable-5",
}
MAX_PAUSE_RESUMES = 8


class RefusalError(RuntimeError):
    def __init__(self, category: str | None, explanation: str | None = None):
        self.category = category
        super().__init__(f"Claude declined this step (category={category}). {explanation or ''}".strip())


class IncompleteOutputError(RuntimeError):
    pass


def _uses_legacy_thinking(model: str) -> bool:
    return model.startswith(("claude-haiku-4", "claude-3", "claude-sonnet-4-5", "claude-opus-4-5", "claude-opus-4-1"))


class LLM:
    def __init__(
        self,
        settings: Settings | None = None,
        client: Any | None = None,
        usage: UsageTracker | None = None,
        on_event: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.client = client or anthropic.Anthropic(max_retries=self.settings.max_retries)
        self.usage = usage or UsageTracker(budget_usd=self.settings.budget_usd)
        self._on_event = on_event

    # ------------------------------------------------------------------ helpers
    def event(self, message: str) -> None:
        log.info(message)
        if self._on_event:
            self._on_event(message)

    def _params(self, model: str, effort: str) -> dict[str, Any]:
        params: dict[str, Any] = {"model": model}
        if not _uses_legacy_thinking(model):
            params["thinking"] = {"type": "adaptive"}
            params["output_config"] = {"effort": effort}
        if self.settings.fallbacks and model in _FALLBACK_MODELS:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    @staticmethod
    def _system(system: str) -> list[dict[str, Any]]:
        # Stable system prompts first, with a cache breakpoint: repeated steps share the prefix.
        return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]

    def _finish(self, msg: Any, requested_model: str) -> None:
        self.usage.record(getattr(msg, "model", None) or requested_model, getattr(msg, "usage", None))
        if msg.stop_reason == "refusal":
            details = getattr(msg, "stop_details", None)
            raise RefusalError(getattr(details, "category", None), getattr(details, "explanation", None))
        self.usage.check_budget()

    @staticmethod
    def text_of(content: list[Any]) -> str:
        return "".join(getattr(b, "text", "") for b in content if getattr(b, "type", None) == "text").strip()

    # ------------------------------------------------------------------ public API
    def text(
        self,
        prompt: str | list[dict[str, Any]],
        *,
        system: str,
        effort: str = "medium",
        model: str | None = None,
        max_tokens: int = 32000,
    ) -> str:
        """Free-form generation (streamed, so long outputs never hit request timeouts)."""
        model = model or self.settings.model
        messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
        with self.client.beta.messages.stream(
            max_tokens=max_tokens,
            system=self._system(system),
            messages=messages,
            **self._params(model, effort),
        ) as stream:
            msg = stream.get_final_message()
        self._finish(msg, model)
        if msg.stop_reason == "max_tokens":
            log.warning("Output hit max_tokens=%s; result may be truncated", max_tokens)
        return self.text_of(msg.content)

    def structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str,
        effort: str = "low",
        model: str | None = None,
        max_tokens: int = 16000,
    ) -> T:
        """Generate JSON constrained to `schema` and return the validated Pydantic object."""
        model = model or self.settings.fast_model
        msg = self.client.beta.messages.parse(
            max_tokens=max_tokens,
            system=self._system(system),
            messages=[{"role": "user", "content": prompt}],
            output_format=schema,
            **self._params(model, effort),
        )
        self._finish(msg, model)
        parsed = getattr(msg, "parsed_output", None)
        if parsed is None:
            raise IncompleteOutputError(
                f"No structured output for {schema.__name__} (stop_reason={msg.stop_reason})"
            )
        return parsed

    def web_research(
        self,
        prompt: str,
        *,
        system: str,
        effort: str = "medium",
        model: str | None = None,
        max_searches: int | None = None,
        max_fetches: int | None = None,
        allowed_domains: list[str] | None = None,
        blocked_domains: list[str] | None = None,
        max_tokens: int = 32000,
    ) -> list[Any]:
        """Let Claude search + read the web. Returns every content block it produced.

        Text blocks carry native citations (url + verbatim cited_text), which
        `citations.extract_findings` turns into an evidence ledger.
        """
        model = model or self.settings.worker_model
        search_tool: dict[str, Any] = {
            "type": "web_search_20260318",
            "name": "web_search",
            "max_uses": max_searches or self.settings.max_searches_per_question,
        }
        # The API accepts allowed_domains OR blocked_domains, never both.
        if allowed_domains:
            search_tool["allowed_domains"] = allowed_domains
        elif blocked_domains:
            search_tool["blocked_domains"] = blocked_domains
        tools = [
            search_tool,
            {
                "type": "web_fetch_20260318",
                "name": "web_fetch",
                "max_uses": max_fetches or self.settings.max_fetches_per_question,
            },
        ]
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        blocks: list[Any] = []
        container_id: str | None = None

        for _ in range(MAX_PAUSE_RESUMES + 1):
            extra: dict[str, Any] = {"container": container_id} if container_id else {}
            with self.client.beta.messages.stream(
                max_tokens=max_tokens,
                system=self._system(system),
                messages=messages,
                tools=tools,
                **extra,
                **self._params(model, effort),
            ) as stream:
                msg = stream.get_final_message()
            self._finish(msg, model)
            blocks.extend(msg.content)
            container = getattr(msg, "container", None)
            if container is not None and getattr(container, "id", None):
                container_id = container.id
            if msg.stop_reason != "pause_turn":
                break
            # Server-side tool loop paused: send the turn back unchanged and the server resumes.
            messages.append({"role": "assistant", "content": msg.content})
        else:
            log.warning("Web research still paused after %s resumes; using partial results", MAX_PAUSE_RESUMES)
        return blocks

    def agent_turn(
        self,
        messages: list[dict[str, Any]],
        *,
        system: str,
        tools: list[dict[str, Any]],
        effort: str = "high",
        model: str | None = None,
        container_id: str | None = None,
        max_tokens: int = 64000,
    ) -> Any:
        """One turn of a tool-using agent loop. Returns the raw message (caller runs client tools)."""
        model = model or self.settings.model
        extra: dict[str, Any] = {"container": container_id} if container_id else {}
        with self.client.beta.messages.stream(
            max_tokens=max_tokens,
            system=self._system(system),
            messages=messages,
            tools=tools,
            cache_control={"type": "ephemeral"},  # auto-cache the growing conversation prefix
            **extra,
            **self._params(model, effort),
        ) as stream:
            msg = stream.get_final_message()
        self._finish(msg, model)
        return msg
