"""Optional: read pages with a real headless browser when a plain HTTP fetch is not enough.

Many company sites send an almost empty HTML shell and build the page with JavaScript, and some
refuse any client that is not a browser. Without this module those sites enrich to nothing.

    pip install "atlas-gtm[browser]" && playwright install chromium
    export ATLAS_RENDER=js        # render pages that came back without readable text
    export ATLAS_RENDER=blocked   # also retry pages that answered 401/403 to the plain fetch

What it does not do: it does not disguise itself. The browser keeps its default headless user agent,
there are no stealth patches, robots.txt and the per-host delay still apply, and a site that blocks
headless browsers stays blocked. It is off unless ATLAS_RENDER is set.
"""

from __future__ import annotations

import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from urllib.parse import urlsplit

from .config import get_settings
from .http import Response, fetcher

MODES = ("off", "js", "blocked")
THIN_PAGE_WORDS = 60  # fewer visible words than this, with scripts on the page, means "built by JavaScript"
SETTLE_MS = 6000  # how long to wait for the page to go quiet after it has loaded

# Playwright's sync API must stay on the thread that started it, and the MCP server calls tools from
# many threads. One worker thread owns the browser; everyone else hands it URLs.
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atlas-render")
_browser = None
_lock = threading.Lock()


def mode() -> str:
    value = (get_settings().render or "off").strip().lower()
    return value if value in MODES else "off"


def installed() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


def _visible_words(html: str) -> int:
    text = re.sub(r"(?is)<(script|style|noscript|template)\b.*?</\1>|<!--.*?-->|<[^>]+>", " ", html)
    return len(text.split())


def wants_render(resp: Response) -> bool:
    """Would a browser plausibly read this page better than the plain fetch did?"""
    m = mode()
    if m == "off":
        return False
    if not resp.ok:
        return m == "blocked" and resp.status in (401, 403)
    ctype = (resp.content_type or "").lower()
    if "html" not in ctype and not resp.text.lstrip()[:100].lower().startswith(("<!doctype", "<html")):
        return False
    return "<script" in resp.text.lower() and _visible_words(resp.text) < THIN_PAGE_WORDS


def _open(url: str, timeout_ms: int) -> Response:
    """Runs on the worker thread."""
    global _browser
    from playwright.sync_api import Error, sync_playwright

    s = get_settings()
    if _browser is None:
        # Same proxy rules as the plain fetcher, including the hosts that must not go through it.
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        bypass = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
        _browser = sync_playwright().start().chromium.launch(
            headless=True, executable_path=s.browser_path or None,
            **({"proxy": {"server": proxy, "bypass": bypass}} if proxy else {}))
    context = _browser.new_context()
    try:
        page = context.new_page()
        reply = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        try:
            page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
        except Error:
            pass  # pages that never go quiet (chat widgets, analytics beacons): take what is there
        status = reply.status if reply else 0
        headers = {k.lower(): v for k, v in (reply.headers if reply else {}).items() if k.lower() in ("server", "x-powered-by", "via")}
        return Response(url=page.url, status=status, ok=200 <= status < 300, text=page.content(), content_type="text/html",
                        headers=headers, error=None if 200 <= status < 300 else f"HTTP {status} (in the browser too)",
                        meta={"rendered": True})
    finally:
        context.close()


def render(url: str, refresh: bool = False) -> Response:
    """Load a page in the headless browser. Cached like any fetch. Never raises."""
    f = fetcher()
    key = "RENDER " + url
    if not refresh and (hit := f._cache_get(key)):
        return hit
    if not installed():
        return Response(url=url, status=0, ok=False, error='ATLAS_RENDER is set but Playwright is not installed: '
                                                           'pip install "atlas-gtm[browser]" && playwright install chromium')
    if not f.allowed_by_robots(url):
        return Response(url=url, status=0, ok=False, error="disallowed by robots.txt")
    f._throttle(urlsplit(url).netloc)
    timeout_s = get_settings().fetch_timeout_s
    try:
        with _lock:  # one page at a time: the worker has a single browser
            resp = _worker.submit(_open, url, int(timeout_s * 1000)).result(timeout=timeout_s + SETTLE_MS / 1000 + 10)
    except FutureTimeout:
        return Response(url=url, status=0, ok=False, error="browser timed out")
    except Exception as e:  # noqa: BLE001 - browser launch and navigation fail in many ways
        return Response(url=url, status=0, ok=False, error=f"browser: {type(e).__name__}: {str(e).splitlines()[0][:200]}")
    f._cache_put(key, resp)
    return resp


def get(url: str, refresh: bool = False) -> Response:
    """fetcher().get, plus one try in the browser when rendering is on and the plain fetch came back
    empty-handed. The plain response is returned unless the browser actually did better."""
    resp = fetcher().get(url, refresh=refresh)
    if not wants_render(resp):
        return resp
    shown = render(resp.url if resp.ok else url, refresh)
    if shown.ok and (not resp.ok or _visible_words(shown.text) > _visible_words(resp.text)):
        return shown
    if not resp.ok and not shown.ok and shown.error and "robots" not in shown.error:
        resp.error = f"{resp.error}; {shown.error}"
    return resp
