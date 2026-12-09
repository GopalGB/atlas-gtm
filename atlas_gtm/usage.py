"""Token + cost accounting across every Claude call in a run."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

# USD per 1M tokens: (input, output, cache_read). Cache writes are billed at 1.25x input.
# Approximate list prices; check https://claude.com/pricing for current numbers.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
WEB_SEARCH_USD_PER_CALL = 0.01  # $10 per 1,000 searches


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class ModelUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    web_searches: int = 0
    web_fetches: int = 0

    def cost(self, model: str) -> float:
        inp, out, cache_read = PRICES.get(model, PRICES["claude-opus-5-5"])
        return (
            self.input_tokens * inp
            + self.output_tokens * out
            + self.cache_read_tokens * cache_read
            + self.cache_write_tokens * inp * 1.25
        ) / 1_000_000 + self.web_searches * WEB_SEARCH_USD_PER_CALL


@dataclass
class UsageTracker:
    budget_usd: float | None = None
    by_model: dict[str, ModelUsage] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, model: str, usage) -> None:
        """Record a `usage` object from a Messages API response."""
        if usage is None:
            return
        with self._lock:
            mu = self.by_model.setdefault(model, ModelUsage())
            mu.calls += 1
            mu.input_tokens += getattr(usage, "input_tokens", 0) or 0
            mu.output_tokens += getattr(usage, "output_tokens", 0) or 0
            mu.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
            mu.cache_write_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0
            stu = getattr(usage, "server_tool_use", None)
            if stu is not None:
                mu.web_searches += getattr(stu, "web_search_requests", 0) or 0
                mu.web_fetches += getattr(stu, "web_fetch_requests", 0) or 0

    @property
    def total_cost(self) -> float:
        return sum(mu.cost(model) for model, mu in self.by_model.items())

    def check_budget(self) -> None:
        if self.budget_usd is not None and self.total_cost > self.budget_usd:
            raise BudgetExceeded(
                f"Run cost ${self.total_cost:.2f} exceeded budget ${self.budget_usd:.2f}"
            )

    def summary(self) -> dict:
        return {
            "total_cost_usd": round(self.total_cost, 4),
            "models": {
                model: {
                    "calls": mu.calls,
                    "input_tokens": mu.input_tokens,
                    "output_tokens": mu.output_tokens,
                    "cache_read_tokens": mu.cache_read_tokens,
                    "web_searches": mu.web_searches,
                    "web_fetches": mu.web_fetches,
                    "cost_usd": round(mu.cost(model), 4),
                }
                for model, mu in self.by_model.items()
            },
        }
