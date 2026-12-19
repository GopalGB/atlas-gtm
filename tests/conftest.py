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


def make_pdf(lines: list[str]) -> bytes:
    """A real one-page PDF with a text layer, one visual line per item."""
    def esc(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    stream = ("BT /F1 11 Tf 72 720 Td 14 TL " + " T* ".join(f"({esc(ln)}) Tj" for ln in lines) + " ET").encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return out


class FakeFetcher:
    """Mimics atlas_gtm.http.Fetcher with fixture files; unknown URLs return 404 (never hits the network)."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.overrides: dict[str, str] = {}
        self.responses: dict[str, Response] = {}
        self.posts: list[tuple[str, dict]] = []
        self.robots_blocked: set[str] = set()
        self.post_replies: dict = {}  # url -> Response, or a function of the payload

    def serve(self, url: str, text: str = "", content_type: str = "text/html", status: int = 200,
              error: str | None = None, meta: dict | None = None) -> None:
        """Answer `url` with this response (any content type or status)."""
        ok = 200 <= status < 300 and error is None
        self.responses[url.rstrip("/")] = Response(
            url=url.rstrip("/"), status=status, ok=ok, text=text, content_type=content_type, headers={},
            error=None if ok else error or f"HTTP {status}", meta=meta)

    def allowed_by_robots(self, url: str) -> bool:
        return url.rstrip("/") not in self.robots_blocked

    def _cache_get(self, key):  # the fake has no cache or rate limit
        return None

    def _cache_put(self, key, resp) -> None:
        pass

    def _throttle(self, host) -> None:
        pass

    def get(self, url: str, *, params=None, headers=None, use_cache=True, check_robots=True, max_bytes=None,
            refresh=False) -> Response:
        if not url.startswith("http"):
            url = "https://" + url
        key = url.rstrip("/")
        self.calls.append(key)
        if key in self.responses:
            return self.responses[key]
        if key in self.overrides:
            return Response(url=key, status=200, ok=True, text=self.overrides[key], content_type="text/html", headers={})
        if key not in ROUTES:
            return Response(url=key, status=404, ok=False, error="HTTP 404")
        name, ctype, headers_ = ROUTES[key]
        return Response(url=key, status=200, ok=True, text=fixture(name), content_type=ctype, headers=headers_)

    def post_json(self, url, payload, *, headers=None, use_cache=True, refresh=False) -> Response:
        self.posts.append((url, payload))
        reply = self.post_replies.get(url)
        if reply is None:
            return Response(url=url, status=404, ok=False, error="HTTP 404")
        return reply(payload) if callable(reply) else reply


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
