"""Polite, cached HTTP for every zero-token tool.

* robots.txt respected (configurable), per-host rate limiting, response size cap
* on-disk cache (default 24h) so repeated calls by an agent cost nothing
* never raises on HTTP errors: callers get a `Response` with `ok=False` and an `error`
"""

from __future__ import annotations

import datetime
import email.utils
import hashlib
import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .config import Settings, get_settings
from .pdf import MAX_PDF_BYTES, PdfError, extract_pdf


@dataclass
class Response:
    url: str
    status: int
    ok: bool
    text: str = ""
    content_type: str = ""
    headers: dict[str, str] | None = None
    error: str | None = None
    from_cache: bool = False
    truncated: bool = False
    meta: dict | None = None  # for PDFs: title, pages, pages_read (text holds the extracted text)

    def json(self) -> Any:
        return json.loads(self.text)


class Fetcher:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client = httpx.Client(
            timeout=self.settings.fetch_timeout_s,
            follow_redirects=True,
            headers={"User-Agent": self.settings.user_agent, "Accept-Language": "en;q=0.9,*;q=0.5"},
        )
        self._robots: dict[str, RobotFileParser | None] = {}
        self._last_hit: dict[str, float] = {}
        self._host_locks: dict[str, threading.Lock] = {}
        self._lock = threading.Lock()
        self._cache_dir = Path(self.settings.workspace) / "cache" / "http"

    # ------------------------------------------------------------------ cache
    def _cache_path(self, key: str) -> Path:
        return self._cache_dir / f"{hashlib.sha256(key.encode()).hexdigest()[:32]}.json"

    def _cache_get(self, key: str) -> Response | None:
        if self.settings.cache_ttl_s <= 0:
            return None
        path = self._cache_path(key)
        try:
            if time.time() - path.stat().st_mtime > self.settings.cache_ttl_s:
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        data["from_cache"] = True
        return Response(**data)

    def _cache_put(self, key: str, resp: Response) -> None:
        if self.settings.cache_ttl_s <= 0 or not resp.ok or resp.truncated:
            return
        try:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            self._cache_path(key).write_text(json.dumps(asdict(resp)), encoding="utf-8")
        except OSError:
            pass

    # ------------------------------------------------------------------ politeness
    def _host_lock(self, host: str) -> threading.Lock:
        with self._lock:
            return self._host_locks.setdefault(host, threading.Lock())

    def _throttle(self, host: str) -> None:
        with self._host_lock(host):
            delay = max(self.settings.per_host_delay_s, HOST_MIN_DELAY_S.get(host, 0.0))
            wait = delay - (time.time() - self._last_hit.get(host, 0.0))
            if wait > 0:
                time.sleep(wait)
            self._last_hit[host] = time.time()

    def allowed_by_robots(self, url: str) -> bool:
        if not self.settings.respect_robots:
            return True
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            cached = base in self._robots
            parser = self._robots.get(base)
        if not cached:
            parser = None
            try:
                r = self._client.get(base + "/robots.txt", timeout=10)
                if r.status_code == 200:
                    parser = RobotFileParser()
                    parser.parse(r.text.splitlines())
                elif r.status_code in (401, 403):
                    parser = RobotFileParser()
                    parser.disallow_all = True
            except httpx.HTTPError:
                parser = None  # unreachable robots.txt -> treat as allowed
            with self._lock:
                self._robots[base] = parser
        if parser is None:
            return True
        return parser.can_fetch(ROBOTS_AGENT, url)

    # ------------------------------------------------------------------ requests
    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        use_cache: bool = True,
        check_robots: bool = True,
        max_bytes: int | None = None,
        refresh: bool = False,
    ) -> Response:
        """GET a URL. `check_robots=False` is for documented public APIs, not web pages.
        `refresh=True` skips the cached copy and replaces it with what the site says now."""
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        key = "GET " + str(httpx.URL(url, params=params or {}))
        if use_cache and not refresh and (hit := self._cache_get(key)):
            return hit
        if check_robots and not self.allowed_by_robots(url):
            return Response(url=url, status=0, ok=False, error="disallowed by robots.txt")
        return self._send("GET", url, key=key, params=params, headers=headers, use_cache=use_cache, max_bytes=max_bytes)

    def post_json(self, url: str, payload: dict, *, headers: dict[str, str] | None = None, use_cache: bool = True,
                  refresh: bool = False) -> Response:
        key = "POST " + url + " " + json.dumps(payload, sort_keys=True)
        if use_cache and not refresh and (hit := self._cache_get(key)):
            return hit
        return self._send("POST", url, key=key, json_body=payload, headers=headers, use_cache=use_cache)

    def _send(self, method, url, *, key, params=None, headers=None, json_body=None, use_cache=True,
              max_bytes: int | None = None) -> Response:
        """Send once; on 429/503 wait out a short Retry-After (<= MAX_RETRY_WAIT_S) and retry once."""
        resp, wait = self._send_once(method, url, params=params, headers=headers, json_body=json_body,
                                     max_bytes=max_bytes)
        err = (resp.error or "").split(":")[0]
        # A POST may already have been received when the connection dropped: only retry it if it never connected.
        if resp.status == 0 and err in TRANSIENT_ERRORS and (method == "GET" or err == "ConnectError"):
            time.sleep(TRANSIENT_RETRY_WAIT_S)
            resp, wait = self._send_once(method, url, params=params, headers=headers, json_body=json_body,
                                         max_bytes=max_bytes)
        if resp.status in RETRY_STATUSES:
            if wait is not None and wait <= MAX_RETRY_WAIT_S:  # wait is None -> not retryable
                time.sleep(wait)
                resp, wait = self._send_once(method, url, params=params, headers=headers, json_body=json_body,
                                             max_bytes=max_bytes)
            if resp.status in RETRY_STATUSES:
                hint = f"; retry after {int(wait)}s" if wait is not None else ""
                resp.error = f"HTTP {resp.status} (rate limited or temporarily unavailable{hint})"
        if use_cache:
            self._cache_put(key, resp)
        return resp

    def _send_once(self, method, url, *, params=None, headers=None, json_body=None,
                   max_bytes: int | None = None) -> tuple[Response, float | None]:
        limit = max_bytes or self.settings.max_fetch_bytes
        self._throttle(urlsplit(url).netloc)
        wait: float | None = None
        try:
            with self._client.stream(method, url, params=params, headers=headers, json=json_body) as r:
                ctype = r.headers.get("content-type", "")
                if "pdf" in ctype.lower():
                    limit = max(limit, MAX_PDF_BYTES)  # reports and filings run larger than web pages
                chunks: list[bytes] = []
                size = 0
                truncated = False
                for chunk in r.iter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size >= limit:
                        truncated = True
                        break
                raw = b"".join(chunks)
                if 200 <= r.status_code < 300 and (raw[:5] == b"%PDF-" or "application/pdf" in ctype.lower()):
                    return self._pdf_response(str(r.url), r.status_code, raw, truncated), None
                encoding = r.encoding or "utf-8"
                resp = Response(
                    url=str(r.url),
                    status=r.status_code,
                    ok=200 <= r.status_code < 300,
                    text=raw.decode(encoding, errors="replace"),
                    content_type=r.headers.get("content-type", ""),
                    headers={k.lower(): v for k, v in r.headers.items() if k.lower() in _KEEP_HEADERS},
                    error=None if 200 <= r.status_code < 300 else f"HTTP {r.status_code}",
                    truncated=truncated,
                )
                if r.status_code == 429 or (r.status_code == 503 and r.headers.get("retry-after")):
                    # 503 without Retry-After is usually a block or an outage, not worth waiting for
                    wait = max(_retry_after_seconds(r.headers.get("retry-after")),
                               HOST_MIN_DELAY_S.get(urlsplit(str(r.url)).netloc, 0.0))
        except httpx.HTTPError as e:
            return Response(url=url, status=0, ok=False, error=f"{type(e).__name__}: {e}"), None
        return resp, wait

    @staticmethod
    def _pdf_response(url: str, status: int, raw: bytes, truncated: bool) -> Response:
        if truncated:
            return Response(url=url, status=status, ok=False, content_type="application/pdf",
                            error=f"PDF is larger than {MAX_PDF_BYTES // 1_000_000} MB")
        try:
            doc = extract_pdf(raw)
        except PdfError as e:
            return Response(url=url, status=status, ok=False, content_type="application/pdf", error=str(e))
        return Response(url=url, status=status, ok=True, text=doc.pop("text"), content_type="application/pdf",
                        headers={}, meta=doc)


