"""Real Fetcher over a mock transport: retry on 429/503, caching rules."""

import json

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


# ---------------------------------------------------------------------------
# Keyed integrations: request/response shapes as documented by each provider.

class _Recorder:
    def __init__(self, body):
        self.body, self.calls = body, []

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return http.Response(url=url, status=200, ok=True, text=self.body)

    def post_json(self, url, payload, **kw):
        self.calls.append(("POST", url, {"json": payload, **kw}))
        return http.Response(url=url, status=200, ok=True, text=self.body)


def test_brave_request_and_fields(monkeypatch):
    from atlas_gtm.search import _brave

    monkeypatch.setenv("BRAVE_API_KEY", "brave-test")
    get_settings.cache_clear()
    rec = _Recorder('{"web": {"results": [{"title": "Radar", "url": "https://stripe.com/radar", '
                    '"description": "Fight <strong>fraud</strong>", "page_age": "2026-11-02T00:00:00", '
                    '"age": "1 month ago"}]}}')
    out = _brave("stripe radar", 50, rec, get_settings())
    _, url, kw = rec.calls[0]
    assert url == "https://api.search.brave.com/res/v1/web/search"
    assert kw["headers"]["X-Subscription-Token"] == "brave-test"
    assert kw["params"]["count"] == 20 and kw["params"]["text_decorations"] == "false"
    assert out[0].snippet == "Fight fraud" and out[0].published == "2026-11-02T00:00:00"


def test_tavily_request_and_fields(monkeypatch):
    from atlas_gtm.search import _tavily

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    get_settings.cache_clear()
    rec = _Recorder('{"results": [{"title": "Radar", "url": "https://stripe.com/radar", "content": "Fight fraud", '
                    '"score": 0.9, "published_date": "Tue, 11 Mar 2025 17:00:00 GMT"}]}')
    out = _tavily("stripe radar", 5, rec, get_settings())
    method, url, kw = rec.calls[0]
    assert (method, url) == ("POST", "https://api.tavily.com/search")
    assert kw["headers"]["Authorization"] == "Bearer tvly-test"
    assert kw["json"] == {"query": "stripe radar", "max_results": 5, "include_published_date": True}
    assert out[0].snippet == "Fight fraud" and out[0].published.startswith("Tue, 11 Mar 2025")


def test_serper_request_and_fields(monkeypatch):
    from atlas_gtm.search import _serper

    monkeypatch.setenv("SERPER_API_KEY", "serper-test")
    get_settings.cache_clear()
    rec = _Recorder('{"organic": [{"title": "Radar", "link": "https://stripe.com/radar", "snippet": "Fight fraud", '
                    '"position": 1}]}')
    out = _serper("stripe radar", 5, rec, get_settings())
    method, url, kw = rec.calls[0]
    assert (method, url) == ("POST", "https://google.serper.dev/search")
    assert kw["headers"]["X-API-KEY"] == "serper-test" and kw["json"]["q"] == "stripe radar"
    assert out[0].url == "https://stripe.com/radar" and out[0].snippet == "Fight fraud"


def test_hubspot_updates_existing_domain_and_creates_new(monkeypatch):
    import httpx

    from atlas_gtm.leads import push_to_hubspot
    from atlas_gtm.store import Workspace

    monkeypatch.setenv("HUBSPOT_ACCESS_TOKEN", "pat-test")
    get_settings.cache_clear()
    ws = Workspace(get_settings().workspace)
    ws.upsert_account("acme.com", "Acme", {"description": "Anvils"})
    ws.upsert_account("globex.com", "Globex", {"description": "Everything"})
    seen = []

    def handler(request):
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, request.headers["authorization"], body))
        if request.url.path.endswith("/search"):
            domain = body["filterGroups"][0]["filters"][0]["value"]
            hits = [{"id": "101", "properties": {"domain": "acme.com"}}] if domain == "acme.com" else []
            return httpx.Response(200, json={"total": len(hits), "results": hits})
        if request.method == "PATCH":
            return httpx.Response(200, json={"id": "101"})
        return httpx.Response(201, json={"id": "202"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    out = push_to_hubspot(["acme.com", "https://www.acme.com/about", "globex.com", "unknown.io"], client=client)

    assert [(r["domain"], r.get("action"), r.get("id")) for r in out["results"]] == [
        ("acme.com", "updated", "101"), ("globex.com", "created", "202"), ("unknown.io", None, None)]
    assert out["ok"] is False  # unknown.io was never enriched
    methods = [(m, p) for m, p, _, _ in seen]
    assert methods == [("POST", "/crm/v3/objects/companies/search"), ("PATCH", "/crm/v3/objects/companies/101"),
                       ("POST", "/crm/v3/objects/companies/search"), ("POST", "/crm/v3/objects/companies")]
    assert all(auth == "Bearer pat-test" for _, _, auth, _ in seen)
    assert seen[1][3] == {"properties": {"name": "Acme", "domain": "acme.com", "description": "Anvils"}}
    assert seen[0][3]["filterGroups"][0]["filters"][0] == {"propertyName": "domain", "operator": "EQ",
                                                          "value": "acme.com"}


def test_pdf_is_returned_as_text_and_cached(make_fetcher):
    from .conftest import make_pdf

    pdf = make_pdf(["The fraud detection market reached USD 55.98 billion in 2025, driven by real-",
                    "time payments. Vendors expect 18% annual growth through 2030."])
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/scan.pdf":
            return httpx.Response(200, content=b"%PDF-1.4 not really a pdf", headers={"content-type": "application/pdf"})
        # served as a download, without a PDF content type
        return httpx.Response(200, content=pdf, headers={"content-type": "application/octet-stream"})

    f = make_fetcher(handler)
    r = f.get("https://files.example.com/report", check_robots=False)
    assert r.ok and r.content_type == "application/pdf" and r.meta["pages"] == 1
    assert r.text == ("The fraud detection market reached USD 55.98 billion in 2025, driven by realtime payments. "
                      "Vendors expect 18% annual growth through 2030.")
    again = f.get("https://files.example.com/report", check_robots=False)
    assert again.from_cache and again.text == r.text and again.meta == r.meta and len(calls) == 1

    broken = f.get("https://files.example.com/scan.pdf", check_robots=False)
    assert not broken.ok and "PDF" in broken.error


def test_robots_rules_naming_atlas_are_honoured(make_fetcher, monkeypatch):
    monkeypatch.setenv("ATLAS_RESPECT_ROBOTS", "true")
    get_settings.cache_clear()

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: AtlasGTM\nDisallow: /private/\n\nUser-agent: *\nDisallow:\n")
        return httpx.Response(200, text="<html><body><p>hi</p></body></html>", headers={"content-type": "text/html"})

    f = make_fetcher(handler)
    assert f.get("https://site.example.com/public").ok
    blocked = f.get("https://site.example.com/private/x")
    assert not blocked.ok and blocked.error == "disallowed by robots.txt"
