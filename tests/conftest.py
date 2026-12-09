"""Offline test harness: a fake fetcher serves fixture files, and the workspace lives in tmp_path."""

from __future__ import annotations

from pathlib import Path

import pytest

from atlas_gtm import config, http
from atlas_gtm.http import Response

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


ROUTES = {
    "https://acmepay.io": ("acme_home.html", "text/html", {"server": "cloudflare", "cf-ray": "abc"}),
    "https://acmepay.io/pricing": ("acme_pricing.html", "text/html", {}),
    "https://acmepay.io/careers": ("acme_careers.html", "text/html", {}),
    "https://boards-api.greenhouse.io/v1/boards/acmepay/jobs": ("greenhouse_acmepay.json", "application/json", {}),
    "https://research.example.com/fraud-market": ("article_market.html", "text/html", {}),
    "https://news.example.com/fintech-fraud": ("article_news.html", "text/html", {}),
}


class FakeFetcher:
    """Mimics atlas_gtm.http.Fetcher with fixture files; unknown URLs return 404 (never hits the network)."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.overrides: dict[str, str] = {}

    def get(self, url: str, *, params=None, headers=None, use_cache=True, check_robots=True, max_bytes=None) -> Response:
        if not url.startswith("http"):
            url = "https://" + url
        key = url.rstrip("/")
        self.calls.append(key)
        if key in self.overrides:
            return Response(url=key, status=200, ok=True, text=self.overrides[key], content_type="text/html", headers={})
        if key not in ROUTES:
            return Response(url=key, status=404, ok=False, error="HTTP 404")
        name, ctype, headers_ = ROUTES[key]
        return Response(url=key, status=200, ok=True, text=fixture(name), content_type=ctype, headers=headers_)

    def post_json(self, url, payload, *, headers=None, use_cache=True) -> Response:
        return Response(url=url, status=404, ok=False, error="HTTP 404")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_WORKSPACE", str(tmp_path / "ws"))
    for var in ("SEARXNG_URL", "BRAVE_API_KEY", "TAVILY_API_KEY", "SERPER_API_KEY", "HUBSPOT_ACCESS_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    config.get_settings.cache_clear()
    fake = FakeFetcher()
    monkeypatch.setattr(http, "_default", fake)
    yield fake
    config.get_settings.cache_clear()
