"""Real Fetcher over a mock transport: retry on 429/503, caching rules."""

import httpx
import pytest

from atlas_gtm import http
from atlas_gtm.config import get_settings
from atlas_gtm.search import _arxiv_query


@pytest.fixture
def make_fetcher(monkeypatch):
    monkeypatch.setenv("ATLAS_PER_HOST_DELAY", "0")
    get_settings.cache_clear()
    sleeps: list[float] = []
    monkeypatch.setattr(http.time, "sleep", lambda s: sleeps.append(s))

    def build(handler):
        f = http.Fetcher(get_settings())
        f._client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
        return f

    build.sleeps = sleeps
    return build


def test_retries_once_after_short_retry_after(make_fetcher):
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, text="slow down")
        return httpx.Response(200, json={"ok": True})

    f = make_fetcher(handler)
    r = f.get("https://api.example.com/x", check_robots=False)
    assert r.ok and len(calls) == 2
    assert make_fetcher.sleeps == [2.0]


def test_long_retry_after_is_not_waited_and_is_reported(make_fetcher):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, headers={"Retry-After": "3600"}, text="slow down")

    f = make_fetcher(handler)
    r = f.get("https://api.example.com/y", check_robots=False)
    assert not r.ok and len(calls) == 1 and make_fetcher.sleeps == []
    assert "retry after 3600s" in r.error


def test_failed_responses_are_not_cached(make_fetcher):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, text="down")

    f = make_fetcher(handler)
    f.get("https://api.example.com/z", check_robots=False)
    f.get("https://api.example.com/z", check_robots=False)
    assert len(calls) == 2  # bare 503 is not retried, and the failure is never served from cache


def test_503_with_retry_after_is_retried(make_fetcher):
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, headers={"Retry-After": "1"}, text="maintenance")
        return httpx.Response(200, text="back")

    f = make_fetcher(handler)
    assert f.get("https://api.example.com/m", check_robots=False).ok and len(calls) == 2


def test_success_is_cached(make_fetcher):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, text="hello")

    f = make_fetcher(handler)
    assert f.get("https://api.example.com/c", check_robots=False).text == "hello"
    again = f.get("https://api.example.com/c", check_robots=False)
    assert again.from_cache and len(calls) == 1


def test_arxiv_query_requires_every_term():
    assert _arxiv_query("fraud detection for payments") == "all:fraud AND all:detection AND all:payments"
    assert _arxiv_query('"graph neural network" fraud') == 'all:"graph neural network" AND all:fraud'


class _StubFetcher:
    def __init__(self, routes):
        self.routes = routes

    def get(self, url, **kw):
        status, text = self.routes.get(url, (404, ""))
        return http.Response(url=url, status=status, ok=200 <= status < 300, text=text,
                             error=None if status == 200 else f"HTTP {status}")


GDELT_JSON = ('{"articles": [{"url": "https://www.pymnts.com/a", "title": "Card fraud rises", '
              '"seendate": "20261204T043000Z", "domain": "pymnts.com", "language": "English", '
              '"sourcecountry": "United States"}]}')


def test_news_falls_back_to_gdelt_when_google_blocks():
    from atlas_gtm.search import _news

    stub = _StubFetcher({
        "https://news.google.com/rss/search": (503, "We're sorry... your network may be sending automated queries"),
        "https://api.gdeltproject.org/api/v2/doc/doc": (200, GDELT_JSON),
    })
    out = _news("card fraud", 5, stub, get_settings())
    assert [r.source for r in out] == ["gdelt"]
    assert out[0].url == "https://www.pymnts.com/a" and out[0].published == "2026-12-04T04:30:00Z"
    assert out[0].extra["publisher"] == "pymnts.com"


def test_news_reports_both_failures():
    from atlas_gtm.search import ProviderError, _news

    stub = _StubFetcher({
        "https://news.google.com/rss/search": (503, "automated queries"),
        "https://api.gdeltproject.org/api/v2/doc/doc": (200, "The specified phrase is too short."),
    })
    with pytest.raises(ProviderError) as e:
        _news("ab", 5, stub, get_settings())
    assert "blocked this network" in str(e.value) and "phrase is too short" in str(e.value)


def test_connection_reset_is_retried_once(make_fetcher):
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("[Errno 104] Connection reset by peer", request=request)
        return httpx.Response(200, text="ok")

    f = make_fetcher(handler)
    r = f.get("https://api.example.com/reset", check_robots=False)
    assert r.ok and len(calls) == 2 and make_fetcher.sleeps == [http.TRANSIENT_RETRY_WAIT_S]


def test_timeouts_are_not_retried(make_fetcher):
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("timed out", request=request)

    f = make_fetcher(handler)
    r = f.get("https://api.example.com/slow", check_robots=False)
    assert not r.ok and r.error.startswith("ReadTimeout") and len(calls) == 1


def test_post_is_not_resent_after_a_mid_request_drop(make_fetcher):
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.RemoteProtocolError("server disconnected", request=request)

    f = make_fetcher(handler)
    r = f.post_json("https://api.example.com/create", {"name": "x"}, use_cache=False)
    assert not r.ok and len(calls) == 1


def test_searxng_reports_when_every_engine_failed(monkeypatch):
    from atlas_gtm.search import ProviderError, _searxng

    monkeypatch.setenv("SEARXNG_URL", "http://localhost:8080")
    get_settings.cache_clear()
    body = '{"results": [], "unresponsive_engines": [["duckduckgo", "HTTP connection error"], ["google", "timeout"]]}'
    stub = _StubFetcher({"http://localhost:8080/search": (200, body)})
    with pytest.raises(ProviderError, match="duckduckgo \\(HTTP connection error\\), google \\(timeout\\)"):
        _searxng("q", 5, stub, get_settings())
    ok = _StubFetcher({"http://localhost:8080/search": (200, '{"results": [], "unresponsive_engines": []}')})
    assert _searxng("q", 5, ok, get_settings()) == []
