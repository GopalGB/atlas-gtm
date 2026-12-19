"""Browser rendering: when it kicks in, when it must not, and one run in a real headless Chromium
when Playwright and a browser are installed (skipped otherwise, e.g. in CI)."""

import functools
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from atlas_gtm import config, http, leads, registry, render
from atlas_gtm.http import Response

SHELL = '<!doctype html><html><head><title>Riskly</title></head><body><div id="root"></div><script src="/app.js"></script></body></html>'
BUILT = ('<html><head><title>Riskly</title></head><body><main><h1>Underwriting that keeps up</h1>'
         "<p>Riskly scores every loan application in under two seconds, so lenders approve good borrowers faster.</p>"
         '<a href="/pricing">Pricing</a> <a href="https://jobs.lever.co/riskly">Careers</a>'
         '<script src="https://js.stripe.com/v3/"></script></main></body></html>')


@pytest.fixture
def browser(isolated, monkeypatch):
    """Rendering switched on, with a stand-in for the browser that records what it was asked to open."""
    opened: list[str] = []
    pages = {"https://riskly.in": BUILT}

    def fake_open(url, timeout_ms):
        opened.append(url)
        html = pages.get(url.rstrip("/"))
        if html is None:
            return Response(url=url, status=403, ok=False, error="HTTP 403 (in the browser too)")
        return Response(url=url, status=200, ok=True, text=html, content_type="text/html", headers={}, meta={"rendered": True})

    def turn(mode):
        monkeypatch.setenv("ATLAS_RENDER", mode)
        config.get_settings.cache_clear()

    monkeypatch.setattr(render, "_open", fake_open)
    monkeypatch.setattr(render, "installed", lambda: True)
    turn("js")
    isolated.serve("https://riskly.in", SHELL)
    browser = type("Browser", (), {"opened": opened, "pages": pages, "turn": staticmethod(turn), "web": isolated})
    return browser


def test_javascript_page_is_read_with_the_browser(browser):
    page = registry.call("fetch_page", {"url": "https://riskly.in"})["result"]
    assert page["rendered"] is True and "under two seconds" in page["content"] and browser.opened == ["https://riskly.in"]

    profile = leads.enrich_company("riskly.in", include_firmographics=False)
    assert profile["rendered"] is True and profile["pages"]["pricing"] == "https://riskly.in/pricing"
    assert [t["name"] for t in profile["tech"]] == ["Stripe", "Lever"]  # only visible once the page has run

    got = registry.call("research_gather", {"question": "How fast does Riskly score a loan application?",
                                            "urls": ["https://riskly.in"]})
    assert got["ok"] and "under two seconds" in got["result"]["evidence"][0]["quote"]


def test_ordinary_pages_and_other_content_never_start_the_browser(browser):
    registry.call("fetch_page", {"url": "https://acmepay.io"})  # full HTML from the server
    browser.web.serve("https://files.example.com/data.json", '{"a": 1}', content_type="application/json")
    registry.call("fetch_page", {"url": "https://files.example.com/data.json"})
    registry.call("fetch_page", {"url": "https://gone.example.com/x"})  # a 404 is a 404 in a browser too
    assert browser.opened == []


def test_off_by_default_and_the_note_says_how_to_turn_it_on(browser):
    browser.turn("off")
    page = registry.call("fetch_page", {"url": "https://riskly.in"})["result"]
    assert "rendered" not in page and "ATLAS_RENDER=js" in page["note"] and browser.opened == []
    assert registry.call("atlas_status")["result"]["browser_rendering"] == "off"


def test_blocked_pages_are_retried_only_in_blocked_mode_and_robots_always_wins(browser):
    browser.web.serve("https://walled.io", status=403)
    browser.pages["https://walled.io"] = BUILT
    assert registry.call("fetch_page", {"url": "https://walled.io"})["error"] == "HTTP 403"
    assert browser.opened == []  # "js" mode leaves refusals alone

    browser.turn("blocked")
    assert registry.call("fetch_page", {"url": "https://walled.io"})["result"]["rendered"] is True

    browser.web.serve("https://stillwalled.io", status=403)  # the browser is refused as well
    out = registry.call("fetch_page", {"url": "https://stillwalled.io"})
    assert out["ok"] is False and out["error"] == "HTTP 403; HTTP 403 (in the browser too)"

    browser.opened.clear()
    browser.web.serve("https://private.io", status=403)
    browser.web.robots_blocked.add("https://private.io")
    assert registry.call("fetch_page", {"url": "https://private.io"})["error"] == "HTTP 403"
    assert browser.opened == []  # robots.txt says no: the browser is not even started


def test_missing_playwright_is_explained(browser, monkeypatch):
    monkeypatch.setattr(render, "installed", lambda: False)
    assert "playwright install chromium" in render.render("https://riskly.in").error
    assert "not installed" in registry.call("atlas_status")["result"]["browser_rendering"]
    # the plain page still comes back; the tool does not fail because the optional part is missing
    assert registry.call("fetch_page", {"url": "https://riskly.in"})["ok"] is True


def _chromium() -> str | None:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return None
    path = os.environ.get("ATLAS_BROWSER_PATH") or os.path.join(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), "chromium")
    return path if os.path.exists(path) else None


@pytest.mark.skipif(_chromium() is None, reason="needs Playwright and a Chromium binary")
def test_real_headless_browser_reads_a_page_built_by_javascript(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text(
        '<!doctype html><html><head><title>Riskly</title></head><body><div id="root"></div><script>'
        'document.getElementById("root").innerHTML = "<main><p>Riskly scores every loan application in under two '
        'seconds, so lenders approve good borrowers faster and stop fraud early.</p></main>";</script></body></html>')
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("ATLAS_RENDER", "js")
        monkeypatch.setenv("ATLAS_BROWSER_PATH", _chromium())
        monkeypatch.setenv("ATLAS_PER_HOST_DELAY", "0")
        config.get_settings.cache_clear()
        monkeypatch.setattr(http, "_default", http.Fetcher(config.get_settings()))
        url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
        page = registry.call("fetch_page", {"url": url})
        assert page["ok"] and page["result"]["rendered"] is True
        assert page["result"]["content"].startswith("Riskly scores every loan application in under two seconds")
    finally:
        server.shutdown()