# The name robots.txt rules are matched against (the parser only compares the product token).
ROBOTS_AGENT = "AtlasGTM"

# Hosts that publish a stricter request rate than our default politeness delay.
HOST_MIN_DELAY_S = {"api.gdeltproject.org": 5.5}

RETRY_STATUSES = {429, 503}
# Connection hiccups worth one quick retry (not timeouts: a slow site would just double the wait).
TRANSIENT_ERRORS = {"ConnectError", "ReadError", "RemoteProtocolError", "WriteError"}
TRANSIENT_RETRY_WAIT_S = 2.0
MAX_RETRY_WAIT_S = 20.0
DEFAULT_RETRY_WAIT_S = 3.0


def _retry_after_seconds(value: str | None) -> float:
    """Parse Retry-After (seconds or HTTP date). Missing/invalid -> a short default."""
    if not value:
        return DEFAULT_RETRY_WAIT_S
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return DEFAULT_RETRY_WAIT_S
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return max(0.0, (when - datetime.datetime.now(datetime.timezone.utc)).total_seconds())


_KEEP_HEADERS = {"server", "x-powered-by", "via", "x-generator", "x-shopify-stage", "x-vercel-id", "cf-ray",
                 "x-amz-cf-id", "x-served-by", "x-github-request-id", "set-cookie", "x-nf-request-id", "x-wix-request-id"}

_default: Fetcher | None = None
_default_lock = threading.Lock()


def fetcher() -> Fetcher:
    global _default
    with _default_lock:
        if _default is None:
            _default = Fetcher()
        return _default
